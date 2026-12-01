"""The models uetl recommends and what is known about them (size, VRAM, chat format)."""
from __future__ import annotations


# The four model sizes uetl recommends. All are
# uncensored Gemma 4 builds, tested with the uetl prompt and thinking off.
# ``vram_gb`` is what the model takes once loaded, in GiB; whether it fits a given
# video card is worked out from it (see Api.model_fit). ``params``, ``quant`` and
# ``size_bytes`` are what Ollama reports once the model is installed (/api/tags),
# so a suggestion shows the same facts as the Installed list.
MODEL_TIERS = [
    {
        "id": "extra_light",
        "name": "Extra light",
        # `ollama pull hf.co/...:Q6_K_P` works, but it also brings the vision/audio
        # projector (+1 GB download, +0.1 GB VRAM) that uetl never uses. uetl
        # downloads only the GGUF and registers it itself (see _install_gguf).
        # Q6_K_P beat Q4_K_P, IQ3_M and Q2_K_P in the comparison run.
        "model": "hauhau-gemma4-e2b-aggressive:Q6_K_P",
        "gguf": {
            "repo": "HauhauCS/Gemma-4-E2B-Uncensored-HauhauCS-Aggressive",
            "file": "Gemma-4-E2B-Uncensored-HauhauCS-Aggressive-Q6_K_P.gguf",
            # AP13: the commit the file is read from, and its SHA-256 (Hugging Face's LFS hash of
            # that file): a newer upload under the same name is not mixed into a resumed download
            "revision": "da8593c3e407afcd3e7da94ff2d69d77e2a28a48",
            "sha256": "8dd59a0e2d917c1ba518db07c4012d9ac34e5d6ae10f8e209f2a4c43c55fe7b7",
        },
        "label": "Gemma 4 E2B Q6 (HauhauCS)",
        "params": "4.6B",
        "quant": "Q6_K",
        "size_bytes": 3866958165,
        "vram_gb": 2.0,
    },
    {
        "id": "light",
        "name": "Light",
        "model": "hf.co/HauhauCS/Gemma-4-E4B-Uncensored-HauhauCS-Aggressive:Q4_K_M",
        "label": "Gemma 4 E4B (HauhauCS)",
        "params": "7.5B",
        "quant": "Q4_K_M",
        "size_bytes": 6325575400,
        "vram_gb": 3.3,
    },
    {
        "id": "medium",
        "name": "Medium",
        "model": "igorls/gemma-4-12B-it-qat-q4_0-unquantized-heretic:latest",
        "label": "Gemma 4 12B Q4 (igorls)",
        "params": "11.9B",
        "quant": "Q4_0",
        "size_bytes": 6975878233,
        "vram_gb": 7.6,
    },
    {
        "id": "full",
        "name": "Heavy",
        "model": "igorls/gemma-4-12B-it-qat-q4_0-unquantized-heretic:Q8_0",
        "label": "Gemma 4 12B Q8 (igorls)",
        "params": "11.9B",
        "quant": "Q8_0",
        "size_bytes": 12669645913,
        "vram_gb": 13.3,
    },
]

SUGGESTED_MODELS = [tier["model"] for tier in MODEL_TIERS]

def gb(size_bytes: int) -> float:
    """Decimal gigabytes, one decimal: what `ollama list` and Hugging Face show."""
    return round(size_bytes / 1000 ** 3, 1)

# How a model sits on the player's video card (Api.model_fit, and "fit" of every
# model_tiers tier); the interface (app.js) uses the same words.
FIT_FITS = "fits"                # with Windows and a game running: comfortable

FIT_TRY = "try"                  # with a game, but tight: worth a try, may be slow

FIT_CLOSED_ONLY = "closed_only"  # only with the game closed

FIT_NO = "no"                    # does not fit at all

FIT_UNKNOWN = "unknown"          # the card (or the model's size) could not be read

def mib_to_gib(mib: int | float) -> float:
    """What nvidia-smi calls MiB, as GiB with one decimal: 8188 MiB (an "8 GB" card) is 8.0."""
    return round((mib or 0) / 1024, 1)

# Gemma 4 chat format without the thinking block, for GGUFs uetl registers itself.
GEMMA4_TEMPLATE = (
    "{{ if .System }}<bos><|turn>system\n{{ .System }}<turn|>\n{{ end }}"
    "{{ if .Prompt }}<|turn>user\n{{ .Prompt }}<turn|>\n{{ end }}"
    "<|turn>model\n{{ .Response }}<turn|>\n"
)

GEMMA4_STOPS = ["<bos>", "<|turn>", "<turn|>", "<|turn>user"]
