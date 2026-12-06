from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass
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

    def is_gate_likely_open(self, frame_bgr: Any) -> bool:
        """极低开销门控：检测底部青蓝色「隐藏卡片」按钮特征（耗时 < 1ms）。"""
        import cv2  # type: ignore[import-untyped]

        h, w = frame_bgr.shape[:2]
        profile = self.select_profile(w, h)
        x1, y1, x2, y2 = profile.gate_roi.to_pixels(w, h)
        crop = frame_bgr[y1:y2, x1:x2]
        if crop.size == 0:
            return False
        # 按钮呈青蓝色（B 和 G 通道明显高于 R 通道）
        b_mean = float(crop[:, :, 0].mean())
        g_mean = float(crop[:, :, 1].mean())
        r_mean = float(crop[:, :, 2].mean())
        return b_mean > r_mean + 22.0 and g_mean > r_mean + 15.0 and b_mean > 65.0

    def match_ocr_texts(
        self, raw_texts: list[str], profile_name: str = "text", elapsed_ms: float = 0.0
    ) -> DetectedOffer:
        matched: list[AugmentInfo] = []
        seen_ids: set[str] = set()
        for txt in raw_texts:
            aug = self.engine.resolve_augment_by_ocr_text(txt)
            if aug is not None and aug.id not in seen_ids:
                seen_ids.add(aug.id)
                matched.append(aug)
        return DetectedOffer(
            raw_texts=raw_texts,
            matched_augments=matched,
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

    def _ocr_single_card_title(self, frame_bgr: Any, box: RoiBox) -> tuple[str, AugmentInfo | None]:
        import cv2  # type: ignore[import-untyped]

        h, w = frame_bgr.shape[:2]
        x1, y1, x2, y2 = box.to_pixels(w, h)
        crop = frame_bgr[y1:y2, x1:x2]
        if crop.size == 0:
            return "", None

        # 1. 极速通道：基于白色文字亮度自动裁掉左右黑边，直接跑纯识别模型（~12ms/卡）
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
        matched = self.engine.resolve_augment_by_ocr_text(raw_text) if raw_text else None
        if matched is not None:
            return raw_text, matched

        # 2. 兜底通道：仅当极速通道未匹配到（例如特殊缩放比例偏移）时，扩大一点纵向区域跑完整 det+rec
        y1_fb = max(0, int(round((box.y - 0.012) * h)))
        y2_fb = min(h, int(round((box.y + box.h + 0.012) * h)))
        fb_crop = frame_bgr[y1_fb:y2_fb, x1:x2]
        if fb_crop.shape[0] < 54:
            fb_crop = cv2.resize(fb_crop, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        full_ocr = self._get_full_ocr()
        res_fb, _ = full_ocr(fb_crop, use_cls=False)
        fb_text = self._extract_rec_text(res_fb)
        fb_matched = self.engine.resolve_augment_by_ocr_text(fb_text) if fb_text else None
        return (fb_text or raw_text), fb_matched

    def detect_from_bgr_frame(self, frame_bgr: Any) -> DetectedOffer:
        t0 = time.perf_counter()
        h, w = frame_bgr.shape[:2]
        profile = self.select_profile(w, h)

        raw_texts: list[str] = []
        matched: list[AugmentInfo] = []
        seen_ids: set[str] = set()

        for box in profile.card_title_rois:
            txt, aug = self._ocr_single_card_title(frame_bgr, box)
            raw_texts.append(txt)
            if aug is not None and aug.id not in seen_ids:
                seen_ids.add(aug.id)
                matched.append(aug)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self._last_scan_ts = time.time()
        self._last_detected_ids = tuple(a.id for a in matched)
        return DetectedOffer(
            raw_texts=raw_texts,
            matched_augments=matched,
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
        import cv2  # type: ignore[import-untyped]
        import mss  # type: ignore[import-untyped]
        import numpy as np  # type: ignore[import-untyped]

        with mss.mss() as sct:
            monitor = sct.monitors[1]
            shot = np.array(sct.grab(monitor))
        frame_bgr = cv2.cvtColor(shot, cv2.COLOR_BGRA2BGR)
        if check_gate and not self.is_gate_likely_open(frame_bgr):
            return DetectedOffer(raw_texts=[], matched_augments=[], profile_used="gate_closed")
        return self.detect_from_bgr_frame(frame_bgr)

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
