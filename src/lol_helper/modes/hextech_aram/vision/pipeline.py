from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from lol_helper.core.models import AugmentInfo
from lol_helper.modes.hextech_aram.engine import HextechAramEngine

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RoiBox:
    """归一化坐标框 (0.0 ~ 1.0)，自动适配 1080p / 2K / 4K 无边框窗口。"""

    x: float
    y: float
    w: float
    h: float

    def to_pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        x1 = max(0, int(round(self.x * width)))
        y1 = max(0, int(round(self.y * height)))
        x2 = min(width, int(round((self.x + self.w) * width)))
        y2 = min(height, int(round((self.y + self.h) * height)))
        return x1, y1, x2, y2


@dataclass(frozen=True, slots=True)
class ResolutionProfile:
    name: str
    card_title_rois: tuple[RoiBox, RoiBox, RoiBox]
    gate_roi: RoiBox

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "card_title_rois": [asdict(r) for r in self.card_title_rois],
            "gate_roi": asdict(self.gate_roi),
        }


# 基于国服 16:9 实机截图精确标定的默认坐标（三卡中心 0.309 / 0.500 / 0.691，标题纵坐标 0.390..0.434）
DEFAULT_PROFILE_16_9 = ResolutionProfile(
    name="16:9",
    card_title_rois=(
        RoiBox(0.228, 0.390, 0.162, 0.044),  # 左卡标题
        RoiBox(0.419, 0.390, 0.162, 0.044),  # 中卡标题
        RoiBox(0.610, 0.390, 0.162, 0.044),  # 右卡标题
    ),
    # 底部中央蓝色「隐藏/展开卡片」按钮区域，特征极为稳定
    gate_roi=RoiBox(0.446, 0.762, 0.108, 0.052),
)

# 21:9 带鱼屏按 16:9 居中投影换算 (scale_x = (16/9)/(21/9) ≈ 0.762)
DEFAULT_PROFILE_21_9 = ResolutionProfile(
    name="21:9",
    card_title_rois=(
        RoiBox(0.293, 0.390, 0.123, 0.044),
        RoiBox(0.438, 0.390, 0.123, 0.044),
        RoiBox(0.584, 0.390, 0.123, 0.044),
    ),
    gate_roi=RoiBox(0.459, 0.762, 0.082, 0.052),
)


@dataclass(slots=True)
class DetectedOffer:
    raw_texts: list[str]
    matched_augments: list[AugmentInfo]
    slot_indices: list[int] = field(default_factory=list)
    profile_used: str = "text"
    elapsed_ms: float = 0.0


