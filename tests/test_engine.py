from __future__ import annotations

from fastapi.testclient import TestClient

from lol_helper.config import load_config
from lol_helper.core.lcu_client import classify_game_mode
from lol_helper.core.models import GameModeType, GamePhase, LiveGameSnapshot
from lol_helper.core.router import ModeRouter
from lol_helper.data.updater import DataRepository
from lol_helper.modes.classic.plugin import ClassicModePlugin
from lol_helper.modes.hextech_aram.engine import HextechAramEngine
from lol_helper.modes.hextech_aram.plugin import HextechAramPlugin
from lol_helper.web.app import create_app


def _loaded_repo() -> DataRepository:
    cfg = load_config()
    repo = DataRepository(cfg)
    assert repo.load_from_disk(), "请先运行 lol-helper-sync 生成本地缓存后再运行测试"
    return repo


def test_dual_mode_router_separates_classic_and_hextech() -> None:
    cfg = load_config()
    repo = _loaded_repo()
    router = ModeRouter(
        cfg,
        repo,
        {
            GameModeType.CLASSIC: ClassicModePlugin(),
            GameModeType.HEXTECH_ARAM: HextechAramPlugin(repo),
        },
    )

    assert classify_game_mode("CLASSIC") == GameModeType.CLASSIC
    assert classify_game_mode("KIWI") == GameModeType.HEXTECH_ARAM

    classic_res = router.dispatch(
        LiveGameSnapshot(
            phase=GamePhase.CHAMP_SELECT,
            mode=GameModeType.CLASSIC,
            champion_id="103",
            champion_name="九尾妖狐",
        )
    )
    assert classic_res["data"]["enabled"] is False

    hex_res = router.dispatch(
        LiveGameSnapshot(
            phase=GamePhase.IN_PROGRESS,
            mode=GameModeType.HEXTECH_ARAM,
            champion_id="103",
            champion_name="九尾妖狐",
        )
    )
    assert hex_res["data"]["plan"]["champion_id"] == "103"


def test_post_pick_dynamic_archetype_and_wishlist_shift() -> None:
    repo = _loaded_repo()
    engine = HextechAramEngine(repo)

    # 找到真实 ID：珠光护手 (1048)、易损 (1092)
    jg = next(a for a in repo.augments.values() if a.name == "珠光护手")
    vuln = next(a for a in repo.augments.values() if a.name == "易损")

    # 选前 vs 选完珠光护手后，阿狸(103) 的流派应锁定为法术暴击流，且易损协同分明显提升
    score_before = engine.score_augment("103", vuln.id, selected_augment_ids=[])
    score_after = engine.score_augment("103", vuln.id, selected_augment_ids=[jg.id])
    assert score_before is not None and score_after is not None
    assert score_after.synergy_bonus > score_before.synergy_bonus
    assert score_after.total_score > score_before.total_score

    plan = engine.build_next_plan("103", selected_augment_ids=[jg.id])
    assert plan.locked_archetype == "法术暴击流"
    assert len(plan.wishlist_by_rarity["prismatic"]) == 5
    assert len(plan.wishlist_by_rarity["gold"]) == 5
    assert len(plan.next_items) > 0
    assert len(plan.fun_builds) > 0


def test_ocr_fuzzy_matching_and_offer_evaluation() -> None:
    repo = _loaded_repo()
    engine = HextechAramEngine(repo)

    matched_jg = engine.resolve_augment_by_ocr_text("珠光户手")
    matched_eu = engine.resolve_augment_by_ocr_text("尤里咔")
    assert matched_jg is not None and matched_jg.name == "珠光护手"
    assert matched_eu is not None and matched_eu.name == "尤里卡"

    offer = engine.evaluate_offer(
        "103",
        candidate_ids=[matched_jg.id, matched_eu.id],
        selected_augment_ids=[],
    )
    assert offer.best_pick_id in {matched_jg.id, matched_eu.id}
    assert len(offer.candidates) == 2
    assert [c.slot_index for c in offer.candidates] == [0, 1]
    best_card = next(c for c in offer.candidates if c.augment_id == offer.best_pick_id)
    assert best_card.is_best is True
    assert any("🏆 上分最优" in b for b in best_card.badges)


def test_fastapi_endpoints_end_to_end() -> None:
    app = create_app()
    client = TestClient(app)

    st = client.get("/api/status").json()
    assert st["data_loaded"] is True
    assert st["manifest"]["augments_count"] >= 200

    eval_res = client.post(
        "/api/hextech/evaluate-offer",
        json={
            "champion_id": "103",
            "ocr_texts": ["珠光户手", "尤里咔", "歌利亚巨入"],
        },
    )
    assert eval_res.status_code == 200
    body = eval_res.json()
    assert len(body["candidates"]) == 3
    assert body["best_pick_id"] is not None

    # 验证海克斯本地图标代理缓存（返回真实 PNG 并落盘复用）
    first_id = body["candidates"][0]["augment_id"]
    icon_resp = client.get(f"/api/icons/augment/{first_id}")
    assert icon_resp.status_code == 200
    assert icon_resp.headers["content-type"].startswith("image/png")
    assert len(icon_resp.content) > 500


