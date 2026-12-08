from __future__ import annotations

import asyncio
import random
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from lol_helper.config import AppConfig, load_config
from lol_helper.core.models import GameModeType, Rarity
from lol_helper.core.router import ModeRouter
from lol_helper.data.updater import DataRepository
from lol_helper.modes.classic.plugin import ClassicModePlugin
from lol_helper.modes.hextech_aram.ai_coach import OptionalAiCoach
from lol_helper.modes.hextech_aram.plugin import HextechAramPlugin
from lol_helper.modes.hextech_aram.vision.pipeline import AugmentVisionPipeline

STATIC_DIR = Path(__file__).resolve().parent / "static"

FALLBACK_AUGMENT_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0%" stop-color="#0ac8b9"/><stop offset="100%" stop-color="#c8aa6e"/>'
    "</linearGradient></defs>"
    '<polygon points="32,4 58,18 58,46 32,60 6,46 6,18" fill="#131c2e" stroke="url(#g)" stroke-width="3"/>'
    '<circle cx="32" cy="32" r="10" fill="url(#g)" opacity="0.85"/>'
    "</svg>"
)


class PlanRequest(BaseModel):
    champion_id: str
    selected_augment_ids: list[str] = Field(default_factory=list)
    enemy_champion_ids: list[str] = Field(default_factory=list)
    owned_item_ids: list[str] = Field(default_factory=list)
    bench_champion_ids: list[str] = Field(default_factory=list)
    target_fun_build_id: str | None = None


class OfferRequest(BaseModel):
    champion_id: str
    candidate_ids: list[str] = Field(default_factory=list)
    ocr_texts: list[str] = Field(default_factory=list)
    selected_augment_ids: list[str] = Field(default_factory=list)
    enemy_champion_ids: list[str] = Field(default_factory=list)
    owned_item_ids: list[str] = Field(default_factory=list)
    target_fun_build_id: str | None = None


class RandomOfferRequest(BaseModel):
    rarity: Rarity = Rarity.PRISMATIC
    exclude_ids: list[str] = Field(default_factory=list)
    count: int = 3


class SelectAugmentRequest(BaseModel):
    augment_id: str


class SetFunBuildRequest(BaseModel):
    fun_build_id: str | None = None


class RoiBoxPayload(BaseModel):
    x: float
    y: float
    w: float
    h: float


class RoiProfilePayload(BaseModel):
    name: str = "custom"
    card_title_rois: list[RoiBoxPayload]
    gate_roi: RoiBoxPayload


