"""Pinned Opus-MT model files and verified local download support."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import urllib.request
from dataclasses import dataclass
from typing import Callable

from .languages import language_name, normalize_language_code
from . import paths

MODEL_ID = "gaudi/opus-mt-ja-en-ctranslate2"
MODEL_REVISION = "599e1e01d8e539db0eb9270e329bc5969803c20e"
MODEL_DIR_NAME = "opus-mt-ja-en-ctranslate2"
MARKER_NAME = ".uetl-model.json"
CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class ModelFile:
    filename: str
    size: int
    git_oid: str | None = None
    sha256: str | None = None


@dataclass(frozen=True)
class ModelSpec:
    source_lang: str
    target_lang: str
    model_id: str
    revision: str
    model_dir_name: str
    files: tuple[ModelFile, ...]
    license: str

    @property
    def size_bytes(self) -> int:
        return sum(item.size for item in _files_for(self))

    @property
    def model_card_url(self) -> str:
        return f"https://huggingface.co/{self.model_id}"


MODEL_FILES = (
    ModelFile("README.md", 6720, git_oid="0f1b5734718fc720532178d68a537582084d5fc9"),
    ModelFile("config.json", 215, git_oid="b5ba065f115cc729eb5379b9e81afb79f20b25f3"),
    ModelFile("generation_config.json", 293, git_oid="41c37811c1d603dc73e6fc006683f8d8f95f5b46"),
    ModelFile(
        "model.bin", 151106205,
        sha256="fcc505f9a24b43caf3514e5bc3fc1581bbe0b17cbf99d4eff136b7b5af4997e1",
    ),
    ModelFile("shared_vocabulary.json", 1208862, git_oid="bd73d3e71a657268ab007d495ecc6f48fcc4b0e6"),
    ModelFile(
        "source.spm", 781853,
        sha256="d0b5c3b10b5959f056ff2c86e2f2356129242ff1fc72d3a4a34d6a8c0eee4e57",
    ),
    ModelFile(
        "target.spm", 801883,
        sha256="35d89c704e270d441fade716a3931d49c43179400682edcca7f180694982a2f6",
    ),
    ModelFile("tokenizer_config.json", 42, git_oid="704dfc6fe07e213006d6985420124ce11bcf9c57"),
    ModelFile("vocab.json", 1501341, git_oid="7b29094ac717b78f5e536b624e991e555438790d"),
)
MODEL_SIZE_BYTES = sum(item.size for item in MODEL_FILES)

MODEL_SPECS = {
    ("ja", "en"): ModelSpec(
        "ja", "en", MODEL_ID, MODEL_REVISION, MODEL_DIR_NAME, (), "Apache-2.0"
    ),
    ("zh-CN", "en"): ModelSpec(
        "zh-CN", "en", "gaudi/opus-mt-zh-en-ctranslate2",
        "05d8fc158397bae0c65b8d46c858b6c18e094c12", "opus-mt-zh-en-ctranslate2",
        (
            ModelFile("README.md", 6720, git_oid="b3bc81892c325dceedd5d7aca88b8d82d745fb1d"),
            ModelFile("config.json", 215, git_oid="b5ba065f115cc729eb5379b9e81afb79f20b25f3"),
            ModelFile("generation_config.json", 293, git_oid="a43af728d2ddefe1ed73656ce004be6391c02e0a"),
            ModelFile(
                "model.bin", 155502615,
                sha256="a188bc45bce24635a1eb0cc42ad0b43afdad806b86af9beb3065bba11f3b212c",
            ),
            ModelFile("shared_vocabulary.json", 1303998, git_oid="cf70677458670a02f2cf5fbef9b3c479eadaf513"),
            ModelFile(
                "source.spm", 804677,
                sha256="e27a3a1b539f4959ec72ea60e453f49156289f95d4e6000b29332efc45616203",
            ),
            ModelFile(
                "target.spm", 806530,
                sha256="6a881f4717cd7265f53fea54fd3dc689c767c05338fac7a4590f3088cb2d7855",
            ),
            ModelFile("tokenizer_config.json", 44, git_oid="60000ab989b1eec84f7b0299368f9dd498cdab61"),
            ModelFile("vocab.json", 1617902, git_oid="3be15dddf54535a2257b485f32c8f9226352d5c4"),
        ),
        "Apache-2.0",
    ),
    ("ko", "en"): ModelSpec(
        "ko", "en", "gaudi/opus-mt-ko-en-ctranslate2",
        "ef4065ab94ebb50339607271df7746d5dfdb207e", "opus-mt-ko-en-ctranslate2",
        (
            ModelFile("README.md", 6720, git_oid="7832ef55e58286c57d657beeadb7d8b959d0e01e"),
            ModelFile("config.json", 215, git_oid="b5ba065f115cc729eb5379b9e81afb79f20b25f3"),
            ModelFile("generation_config.json", 293, git_oid="a43af728d2ddefe1ed73656ce004be6391c02e0a"),
            ModelFile(
                "model.bin", 155502615,
                sha256="51fbb28b5dcb5788178e2d105d8985d8e7ef915068678381077f19871dfa69f2",
            ),
            ModelFile("shared_vocabulary.json", 1405962, git_oid="7e5c14450079ee5c517dc47e2fd0203065288a1a"),
            ModelFile(
                "source.spm", 841805,
                sha256="c9496f7c2be9aecb84c751ae9f35a875915dde8e3892f652a5c76811ab2a0f49",
            ),
            ModelFile(
                "target.spm", 813126,
                sha256="f1531ac8576fe64267dfca0dc33950a6e9a2d3fd9e05346558ad7ea5ee0e65bf",
            ),
            ModelFile("tokenizer_config.json", 44, git_oid="3a726512d5167063f54dc9a373ce1a771d5d65b0"),
            ModelFile("vocab.json", 1719866, git_oid="71c319d7f4dea97b03d3fb74dc8442b8322dca5b"),
        ),
        "Apache-2.0",
    ),
    ("en", "zh-CN"): ModelSpec(
        "en", "zh-CN", "gaudi/opus-mt-en-zh-ctranslate2",
        "dcd22168f08b99dd34c62bc2195e31dc2f04e90b", "opus-mt-en-zh-ctranslate2",
        (
            ModelFile("README.md", 6720, git_oid="14f7ffae5e0002dc9427364ff298c3a750b8c31e"),
            ModelFile("config.json", 215, git_oid="b5ba065f115cc729eb5379b9e81afb79f20b25f3"),
            ModelFile("generation_config.json", 293, git_oid="f07859fcab98712b231d115475990a962eebc851"),
            ModelFile(
                "model.bin", 155502615,
                sha256="f24c2bb82368f7de0196882de1d8b644d2aa54ae2439c3142f263de8a64ea2a9",
            ),
            ModelFile("shared_vocabulary.json", 1303887, git_oid="93c0e4f87b8daea84b62dbbf24f92960411f606b"),
            ModelFile(
                "source.spm", 806435,
                sha256="5775ddc9e3ff2fae91554da56468ad35ff56edaba870fea74447bc7234bfdaa8",
            ),
            ModelFile(
                "target.spm", 804600,
                sha256="81dc94efa84e4025ef38d25d5d07429fe41e3eb29d44003f1db6fe98487b0052",
            ),
            ModelFile("tokenizer_config.json", 44, git_oid="af90e7a4c0e5e8f828e146bdb499c22cef85740e"),
            ModelFile("vocab.json", 1617791, git_oid="423d3deb0188828da557bb61494bf73e4b86d275"),
        ),
        "Apache-2.0",
    ),
    ("en", "ja"): ModelSpec(
        "en", "ja", "manancode/opus-mt-en-jap-ctranslate2-android",
        "41bef520d6b4dcd00b6a4420a7cb699313466684", "opus-mt-en-jap-ctranslate2",
        (
            ModelFile("README.md", 1256, git_oid="fcd12bf1df4624f9368f63a85061b2a643358b7b"),
            ModelFile("config.json", 223, git_oid="8bd04aedb22d96036248d689d6dade821fb05876"),
            ModelFile(
                "model.bin", 69830635,
                sha256="5a14145de747fe2a37c90e4ed392e1aa02414537fa97234211c89241e79807f9",
            ),
            ModelFile("shared_vocabulary.json", 1422145, git_oid="a915c274a76d76f37835f60e478b75a49d9817a9"),
            ModelFile(
                "source.spm", 508602,
                sha256="375cbed8885a6d369e0493acfc69a066010a86f98f9bac02430cbeb1726934a6",
            ),
            ModelFile(
                "target.spm", 1021944,
                sha256="7d5ec21daca7dccb7a9df371b699def40ddd9d0c24cef855e44e31a39b96af55",
            ),
            ModelFile("tokenizer_config.json", 848, git_oid="ef556237a0aee5252457f275a327fa0063c1876d"),
            ModelFile("vocab.json", 1734978, git_oid="043fb3aaa489778b5861a4ec632e24066c157646"),
        ),
        "Apache-2.0",
    ),
}

ProgressCallback = Callable[[str, int, int, int, int], None]


def available_pairs() -> tuple[tuple[str, str], ...]:
    """Every (source, target) pair that ships with a pinned offline model."""
    return tuple(sorted(MODEL_SPECS))


class ModelDownloadCancelled(Exception):
    """Raised when the user cancels an in-progress model download."""


def _files_for(spec: ModelSpec) -> tuple[ModelFile, ...]:
    if (spec.source_lang, spec.target_lang) == ("ja", "en"):
        return MODEL_FILES
    return spec.files


def get_model_spec(source_lang: str = "ja", target_lang: str = "en") -> ModelSpec:
    source = normalize_language_code(source_lang, "ja")
    target = normalize_language_code(target_lang, "en")
    spec = MODEL_SPECS.get((source, target))
    if spec is None:
        source_name = language_name(source, source)
        target_name = language_name(target, target)
        raise ValueError(
            f"No offline Opus-MT model is available for {source_name} -> {target_name}. "
            "Select Ollama for this language pair."
        )
    return spec


def model_dir(source_lang: str = "ja", target_lang: str = "en") -> str:
    spec = get_model_spec(source_lang, target_lang)
    return os.path.join(paths.model_cache_dir(), spec.model_dir_name)


def _git_blob_sha1(size: int):
    digest = hashlib.sha1()
    digest.update(f"blob {size}\0".encode("ascii"))
    return digest


def _is_valid_file(path: str, item: ModelFile) -> bool:
    if not os.path.isfile(path) or os.path.getsize(path) != item.size:
        return False

    sha256 = hashlib.sha256() if item.sha256 else None
    git_sha1 = _git_blob_sha1(item.size) if item.git_oid else None
    if sha256 is None and git_sha1 is None:
        return True

    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK_SIZE), b""):
            if sha256:
                sha256.update(chunk)
            if git_sha1:
                git_sha1.update(chunk)

    return (
        (sha256 is None or sha256.hexdigest() == item.sha256)
        and (git_sha1 is None or git_sha1.hexdigest() == item.git_oid)
    )


def is_model_installed(
    directory: str | None = None,
    source_lang: str = "ja",
    target_lang: str = "en",
) -> bool:
    """Check a model's completion marker and file sizes without hashing large weights."""
    spec = get_model_spec(source_lang, target_lang)
    files = _files_for(spec)
    directory = directory or model_dir(source_lang, target_lang)
    marker_path = os.path.join(directory, MARKER_NAME)
    try:
        with open(marker_path, encoding="utf-8") as stream:
            marker = json.load(stream)
        if not isinstance(marker, dict):
            return False
        if marker.get("model_id") != spec.model_id or marker.get("revision") != spec.revision:
            return False
        return all(
            os.path.isfile(os.path.join(directory, item.filename))
            and os.path.getsize(os.path.join(directory, item.filename)) == item.size
            for item in files
        )
    except (OSError, ValueError, TypeError):
        return False