class AugmentVisionPipeline:
    """Phase 2 极速外部视觉与 OCR 管线（~35ms 识别三卡，零内存读取、零进程注入）。"""

    def __init__(
        self,
        engine: HextechAramEngine,
        icon_cache_dir: Path | None = None,
        roi_override_path: Path | None = None,
    ) -> None:
        self.engine = engine
        self.icon_cache_dir = icon_cache_dir
        self.roi_override_path = roi_override_path
        self._fast_ocr: Any = None
        self._full_ocr: Any = None
        self._last_scan_ts: float = 0.0
        self._last_detected_ids: tuple[str, ...] = ()

    def warmup(self) -> bool:
        """启动时后台预热极速 OCR 识别模型（约 0.3 秒），彻底消除首次按 F9 超时。"""
        try:
            self._get_fast_ocr()
            return True
        except Exception as exc:
            logger.debug("OCR 预热跳过（未安装视觉依赖）: %s", exc)
            return False

    def get_capabilities(self) -> dict[str, Any]:
        has_mss = self._can_import("mss")
        has_cv2 = self._can_import("cv2")
        has_ocr = self._can_import("rapidocr_onnxruntime")
        cached_icons = (
            len(list(self.icon_cache_dir.glob("*.png")))
            if self.icon_cache_dir and self.icon_cache_dir.exists()
            else 0
        )
        return {
            "screen_capture_ready": has_mss,
            "opencv_ready": has_cv2,
            "rapidocr_ready": has_ocr,
            "full_vision_ready": has_mss and has_cv2 and has_ocr,
            "ocr_warmed_up": self._fast_ocr is not None,
            "has_custom_roi": bool(
                self.roi_override_path and self.roi_override_path.exists()
            ),
            "cached_icon_templates": cached_icons,
            "install_hint": "uv sync --extra vision",
        }

    @staticmethod
    def _can_import(module_name: str) -> bool:
        try:
            __import__(module_name)
            return True
        except Exception:
            return False

    def get_roi_config(self) -> dict[str, Any]:
        if self.roi_override_path and self.roi_override_path.exists():
            try:
                data = json.loads(self.roi_override_path.read_text(encoding="utf-8"))
                return {"source": "custom", "profile": data}
            except Exception:
                pass
        return {
            "source": "calibrated_16_9",
            "profile": DEFAULT_PROFILE_16_9.to_dict(),
        }

    def save_roi_config(self, profile_dict: dict[str, Any]) -> dict[str, Any]:
        cards = [RoiBox(**c) for c in profile_dict["card_title_rois"]]
        if len(cards) != 3:
            raise ValueError("card_title_rois 必须包含左、中、右 3 个坐标框")
        gate = RoiBox(**profile_dict["gate_roi"])
        validated = ResolutionProfile(
            name=str(profile_dict.get("name") or "custom"),
            card_title_rois=(cards[0], cards[1], cards[2]),
            gate_roi=gate,
        )
        if not self.roi_override_path:
            raise ValueError("未配置 roi_override_path")
        self.roi_override_path.parent.mkdir(parents=True, exist_ok=True)
        self.roi_override_path.write_text(
            json.dumps(validated.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return {"saved": True, "profile": validated.to_dict()}

    def reset_roi_config(self) -> dict[str, Any]:
        if self.roi_override_path and self.roi_override_path.exists():
            self.roi_override_path.unlink()
        return {"reset": True, "profile": DEFAULT_PROFILE_16_9.to_dict()}

    def select_profile(self, width: int, height: int) -> ResolutionProfile:
        if self.roi_override_path and self.roi_override_path.exists():
            try:
                raw = json.loads(self.roi_override_path.read_text(encoding="utf-8"))
                cards = tuple(RoiBox(**c) for c in raw["card_title_rois"])
                gate = RoiBox(**raw["gate_roi"])
                if len(cards) == 3:
                    return ResolutionProfile(
                        name=raw.get("name", "custom"),
                        card_title_rois=cards,  # type: ignore[arg-type]
                        gate_roi=gate,
                    )
            except Exception as exc:
                logger.warning("读取自定义 ROI 配置失败，回退默认比例: %s", exc)

        aspect = width / max(1, height)
        if aspect >= 2.1:
            return DEFAULT_PROFILE_21_9
        return DEFAULT_PROFILE_16_9

    def _get_fast_ocr(self) -> Any:
        if self._fast_ocr is None:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-untyped]

            self._fast_ocr = RapidOCR(use_det=False, use_cls=False)
        return self._fast_ocr

    def _get_full_ocr(self) -> Any:
        if self._full_ocr is None:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-untyped]

            self._full_ocr = RapidOCR(use_cls=False)
        return self._full_ocr

    def _is_gate_crop_open(self, crop_bgr: Any) -> bool:
        """精确青蓝色门控判定（实机标定 BGR ≈ 100, 87, 32），免疫极地冰面和白光误触。"""
        if crop_bgr is None or crop_bgr.size == 0:
            return False
        b_mean = float(crop_bgr[:, :, 0].mean())
        g_mean = float(crop_bgr[:, :, 1].mean())
        r_mean = float(crop_bgr[:, :, 2].mean())
        return (
            65.0 <= b_mean <= 155.0
            and 55.0 <= g_mean <= 135.0
            and r_mean <= 72.0
            and (b_mean - r_mean) >= 38.0
            and (g_mean - r_mean) >= 28.0
        )

    def is_gate_likely_open(self, frame_bgr: Any) -> bool:
        h, w = frame_bgr.shape[:2]
        profile = self.select_profile(w, h)
        x1, y1, x2, y2 = profile.gate_roi.to_pixels(w, h)
        return self._is_gate_crop_open(frame_bgr[y1:y2, x1:x2])

    def is_gate_open_on_screen(self) -> bool:
        """超轻量局部门控截屏：仅截取底部青蓝按钮 ~40KB 区域（<0.5ms，不截全屏，极省性能）。"""
        import mss  # type: ignore[import-untyped]
        import numpy as np  # type: ignore[import-untyped]

        with mss.mss() as sct:
            mon = sct.monitors[1]
            w, h = int(mon["width"]), int(mon["height"])
            profile = self.select_profile(w, h)
            x1, y1, x2, y2 = profile.gate_roi.to_pixels(w, h)
            region = {
                "left": int(mon["left"]) + x1,
                "top": int(mon["top"]) + y1,
                "width": max(4, x2 - x1),
                "height": max(4, y2 - y1),
            }
            shot = np.array(sct.grab(region))
        return self._is_gate_crop_open(shot[:, :, :3])

    def classify_screen_click(
        self, px: int, py: int, width: int, height: int
    ) -> tuple[str, int] | None:
        """判断鼠标左键点击是否落在左/中/右三张海克斯卡片或下方三个刷新按钮上。"""
        if width <= 0 or height <= 0:
            return None
        nx = px / width
        ny = py / height
        profile = self.select_profile(width, height)

        # 三张卡片点击区（按卡片标题 ROI 中心向外扩展至整张卡片主体 y=0.175..0.678）
        for idx, box in enumerate(profile.card_title_rois):
            cx = box.x + box.w * 0.5
            half_w = box.w * 0.54
            if (cx - half_w) <= nx <= (cx + half_w):
                if 0.175 <= ny <= 0.678:
                    return ("pick", idx)
                if 0.682 <= ny <= 0.738 and abs(nx - cx) <= box.w * 0.28:
                    return ("reroll", idx)
        return None

    def match_ocr_texts(
        self, raw_texts: list[str], profile_name: str = "text", elapsed_ms: float = 0.0
    ) -> DetectedOffer:
        matched: list[AugmentInfo] = []
        slot_indices: list[int] = []
        seen_ids: set[str] = set()
        for idx, txt in enumerate(raw_texts):
            aug = self.engine.resolve_augment_by_ocr_text(txt)
            if aug is not None and aug.id not in seen_ids:
                seen_ids.add(aug.id)
                matched.append(aug)
                slot_indices.append(idx)
        return DetectedOffer(
            raw_texts=raw_texts,
            matched_augments=matched,
            slot_indices=slot_indices,
            profile_used=profile_name,
            elapsed_ms=round(elapsed_ms, 1),
        )

    @staticmethod
    def _extract_rec_text(res: Any) -> str:
        if not res:
            return ""
        parts: list[str] = []
        for item in res:
            if isinstance(item, (list, tuple)) and item:
                # use_det=False 返回 [[text, score]]；use_det=True 返回 [[box, text, score]]
                if isinstance(item[0], str):
                    parts.append(item[0])
                elif len(item) >= 2 and isinstance(item[1], str):
                    parts.append(item[1])
        return "".join(parts).strip()

    def _ocr_single_card_title(
        self, frame_bgr: Any, box: RoiBox, min_score: float = 65.0
    ) -> tuple[str, AugmentInfo | None]:
        import cv2  # type: ignore[import-untyped]

        h, w = frame_bgr.shape[:2]
        x1, y1, x2, y2 = box.to_pixels(w, h)
        crop = frame_bgr[y1:y2, x1:x2]
        if crop.size == 0:
            return "", None

        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        bright_cols = gray.max(axis=0) > 130
        trimmed = crop
        if bright_cols.any():
            xs = bright_cols.nonzero()[0]
            pad = max(6, int(crop.shape[0] * 0.28))
            trimmed = crop[:, max(0, int(xs[0]) - pad) : min(crop.shape[1], int(xs[-1]) + pad)]

        fast_ocr = self._get_fast_ocr()
        res, _ = fast_ocr(trimmed, use_det=False, use_cls=False, use_rec=True)
        raw_text = self._extract_rec_text(res)
        matched = (
            self.engine.resolve_augment_by_ocr_text(raw_text, min_score=min_score)
            if raw_text
            else None
        )
        if matched is not None:
            return raw_text, matched

        y1_fb = max(0, int(round((box.y - 0.012) * h)))
        y2_fb = min(h, int(round((box.y + box.h + 0.012) * h)))
        fb_crop = frame_bgr[y1_fb:y2_fb, x1:x2]
        if fb_crop.shape[0] < 54:
            fb_crop = cv2.resize(fb_crop, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        full_ocr = self._get_full_ocr()
        res_fb, _ = full_ocr(fb_crop, use_cls=False)
        fb_text = self._extract_rec_text(res_fb)
        fb_matched = (
            self.engine.resolve_augment_by_ocr_text(fb_text, min_score=min_score)
            if fb_text
            else None
        )
        return (fb_text or raw_text), fb_matched

    def detect_from_bgr_frame(
        self, frame_bgr: Any, min_score: float = 65.0
    ) -> DetectedOffer:
        t0 = time.perf_counter()
        h, w = frame_bgr.shape[:2]
        profile = self.select_profile(w, h)

        raw_texts: list[str] = []
        matched: list[AugmentInfo] = []
        slot_indices: list[int] = []
        seen_ids: set[str] = set()

        for idx, box in enumerate(profile.card_title_rois):
            txt, aug = self._ocr_single_card_title(frame_bgr, box, min_score=min_score)
            raw_texts.append(txt)
            if aug is not None and aug.id not in seen_ids:
                seen_ids.add(aug.id)
                matched.append(aug)
                slot_indices.append(idx)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self._last_scan_ts = time.time()
        self._last_detected_ids = tuple(a.id for a in matched)
        return DetectedOffer(
            raw_texts=raw_texts,
            matched_augments=matched,
            slot_indices=slot_indices,
            profile_used=profile.name,
            elapsed_ms=round(elapsed_ms, 1),
        )

    def detect_from_image_bytes(self, raw_bytes: bytes) -> DetectedOffer:
        import cv2  # type: ignore[import-untyped]
        import numpy as np  # type: ignore[import-untyped]

        arr = np.frombuffer(raw_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("无法解码上传的图片文件，请使用 PNG/JPG 格式")
        return self.detect_from_bgr_frame(img)

    def detect_from_image_file(self, image_path: Path) -> DetectedOffer:
        import cv2  # type: ignore[import-untyped]

        img = cv2.imread(str(image_path))
        if img is None:
            raise FileNotFoundError(f"无法读取截图文件: {image_path}")
        return self.detect_from_bgr_frame(img)

    def capture_primary_screen_and_detect(self, check_gate: bool = False) -> DetectedOffer:
        """高性能截屏识卡：
        - 门控开启时，先仅截 40KB 蓝色按钮小块，未弹窗直接 <0.5ms 返回，完全不截全屏！
        - 识别阶段也仅截取中间细长标题条带（比截全屏省 90%+ 内存带宽）。
        """
        import mss  # type: ignore[import-untyped]
        import numpy as np  # type: ignore[import-untyped]

        t0 = time.perf_counter()
        if check_gate and not self.is_gate_open_on_screen():
            return DetectedOffer(raw_texts=[], matched_augments=[], profile_used="gate_closed")

        with mss.mss() as sct:
            mon = sct.monitors[1]
            w, h = int(mon["width"]), int(mon["height"])
            profile = self.select_profile(w, h)
            # 仅截取包含三张卡标题的局部横向条带（y=0.37..0.46，高度仅占屏幕 9%！）
            band_y1 = max(0, int(round(0.370 * h)))
            band_y2 = min(h, int(round(0.460 * h)))
            region = {
                "left": int(mon["left"]),
                "top": int(mon["top"]) + band_y1,
                "width": w,
                "height": max(16, band_y2 - band_y1),
            }
            shot = np.array(sct.grab(region))

        band_bgr = shot[:, :, :3]
        band_h = band_bgr.shape[0]
        min_score = 78.0 if check_gate else 65.0

        raw_texts: list[str] = []
        matched: list[AugmentInfo] = []
        slot_indices: list[int] = []
        seen_ids: set[str] = set()

        for idx, box in enumerate(profile.card_title_rois):
            # 将全屏归一化 y 换算为条带局部归一化 y
            y1_abs = box.y * h - band_y1
            rel_box = RoiBox(
                x=box.x,
                y=max(0.0, y1_abs / max(1, band_h)),
                w=box.w,
                h=min(1.0, (box.h * h) / max(1, band_h)),
            )
            txt, aug = self._ocr_single_card_title(band_bgr, rel_box, min_score=min_score)
            raw_texts.append(txt)
            if aug is not None and aug.id not in seen_ids:
                seen_ids.add(aug.id)
                matched.append(aug)
                slot_indices.append(idx)

        # 自动门控模式下必须至少高置信度命中 2 张卡，杜绝团战蓝光误弹出！
        if check_gate and len(matched) < 2:
            return DetectedOffer(raw_texts=raw_texts, matched_augments=[], profile_used="low_conf")

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self._last_scan_ts = time.time()
        self._last_detected_ids = tuple(a.id for a in matched)
        return DetectedOffer(
            raw_texts=raw_texts,
            matched_augments=matched,
            slot_indices=slot_indices,
            profile_used=profile.name,
            elapsed_ms=round(elapsed_ms, 1),
        )

    def match_icon_patch(
        self, patch_bgr: Any, min_similarity: float = 0.72
    ) -> AugmentInfo | None:
        if not self.icon_cache_dir or not self.icon_cache_dir.exists():
            return None
        import cv2  # type: ignore[import-untyped]

        target = cv2.resize(patch_bgr, (32, 32))
        best_id: str | None = None
        best_score = -1.0

        for png in self.icon_cache_dir.glob("*.png"):
            tpl = cv2.imread(str(png))
            if tpl is None:
                continue
            tpl_resized = cv2.resize(tpl, (32, 32))
            res = cv2.matchTemplate(target, tpl_resized, cv2.TM_CCOEFF_NORMED)
            score = float(res[0][0])
            if score > best_score:
                best_score = score
                best_id = png.stem

        if best_id and best_score >= min_similarity:
            return self.engine.repo.augments.get(best_id)
        return None
