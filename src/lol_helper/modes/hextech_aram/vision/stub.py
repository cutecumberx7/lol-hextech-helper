"""向后兼容导出：核心实现已升级至 pipeline.py。"""

from lol_helper.modes.hextech_aram.vision.pipeline import (
    AugmentVisionPipeline as AugmentVisionStub,
    DetectedOffer,
)

__all__ = ["AugmentVisionStub", "DetectedOffer"]
