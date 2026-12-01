"""Pinned RapidOCR/PP-OCR models used to triage textures for source-language text.

The models are small ONNX files (2-21 MB each) hosted by the RapidOCR project on
ModelScope.  They are downloaded on demand into the same per-user model cache as
the Opus-MT models and verified by SHA-256 before use.
"""
from __future__ import annotations

import hashlib
import os
import urllib.request
from dataclasses import dataclass
from typing import Callable, Iterable

from . import paths

MODEL_REVISION = "v3.10.0"
MODEL_ROOT = f"https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/{MODEL_REVISION}/onnx"
CHUNK = 1024 * 1024

ProgressCallback = Callable[[str, int, int], None]


@dataclass(frozen=True)
class OcrModel:
    key: str
    filename: str
    url: str
    sha256: str
    size_bytes: int
    kind: str  # det, rec or cls
    languages: tuple[str, ...]
    license: str = "Apache-2.0"

    @property
    def size_mb(self) -> float:
        return self.size_bytes / (1024 * 1024)


def _spec(key: str, filename: str, path: str, sha256: str, size_mb: float,
          kind: str, languages: Iterable[str]) -> OcrModel:
    return OcrModel(
        key=key,
        filename=filename,
        url=f"{MODEL_ROOT}/{path}/{filename}",
        sha256=sha256,
        size_bytes=int(size_mb * 1024 * 1024),
        kind=kind,
        languages=tuple(languages),
    )


# The detector is shared by every language.  The Japanese recognizer is the
# smallest option; the multilingual v5/v6 recognizers are slightly larger and
# are used for the final pass (or for other source languages).
DET_MULTI_MOBILE = _spec(
    "det_multi_mobile",
    "multi_PP-OCRv3_det_mobile.onnx",
    "PP-OCRv4/det",
    "5582933662898cd2b4c2eae8a7e5e4fbdff84773711f29db00a1cbd185059001",
    2.31,
    "det",
    ("multi",),
)
REC_JAPAN_V4 = _spec(
    "rec_japan_v4_mobile",
    "japan_PP-OCRv4_rec_mobile.onnx",
    "PP-OCRv4/rec",
    "e1075a67dba758ecfc7ebc78a10ae61c95ac8fb66a9c86fab5541e33f085cb7a",
    9.30,
    "rec",
    ("ja",),
)
REC_V5_MOBILE = _spec(
    "rec_v5_mobile",
    "ch_PP-OCRv5_rec_mobile.onnx",
    "PP-OCRv5/rec",
    "5825fc7ebf84ae7a412be049820b4d86d77620f204a041697b0494669b1742c5",
    15.86,
    "rec",
    ("ja", "zh", "zh-CN", "en"),
)
REC_V6_SMALL = _spec(
    "rec_v6_small",
    "PP-OCRv6_rec_small.onnx",
    "PP-OCRv6/rec",
    "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
    20.25,
    "rec",
    ("ja", "zh", "zh-CN", "en"),
)
CLS_V4 = _spec(
    "cls_v4_mobile",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
    "PP-OCRv4/cls",
    "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
    0.56,
    "cls",
    ("multi",),
)


def model_dir() -> str:
    return os.path.join(paths.model_cache_dir(), "ocr")


def model_path(model: OcrModel) -> str:
    return os.path.join(model_dir(), model.filename)


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_model_installed(model: OcrModel) -> bool:
    path = model_path(model)
    return os.path.isfile(path) and os.path.getsize(path) > 0 and _sha256(path) == model.sha256


def ensure_model(model: OcrModel, progress: ProgressCallback | None = None) -> str:
    """Return the local model path, downloading and verifying it if necessary."""
    os.makedirs(model_dir(), exist_ok=True)
    path = model_path(model)
    if is_model_installed(model):
        return path

    tmp = path + ".part"
    try:
        os.remove(tmp)
    except OSError:
        pass

    req = urllib.request.Request(model.url, headers={"User-Agent": "uetl-ocr/1.0"})
    with urllib.request.urlopen(req, timeout=120) as response, open(tmp, "wb") as fh:
        total = int(response.headers.get("Content-Length") or model.size_bytes)
        read = 0
        while True:
            chunk = response.read(CHUNK)
            if not chunk:
                break
            fh.write(chunk)
            read += len(chunk)
            if progress:
                progress(model.filename, read, total)

    digest = _sha256(tmp)
    if digest != model.sha256:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise RuntimeError(
            f"{model.filename}: SHA-256 mismatch (expected {model.sha256}, got {digest})"
        )
    os.replace(tmp, path)
    return path


def ensure_models(models: Iterable[OcrModel], progress: ProgressCallback | None = None) -> dict[str, str]:
    return {model.key: ensure_model(model, progress) for model in models}


def triage_models(source_lang: str = "ja") -> tuple[OcrModel, OcrModel, OcrModel]:
    """Detector, recognizer and orientation classifier used for the cheap pass."""
    code = (source_lang or "ja").lower()
    if code.startswith("ja"):
        rec = REC_JAPAN_V4
    elif code.startswith("zh") or code.startswith("en"):
        rec = REC_V5_MOBILE
    else:
        rec = REC_V5_MOBILE
    return DET_MULTI_MOBILE, rec, CLS_V4


def final_model(source_lang: str = "ja") -> OcrModel:
    """Higher-quality recognizer used only on textures that already passed triage."""
    code = (source_lang or "ja").lower()
    if code.startswith(("ja", "zh", "en")):
        return REC_V6_SMALL
    return REC_V5_MOBILE


def is_model_present(model: OcrModel) -> bool:
    """Cheap existence/size check; use is_model_installed when integrity matters."""
    path = model_path(model)
    return os.path.isfile(path) and os.path.getsize(path) > 0


def models_for(source_lang: str = "ja") -> list[OcrModel]:
    """Every model image translation needs for a source language, each once."""
    det, rec, cls = triage_models(source_lang)
    out: list[OcrModel] = []
    for model in (det, rec, cls, final_model(source_lang)):
        if model.key not in {item.key for item in out}:
            out.append(model)
    return out


def models_ready(source_lang: str = "ja") -> bool:
    """True when all the models of :func:`models_for` are on disk."""
    return all(is_model_present(model) for model in models_for(source_lang))


def supports_language(source_lang: str = "ja") -> bool:
    """True when a recognizer lists this source language.

    None of the pinned recognizers speaks Korean, so a ``ko`` profile would scan
    and dump textures that no model can read; the interface says so instead of
    starting a worker that never translates.
    """
    code = (source_lang or "ja").lower()
    if code.startswith("zh"):
        code = "zh"
    return any(
        model.kind == "rec"
        and any(lang.lower() == code or lang.lower().startswith(code + "-")
                for lang in model.languages)
        for model in models_for(source_lang)
    )