def test_vision_roi_profiles_and_fun_build_icons() -> None:
    from lol_helper.modes.hextech_aram.vision.pipeline import AugmentVisionPipeline

    repo = _loaded_repo()
    engine = HextechAramEngine(repo)
    vision = AugmentVisionPipeline(engine)

    p16 = vision.select_profile(2560, 1440)
    p21 = vision.select_profile(3440, 1440)
    assert p16.name == "16:9"
    assert p21.name == "21:9"
    assert len(p16.card_title_rois) == 3

    plan = engine.build_next_plan("103")
    assert plan.fun_builds
    assert any(ka.augment_id and ka.icon_url for ka in plan.fun_builds[0].key_augments)


def test_bench_ranking_ai_coach_and_roi_calibration() -> None:
    app = create_app()
    client = TestClient(app)

    # 1. 选人阶段备选池排行
    plan_resp = client.post(
        "/api/hextech/plan",
        json={"champion_id": "103", "bench_champion_ids": ["1", "10", "101"]},
    )
    assert plan_resp.status_code == 200
    bench = plan_resp.json()["bench_ranking"]
    assert len(bench) == 4
    assert any(b["is_current"] for b in bench)

    # 2. 本地规则战术点评降级（未配置 LLM API Key 时依然 200 返回实用点评）
    coach_resp = client.post(
        "/api/hextech/ai-coach",
        json={"champion_id": "103", "enemy_champion_ids": ["1"]},
    )
    assert coach_resp.status_code == 200
    assert "advice" in coach_resp.json()
    assert len(coach_resp.json()["advice"]) > 10

    # 3. ROI 校准保存 -> 读取 -> 重置闭环
    default_roi = client.get("/api/vision/roi-config").json()
    assert len(default_roi["profile"]["card_title_rois"]) == 3

    custom_profile = dict(default_roi["profile"])
    custom_profile["name"] = "test_2k"
    save_resp = client.post("/api/vision/roi-config", json=custom_profile)
    assert save_resp.status_code == 200
    assert save_resp.json()["saved"] is True

    loaded_roi = client.get("/api/vision/roi-config").json()
    assert loaded_roi["source"] == "custom"
    assert loaded_roi["profile"]["name"] == "test_2k"

    reset_resp = client.delete("/api/vision/roi-config")
    assert reset_resp.status_code == 200
    assert reset_resp.json()["reset"] is True


def test_cn_server_mode_and_live_2999_matching() -> None:
    from lol_helper.core.live_client import LiveClientReader

    repo = _loaded_repo()
    # 国服海克斯大乱斗：queueId=2400 或 gameMode=ARAM/KIWI 均应准确路由
    assert classify_game_mode("ARAM") == GameModeType.HEXTECH_ARAM
    assert classify_game_mode("", queue_id=2400) == GameModeType.HEXTECH_ARAM
    assert classify_game_mode("KIWI", queue_id=2400) == GameModeType.HEXTECH_ARAM

    # 模拟国服 2999 响应（召唤师名带 # 编号、英雄传中文称号或本名）
    reader = LiveClientReader(load_config())
    fake_raw = {
        "activePlayer": {"riotId": "召唤师小明#12345", "level": 7},
        "allPlayers": [
            {
                "riotIdGameName": "召唤师小明",
                "team": "ORDER",
                "championName": "阿狸",
                "rawChampionName": "game_character_displayname_Ahri",
                "items": [{"itemID": 2503}],
            },
            {
                "riotIdGameName": "敌方盖伦",
                "team": "CHAOS",
                "championName": "德玛西亚之力",
                "rawChampionName": "game_character_displayname_Garen",
                "items": [],
            },
        ],
        "gameData": {"gameMode": "ARAM", "gameTime": 180.5},
    }
    snap = reader.build_snapshot(fake_raw, repo.champions)
    assert snap.mode == GameModeType.HEXTECH_ARAM
    assert snap.champion_id == "103"
    assert snap.owned_item_ids == ["2503"]
    assert len(snap.enemy_champion_ids) == 1

    app = create_app()
    client = TestClient(app)
    diag = client.get("/api/diagnostics")
    assert diag.status_code == 200
    assert "lcu_status" in diag.json()