def download_model(
    directory: str | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    source_lang: str = "ja",
    target_lang: str = "en",
) -> None:
    """Download a pinned language-pair model and verify every file."""
    spec = get_model_spec(source_lang, target_lang)
    files = _files_for(spec)
    model_url = f"https://huggingface.co/{spec.model_id}/resolve/{spec.revision}"
    directory = directory or model_dir(source_lang, target_lang)
    if is_model_installed(directory, source_lang, target_lang):
        if progress:
            progress("", spec.size_bytes, spec.size_bytes, len(files), len(files))
        return

    os.makedirs(directory, exist_ok=True)
    total = spec.size_bytes
    completed = 0

    for index, item in enumerate(files, start=1):
        if cancel_event and cancel_event.is_set():
            raise ModelDownloadCancelled()

        destination = os.path.join(directory, item.filename)
        if _is_valid_file(destination, item):
            completed += item.size
            if progress:
                progress(item.filename, completed, total, index, len(files))
            continue

        partial = destination + ".part"
        try:
            if os.path.exists(partial):
                os.remove(partial)

            request = urllib.request.Request(
                f"{model_url}/{item.filename}",
                headers={"User-Agent": "uetl/1.0"},
            )
            sha256 = hashlib.sha256() if item.sha256 else None
            git_sha1 = _git_blob_sha1(item.size) if item.git_oid else None
            written = 0
            with urllib.request.urlopen(request, timeout=60) as response, open(partial, "wb") as output:
                while True:
                    if cancel_event and cancel_event.is_set():
                        raise ModelDownloadCancelled()
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > item.size:
                        raise RuntimeError(f"unexpected file size for {item.filename}")
                    output.write(chunk)
                    if sha256:
                        sha256.update(chunk)
                    if git_sha1:
                        git_sha1.update(chunk)
                    if progress:
                        progress(item.filename, completed + written, total, index, len(files))

            if written != item.size:
                raise RuntimeError(
                    f"incomplete download for {item.filename}: expected {item.size} bytes, got {written}"
                )
            if sha256 and sha256.hexdigest() != item.sha256:
                raise RuntimeError(f"SHA-256 verification failed for {item.filename}")
            if git_sha1 and git_sha1.hexdigest() != item.git_oid:
                raise RuntimeError(f"Git object verification failed for {item.filename}")

            os.replace(partial, destination)
        except Exception:
            if os.path.exists(partial):
                os.remove(partial)
            raise

        completed += item.size
        if progress:
            progress(item.filename, completed, total, index, len(files))

    marker_path = os.path.join(directory, MARKER_NAME)
    marker_tmp = marker_path + ".tmp"
    try:
        with open(marker_tmp, "w", encoding="utf-8") as stream:
            json.dump(
                {
                    "model_id": spec.model_id,
                    "revision": spec.revision,
                    "files": [item.filename for item in files],
                },
                stream,
                indent=2,
            )
        os.replace(marker_tmp, marker_path)
    except Exception:
        if os.path.exists(marker_tmp):
            os.remove(marker_tmp)
        raise

    if not is_model_installed(directory, source_lang, target_lang):
        raise RuntimeError("download finished, but the model installation is incomplete")