def create_app(config: AppConfig | None = None) -> FastAPI:
    cfg = config or load_config()
    repo = DataRepository(cfg)
    if repo.has_local_cache():
        repo.load_from_disk()

    classic_plugin = ClassicModePlugin()
    hextech_plugin = HextechAramPlugin(repo)
    ai_coach = OptionalAiCoach()
    icon_cache_dir = cfg.data_dir / "icons" / "augments"
    icon_cache_dir.mkdir(parents=True, exist_ok=True)
    roi_override_path = cfg.data_dir / "roi_overrides.json"
    vision_pipeline = AugmentVisionPipeline(
        hextech_plugin.engine,
        icon_cache_dir=icon_cache_dir,
        roi_override_path=roi_override_path,
    )

    router = ModeRouter(
        cfg,
        repo,
        {
            GameModeType.CLASSIC: classic_plugin,
            GameModeType.HEXTECH_ARAM: hextech_plugin,
        },
    )

    app = FastAPI(title="LOL 双模式实时助手", version="0.3.0")
    app.state.config = cfg
    app.state.repo = repo
    app.state.router = router
    app.state.hextech = hextech_plugin
    app.state.vision = vision_pipeline
    app.state.ai_coach = ai_coach
    app.state.icon_cache_dir = icon_cache_dir

    # 后台静默预热极速 OCR 模型（约 0.3 秒），防止首次按 F9 超时
    import threading

    threading.Thread(target=vision_pipeline.warmup, daemon=True).start()

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(cfg.static_dir / "index.html")

    @app.get("/api/status")
    def get_status() -> dict[str, Any]:
        return {
            "data_loaded": repo.is_loaded,
            "manifest": repo.manifest,
            "plugins": [classic_plugin.get_status(), hextech_plugin.get_status()],
            "vision": vision_pipeline.get_capabilities(),
            "ai_coach_configured": ai_coach.configured,
            "last_snapshot": router.last_snapshot.model_dump(),
        }

    @app.post("/api/data/sync")
    def trigger_sync(force: bool = False) -> dict[str, Any]:
        return repo.sync_all(force=force)

    @app.get("/api/icons/augment/{augment_id}")
    async def get_augment_icon(augment_id: str) -> Response:
        safe_id = "".join(ch for ch in augment_id if ch.isalnum() or ch in {"_", "-"})
        local_file = icon_cache_dir / f"{safe_id}.png"
        headers = {"Cache-Control": "public, max-age=604800"}

        if local_file.exists() and local_file.stat().st_size > 100:
            return FileResponse(local_file, media_type="image/png", headers=headers)

        aug = repo.augments.get(safe_id)
        if aug and aug.icon_url:
            try:
                async with httpx.AsyncClient(
                    timeout=8.0, headers={"User-Agent": "lol-hextech-helper/0.3"}
                ) as client:
                    resp = await client.get(aug.icon_url)
                    if resp.status_code == 200 and resp.content:
                        local_file.write_bytes(resp.content)
                        return Response(
                            content=resp.content,
                            media_type="image/png",
                            headers=headers,
                        )
            except Exception:
                pass

        return Response(
            content=FALLBACK_AUGMENT_SVG,
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=300"},
        )

    @app.get("/api/champions")
    def list_champions(q: str = "") -> list[dict[str, Any]]:
        query = q.strip().lower()
        items = list(repo.champions.values())
        if query:
            items = [
                c
                for c in items
                if query in c.name.lower()
                or query in c.title.lower()
                or query in c.key.lower()
                or query == c.id
            ]
        items.sort(key=lambda c: (-c.games, c.name))
        return [c.model_dump() for c in items]

    @app.get("/api/augments")
    def list_augments(rarity: str = "", q: str = "") -> list[dict[str, Any]]:
        query = q.strip().lower()
        rar = rarity.strip().lower()
        items = list(repo.augments.values())
        if rar:
            items = [a for a in items if a.rarity.value == rar]
        if query:
            items = [
                a
                for a in items
                if query in a.name.lower()
                or query in a.api_name.lower()
                or any(query in t.lower() for t in a.mechanism_tags)
            ]
        order = {"prismatic": 0, "gold": 1, "silver": 2}
        items.sort(key=lambda a: (order.get(a.rarity.value, 9), a.name))
        out = []
        for a in items:
            d = a.model_dump()
            d["local_icon_url"] = f"/api/icons/augment/{a.id}"
            out.append(d)
        return out

    @app.post("/api/hextech/plan")
    def compute_plan(req: PlanRequest) -> dict[str, Any]:
        if not repo.is_loaded:
            raise HTTPException(
                status_code=503, detail="本地数据包尚未加载，请先执行热更新同步。"
            )
        plan = hextech_plugin.engine.build_next_plan(
            champion_id=req.champion_id,
            selected_augment_ids=req.selected_augment_ids,
            enemy_champion_ids=req.enemy_champion_ids,
            owned_item_ids=req.owned_item_ids,
            bench_champion_ids=req.bench_champion_ids,
            target_fun_build_id=req.target_fun_build_id,
        )
        return plan.model_dump()

    @app.post("/api/hextech/ai-coach")
    async def get_ai_coach(req: PlanRequest) -> dict[str, Any]:
        if not repo.is_loaded:
            raise HTTPException(status_code=503, detail="本地数据包尚未加载。")
        plan = hextech_plugin.engine.build_next_plan(
            champion_id=req.champion_id,
            selected_augment_ids=req.selected_augment_ids,
            enemy_champion_ids=req.enemy_champion_ids,
            owned_item_ids=req.owned_item_ids,
        )
        enemy_names = [
            repo.champions[eid].name
            for eid in req.enemy_champion_ids
            if eid in repo.champions
        ]
        return await ai_coach.generate_advice(plan, enemy_names=enemy_names)

    @app.post("/api/hextech/evaluate-offer")
    def evaluate_offer(req: OfferRequest) -> dict[str, Any]:
        if not repo.is_loaded:
            raise HTTPException(
                status_code=503, detail="本地数据包尚未加载，请先执行热更新同步。"
            )
        cand_ids = list(req.candidate_ids)
        slot_indices: list[int] | None = None
        if not cand_ids and req.ocr_texts:
            detected = vision_pipeline.match_ocr_texts(req.ocr_texts)
            cand_ids = [a.id for a in detected.matched_augments]
            slot_indices = detected.slot_indices
        evaluation = hextech_plugin.engine.evaluate_offer(
            champion_id=req.champion_id,
            candidate_ids=cand_ids,
            selected_augment_ids=req.selected_augment_ids,
            enemy_champion_ids=req.enemy_champion_ids,
            owned_item_ids=req.owned_item_ids,
            slot_indices=slot_indices,
            target_fun_build_id=req.target_fun_build_id,
        )
        hextech_plugin.set_last_offer(evaluation)
        return evaluation.model_dump()

    @app.post("/api/hextech/random-offer")
    def random_offer(req: RandomOfferRequest) -> dict[str, Any]:
        excluded = set(req.exclude_ids)
        pool = [
            a.id
            for a in repo.augments.values()
            if a.rarity == req.rarity and a.id not in excluded
        ]
        picked = random.sample(pool, min(req.count, len(pool)))
        return {"rarity": req.rarity.value, "candidate_ids": picked}

    # --- Phase 2 视觉扫描、截图测试与 ROI 校准接口 ---

    @app.get("/api/vision/roi-config")
    def get_roi_config() -> dict[str, Any]:
        return vision_pipeline.get_roi_config()

    @app.post("/api/vision/roi-config")
    def save_roi_config(payload: RoiProfilePayload) -> dict[str, Any]:
        try:
            return vision_pipeline.save_roi_config(payload.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/vision/roi-config")
    def reset_roi_config() -> dict[str, Any]:
        return vision_pipeline.reset_roi_config()

    @app.post("/api/vision/scan-screen")
    def scan_live_screen(champion_id: str | None = None) -> dict[str, Any]:
        caps = vision_pipeline.get_capabilities()
        if not caps["full_vision_ready"]:
            raise HTTPException(
                status_code=501,
                detail="尚未安装视觉依赖（mss / opencv / rapidocr），请在 Windows 运行 `uv sync --extra vision`。",
            )
        detected = vision_pipeline.capture_primary_screen_and_detect(check_gate=False)
        cid = champion_id or router.last_snapshot.champion_id
        if not detected.matched_augments:
            return {
                "raw_texts": detected.raw_texts,
                "matched_count": 0,
                "evaluation": None,
                "message": "未识别到匹配的海克斯标题，请确认游戏处于无边框三选一界面或在网页校准 ROI。",
            }
        if not cid:
            return {
                "raw_texts": detected.raw_texts,
                "matched_count": len(detected.matched_augments),
                "matched_augments": [a.model_dump() for a in detected.matched_augments],
                "evaluation": None,
                "message": "已识别出海克斯，但尚未检测到当前英雄。",
            }
        evaluation = hextech_plugin.engine.evaluate_offer(
            champion_id=cid,
            candidate_ids=[a.id for a in detected.matched_augments],
            selected_augment_ids=router.last_snapshot.selected_augment_ids,
            enemy_champion_ids=router.last_snapshot.enemy_champion_ids,
            owned_item_ids=router.last_snapshot.owned_item_ids,
            slot_indices=detected.slot_indices,
            target_fun_build_id=router.last_snapshot.target_fun_build_id,
        )
        hextech_plugin.set_last_offer(evaluation)
        return {
            "raw_texts": detected.raw_texts,
            "matched_count": len(detected.matched_augments),
            "evaluation": evaluation.model_dump(),
        }

    @app.post("/api/vision/upload-screenshot")
    async def upload_screenshot_ocr(
        champion_id: str,
        file: UploadFile = File(...),
    ) -> dict[str, Any]:
        caps = vision_pipeline.get_capabilities()
        if not (caps["opencv_ready"] and caps["rapidocr_ready"]):
            raise HTTPException(
                status_code=501,
                detail="当前环境未安装 opencv / rapidocr（可运行 `pip install -e '.[vision]'` 启用截图 OCR）。",
            )
        raw = await file.read()
        detected = vision_pipeline.detect_from_image_bytes(raw)
        evaluation = None
        if detected.matched_augments:
            evaluation = hextech_plugin.engine.evaluate_offer(
                champion_id=champion_id,
                candidate_ids=[a.id for a in detected.matched_augments],
            ).model_dump()
        return {
            "raw_texts": detected.raw_texts,
            "profile_used": detected.profile_used,
            "matched_augments": [a.model_dump() for a in detected.matched_augments],
            "evaluation": evaluation,
        }

    @app.post("/api/live/select-augment")
    def confirm_selected_augment(req: SelectAugmentRequest) -> dict[str, Any]:
        aid = str(req.augment_id)
        if aid not in router.last_snapshot.selected_augment_ids:
            router.last_snapshot.selected_augment_ids.append(aid)
        hextech_plugin.set_last_offer(None)
        return router.dispatch(router.last_snapshot)

    @app.post("/api/live/set-fun-build")
    def set_fun_build(req: SetFunBuildRequest) -> dict[str, Any]:
        router.last_snapshot.target_fun_build_id = req.fun_build_id or None
        return router.dispatch(router.last_snapshot)

    @app.get("/api/live")
    def poll_live_client() -> dict[str, Any]:
        snap = router.poll_once()
        return router.dispatch(snap)

    @app.get("/api/diagnostics")
    def get_diagnostics() -> dict[str, Any]:
        router.poll_once()
        diag = router.get_diagnostics()
        diag["live_2999_status"] = router.live.last_status
        return diag

    @app.websocket("/ws/live")
    async def ws_live(websocket: WebSocket) -> None:
        await websocket.accept()
        try:
            while True:
                snap = router.poll_once()
                payload = router.dispatch(snap)
                await websocket.send_json(payload)
                await asyncio.sleep(1.5)
        except WebSocketDisconnect:
            return

    return app