def test_embedded_web_server_in_background_thread_without_stdout() -> None:
    import socket
    import sys
    import time

    import httpx

    from lol_helper.desktop_app import start_embedded_web_server

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    app = create_app()
    old_out, old_err = sys.stdout, sys.stderr
    try:
        # 模拟 Windows pythonw.exe 无控制台（stdout/stderr 为 None）
        sys.stdout = None  # type: ignore[assignment]
        sys.stderr = None  # type: ignore[assignment]
        server, thread = start_embedded_web_server(app, "127.0.0.1", port)
        ok = False
        with httpx.Client(trust_env=False, timeout=1.0) as local_http:
            for _ in range(30):
                try:
                    r = local_http.get(f"http://127.0.0.1:{port}/api/status")
                    if r.status_code == 200 and r.json().get("data_loaded") is True:
                        ok = True
                        break
                except Exception:
                    time.sleep(0.1)
            html_r = local_http.get(f"http://127.0.0.1:{port}/")
        assert ok, "内置 Web 服务在子线程 + pythonw 模式下未能响应 /api/status"
        assert html_r.status_code == 200
        assert "海克斯大乱斗" in html_r.text
        server.should_exit = True
        thread.join(timeout=3.0)
    finally:
        sys.stdout, sys.stderr = old_out, old_err


def test_plan_caching_and_screen_click_classification() -> None:
    from lol_helper.modes.hextech_aram.vision.pipeline import AugmentVisionPipeline

    repo = _loaded_repo()
    plugin = HextechAramPlugin(repo)
    snap = LiveGameSnapshot(
        phase=GamePhase.IN_PROGRESS,
        mode=GameModeType.HEXTECH_ARAM,
        champion_id="103",
        champion_name="九尾妖狐",
        owned_item_ids=["2503"],
    )
    res1 = plugin.on_snapshot(snap)
    res2 = plugin.on_snapshot(snap)
    # 相同状态二次轮询直接命中缓存，plan_version 不递增
    assert res1["plan_version"] == res2["plan_version"]

    # 选完海克斯后，plan_version 递增触发 UI 刷新
    snap.selected_augment_ids.append("1048")
    res3 = plugin.on_snapshot(snap)
    assert res3["plan_version"] == res2["plan_version"] + 1

    # 验证 2K (2560x1440) 下左/中/右卡片与刷新按钮点击区域准确命中
    vision = AugmentVisionPipeline(plugin.engine)
    assert vision.classify_screen_click(int(0.309 * 2560), int(0.45 * 1440), 2560, 1440) == ("pick", 0)
    assert vision.classify_screen_click(int(0.500 * 2560), int(0.45 * 1440), 2560, 1440) == ("pick", 1)
    assert vision.classify_screen_click(int(0.691 * 2560), int(0.45 * 1440), 2560, 1440) == ("pick", 2)
    assert vision.classify_screen_click(int(0.500 * 2560), int(0.705 * 1440), 2560, 1440) == ("reroll", 1)
    assert vision.classify_screen_click(100, 100, 2560, 1440) is None

    # 验证中间卡未识别时，左卡仍为 slot 0、右卡仍为 slot 2（不标错为中卡）
    det_partial = vision.match_ocr_texts(["珠光户手", "", "尤里咔"])
    assert det_partial.slot_indices == [0, 2]
    ev_partial = plugin.engine.evaluate_offer(
        "103",
        [a.id for a in det_partial.matched_augments],
        slot_indices=det_partial.slot_indices,
    )
    assert [c.slot_index for c in ev_partial.candidates] == [0, 2]


def test_hero_specific_fun_build_selection_and_boosting() -> None:
    repo = _loaded_repo()
    engine = HextechAramEngine(repo)

    # 机器人(53)应优先匹配专属「纯AP核弹一钩秒杀流」，且不被错配软辅奶盾流
    blitz_default = engine.build_next_plan("53")
    fb_ids = [f.id for f in blitz_default.fun_builds]
    assert "fun_blitz_ap_nuke" in fb_ids
    assert fb_ids[0] == "fun_blitz_ap_nuke"
    assert "fun_enchanter_ring_of_death" not in fb_ids

    # 阿狸(103)不应被错配攻速特效加特林
    ahri_plan = engine.build_next_plan("103")
    assert "fun_onhit_fan" not in [f.id for f in ahri_plan.fun_builds]

    # 锁定机器人「纯AP核弹一钩秒杀流」后，出装切为 AP 装，且珠光护手/咒语裂变权重明显抬升
    blitz_ap = engine.build_next_plan("53", target_fun_build_id="fun_blitz_ap_nuke")
    assert "纯AP核弹一钩秒杀流" in blitz_ap.locked_archetype
    assert blitz_ap.next_items[0].item_id in {"3118", "4645", "3089", "3135"}

    jg = next(a for a in repo.augments.values() if a.name == "珠光护手")
    s_default = engine.score_augment("53", jg.id)
    s_ap = engine.score_augment("53", jg.id, target_fun_build_id="fun_blitz_ap_nuke")
    assert s_default is not None and s_ap is not None
    assert s_ap.total_score > s_default.total_score
