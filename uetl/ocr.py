"""Cheap OCR used to decide which textures contain source-language text.

This module deliberately depends on optional packages (``rapidocr`` and
``onnxruntime``).  Importing :mod:`uetl.ocr` is safe; the runtime is only loaded
when an engine is actually created, so the rest of uetl keeps working without
the image-translation extras installed.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

import numpy as np
from PIL import Image

from . import ocr_models
from . import source_text
from .messages import msg
from .source_text import count_scripts  # noqa: F401  (image_pipeline imports it from here)


class OcrUnavailable(RuntimeError):
    """Raised when the optional OCR runtime is not installed."""


@dataclass
class OcrLine:
    text: str
    score: float
    box: list[list[float]]
    bbox: tuple[float, float, float, float]

    @property
    def width(self) -> float:
        return self.bbox[2] - self.bbox[0]

    @property
    def height(self) -> float:
        return self.bbox[3] - self.bbox[1]


@dataclass
class OcrResult:
    lines: list[OcrLine] = field(default_factory=list)
    scale: float = 1.0
    source: str = "auto"  # black, white or auto
    width: int = 0
    height: int = 0

    @property
    def score(self) -> float:
        return sum(line.score for line in self.lines)


def _bbox(points: Iterable[Iterable[float]]) -> tuple[float, float, float, float]:
    xs = [float(point[0]) for point in points]
    ys = [float(point[1]) for point in points]
    return min(xs), min(ys), max(xs), max(ys)


def _box_iou(first: tuple[float, float, float, float],
             second: tuple[float, float, float, float]) -> float:
    x0 = max(first[0], second[0])
    y0 = max(first[1], second[1])
    x1 = min(first[2], second[2])
    y1 = min(first[3], second[3])
    if x1 <= x0 or y1 <= y0:
        return 0.0
    intersection = (x1 - x0) * (y1 - y0)
    area_first = max(0.0, first[2] - first[0]) * max(0.0, first[3] - first[1])
    area_second = max(0.0, second[2] - second[0]) * max(0.0, second[3] - second[1])
    return intersection / max(1.0, area_first + area_second - intersection)


def _inside(inner, outer) -> float:
    """Share of the area of box ``inner`` that lies inside box ``outer``."""
    width = max(0.0, min(inner[2], outer[2]) - max(inner[0], outer[0]))
    height = max(0.0, min(inner[3], outer[3]) - max(inner[1], outer[1]))
    area = max(1e-6, (inner[2] - inner[0]) * (inner[3] - inner[1]))
    return width * height / area


def _merge_backgrounds(black: OcrResult, white: OcrResult) -> OcrResult:
    """Both background passes read the same texture; keep what each one found.

    A transparent label can have light and dark text at the same time: the pass
    over black reads the light text, the pass over white reads the dark one.
    Lines that both read (same place) are kept once, by the higher score.

    IM7: one pass may read a row whole and the other in pieces ("第一章　はじまり"
    against "第一章" + "はじまり"). A box with 60% or more inside another one is the
    same text, and each region keeps the segmentation of one pass only: the whole
    reading or its pieces, never both.
    """
    def same_text(first, second) -> bool:
        return (_box_iou(first, second) > 0.5 or _inside(first, second) >= 0.6
                or _inside(second, first) >= 0.6)

    lines = list(black.lines)
    for line in white.lines:
        overlapping = [kept for kept in lines if same_text(line.bbox, kept.bbox)]
        if not overlapping:
            lines.append(line)
            continue
        best = max(kept.score for kept in overlapping)
        if line.score > best:
            # This pass reads the region better: its segmentation replaces the other's.
            lines = [kept for kept in lines if not any(kept is other for other in overlapping)]
            lines.append(line)
    lines.sort(key=lambda item: (item.bbox[1], item.bbox[0]))
    best = black if black.score >= white.score else white
    return OcrResult(lines=lines, scale=best.scale, source="both",
                     width=best.width, height=best.height)


def is_source_text(text: str, source_lang: str = "ja") -> bool:
    """True when *text* looks like it belongs to the game's source language.

    The rule of :mod:`uetl.source_text` (the same as the mod's, where one ideogram
    alone counts: a menu label is often a single kanji).
    """
    return source_text.is_source_text((text or "").strip(), source_lang)


def _clean_text(text: str) -> str:
    return " ".join((text or "").replace("\u200b", "").split())


class OcrEngine:
    """RapidOCR wrapper with a cheap ``triage`` mode and a ``final`` mode."""

    def __init__(
        self,
        mode: str = "triage",
        source_lang: str = "ja",
        threads: int = 2,
        max_side: int | None = None,
        logger=None,
    ):
        self.mode = mode
        self.source_lang = source_lang or "ja"
        self.threads = max(1, int(threads))
        if max_side is None:
            self.max_side = 0 if mode == "final" else 960
        else:
            self.max_side = max(0, int(max_side))
        self.logger = logger or (lambda _message: None)
        self._engine = None
        self._model_paths: dict[str, str] = {}

    # ------------------------------------------------------------ lifecycle
    def _load(self) -> None:
        if self._engine is not None:
            return
        try:
            from rapidocr import (  # type: ignore
                EngineType,
                LangDet,
                LangRec,
                ModelType,
                OCRVersion,
                RapidOCR,
            )
        except Exception as exc:  # noqa: BLE001
            raise OcrUnavailable(
                "image OCR needs the optional packages: pip install -r requirements-images.txt"
            ) from exc

        if self.mode == "final":
            det = ocr_models.DET_MULTI_MOBILE
            rec = ocr_models.final_model(self.source_lang)
            det_limit = 1600
            max_side = 4000
        else:
            det, rec, _cls = ocr_models.triage_models(self.source_lang)
            det_limit = 960
            max_side = self.max_side or 960
        cls = ocr_models.CLS_V4

        self._model_paths = ocr_models.ensure_models((det, rec, cls))
        det_path = self._model_paths[det.key]
        rec_path = self._model_paths[rec.key]
        cls_path = self._model_paths[cls.key]

        # Map the recognizer to the enum used by RapidOCR.  The Japanese v4
        # model speaks PP-OCRv4; the multilingual v5/v6 models speak their own
        # generation.  ``lang_type=japan`` works for all three (tested).
        if rec.key == ocr_models.REC_JAPAN_V4.key:
            rec_version = OCRVersion.PPOCRV4
            rec_type = ModelType.MOBILE
        elif rec.key == ocr_models.REC_V6_SMALL.key:
            rec_version = OCRVersion.PPOCRV6
            rec_type = ModelType.SMALL
        else:
            rec_version = OCRVersion.PPOCRV5
            rec_type = ModelType.MOBILE

        params = {
            "Global.model_root_dir": ocr_models.model_dir(),
            "Global.log_level": "error",
            "Global.max_side_len": max_side,
            "Global.min_side_len": 30,
            "Global.use_cls": True,
            "Global.use_rec": True,
            "Global.use_det": True,
            "Det.engine_type": EngineType.ONNXRUNTIME,
            "Det.lang_type": LangDet.MULTI,
            "Det.model_type": ModelType.MOBILE,
            "Det.ocr_version": OCRVersion.PPOCRV4,
            "Det.model_path": det_path,
            "Det.limit_side_len": det_limit,
            "Det.limit_type": "max",
            "Rec.engine_type": EngineType.ONNXRUNTIME,
            "Rec.lang_type": LangRec.JAPAN,
            "Rec.model_type": rec_type,
            "Rec.ocr_version": rec_version,
            "Rec.model_path": rec_path,
            "Rec.rec_batch_num": 8,
            "Cls.engine_type": EngineType.ONNXRUNTIME,
            "Cls.lang_type": LangDet.CH,
            "Cls.model_type": ModelType.MOBILE,
            "Cls.ocr_version": OCRVersion.PPOCRV4,
            "Cls.model_path": cls_path,
            "EngineConfig.onnxruntime.intra_op_num_threads": self.threads,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            "EngineConfig.onnxruntime.use_cuda": False,
        }
        self.logger(msg("log_ocr_loading", mode=self.mode, det=det.key, rec=rec.key))
        self._engine = RapidOCR(params=params)
        self.logger(msg("log_ocr_ready", mode=self.mode))

    # --------------------------------------------------------------- reading
    def _run(self, image, scale: float, source: str) -> OcrResult:
        self._load()
        array = np.asarray(image.convert("RGB"))[:, :, ::-1]  # RGB -> BGR
        raw = self._engine(array)
        text_lines = getattr(raw, "txts", None) or []
        boxes = getattr(raw, "boxes", None)
        scores = getattr(raw, "scores", None)
        lines: list[OcrLine] = []
        if boxes is None:
            boxes = []
        for index, text in enumerate(text_lines):
            if index >= len(boxes):
                break
            text = _clean_text(str(text))
            if not text:
                continue
            score = float(scores[index]) if scores is not None and index < len(scores) else 0.0
            points = [[float(p[0]), float(p[1])] for p in boxes[index]]
            bbox = _bbox(points)
            if scale != 1.0:
                points = [[point[0] / scale, point[1] / scale] for point in points]
                bbox = tuple(value / scale for value in bbox)  # type: ignore[assignment]
            if not is_source_text(text, self.source_lang):
                continue
            lines.append(OcrLine(text=text, score=score, box=points, bbox=bbox))
        return OcrResult(
            lines=lines,
            scale=scale,
            source=source,
            width=image.width,
            height=image.height,
        )

    def read(self, image) -> OcrResult:
        """Run OCR and keep only lines in the configured source language.

        Transparent textures are common in UMG.  They are OCR'd twice, over a
        black and a white background, and both readings are merged: a label can
        have light and dark text at the same time.  Both variants have the same
        dimensions, so boxes stay valid.
        """
        image = image.convert("RGBA") if image.mode not in ("RGB", "RGBA") else image
        scale = 1.0
        if self.max_side and max(image.width, image.height) > self.max_side:
            scale = self.max_side / float(max(image.width, image.height))
            image = image.resize(
                (max(1, round(image.width * scale)), max(1, round(image.height * scale))),
                Image.Resampling.LANCZOS,
            )

        # Tiny labels (volume sliders, "OK", numbers) are often only 40-90 px
        # tall; upscaling before OCR reads the full word instead of one glyph.
        min_side = min(image.width, image.height)
        if min_side < 64:
            upscale = 3
        elif min_side < 128:
            upscale = 2
        else:
            upscale = 1
        if upscale > 1:
            image = image.resize(
                (image.width * upscale, image.height * upscale),
                Image.Resampling.LANCZOS,
            )
            scale *= upscale

        if image.mode == "RGBA":
            alpha = np.asarray(image.getchannel("A"))
            # A fully opaque texture does not need the white-background pass.
            if alpha.min() >= 250:
                return self._run(image.convert("RGB"), scale, "opaque")
            black = Image.new("RGBA", image.size, (0, 0, 0, 255))
            black.alpha_composite(image)
            white = Image.new("RGBA", image.size, (255, 255, 255, 255))
            white.alpha_composite(image)
            black_result = self._run(black.convert("RGB"), scale, "black")
            white_result = self._run(white.convert("RGB"), scale, "white")
            return _merge_backgrounds(black_result, white_result)

        return self._run(image.convert("RGB"), scale, "opaque")
