"""Defaults of the config and of the translators, in one place.

The same value used to be written in three modules and they drifted apart: the URL in
``ai.py``, ``profiles.py`` and ``config.py``; ``keep_alive`` was ``2m`` in the config and
``30m`` in the translator; the batch was 4 in the config and 8 in the translators and the
bridge. Whoever needs a default imports it from here (rule 3 of the guide).

Changing a value here changes the default for anyone who configured nothing; the player's
config still wins.
"""
from __future__ import annotations

#: Ollama server, "generate" endpoint (what this program sends).
DEFAULT_URL = "http://127.0.0.1:11434/api/generate"
#: Lines per request.
DEFAULT_BATCH = 4
#: How long Ollama keeps the model in video memory between requests.
DEFAULT_KEEP_ALIVE = "2m"
#: Seconds to wait for a response.
DEFAULT_TIMEOUT = 600
DEFAULT_TEMPERATURE = 0.2
DEFAULT_NUM_CTX = 4096
DEFAULT_NUM_PREDICT = 1024
#: Each line of a multi-line text goes in a separate item ("auto" decides by backend/model).
DEFAULT_SPLIT_LINES = "auto"
#: Window language when there is no saved choice (first run only).
DEFAULT_UI_LANG = "en"
#: Translator of a config that does not exist yet (first run only): Google works right away,
#: with nothing to install. A config file without ``api.backend`` still means Ollama (the
#: ``DEFAULTS`` value and the ``or "ollama"`` fallbacks), so nobody who already uses the app is
#: switched to a web service without knowing.
FIRST_RUN_BACKEND = "google"
#: How much of the window shows (``ui_mode``): "simple" hides the tabs and options a player does
#: not need, "advanced" shows everything. Everyone starts in Simple, also a config from before
#: the modes existed (``config.ui_mode``).
UI_MODES = ("simple", "advanced")
DEFAULT_UI_MODE = "simple"
#: The AI setup test (``Api.ai_setup_test``): seconds per line, with the model loaded. Up to
#: ``AI_TEST_GOOD_SECONDS`` it is fast enough to play with; up to ``AI_TEST_SLOW_SECONDS`` it works
#: but is slow (new texts take a few seconds); above it, it is far too slow to play with. Chosen by
#: the user after a test of the smallest model on a processor alone (about 0.8 s per line on a fast
#: desktop processor, 0.13 s on a recent video card).
AI_TEST_GOOD_SECONDS = 1
AI_TEST_SLOW_SECONDS = 5

#: The range of each translator number (C14): (minimum, maximum, type). Outside it the
#: default applies (``translate_options``) or the save is refused (``set_settings``); the
#: Settings tab JavaScript uses the same table (W22).
SETTING_RANGES = {
    "timeout": (5, 3600, float),
    "temperature": (0.0, 2.0, float),
    "batch": (1, 64, int),
    "num_ctx": (512, 131072, int),
    "num_predict": (1, 32768, int),
}
SETTING_DEFAULTS = {
    "timeout": DEFAULT_TIMEOUT,
    "temperature": DEFAULT_TEMPERATURE,
    "batch": DEFAULT_BATCH,
    "num_ctx": DEFAULT_NUM_CTX,
    "num_predict": DEFAULT_NUM_PREDICT,
}


def setting_number(key: str, value):
    """``value`` as the number setting ``key``, or ``None`` when it is not one in its range.

    Accepts numbers and numeric text; refuses booleans, NaN, infinities and anything
    outside ``SETTING_RANGES``.
    """
    low, high, kind = SETTING_RANGES[key]
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):  # NaN, infinities
        return None
    if kind is int:
        if number != int(number):
            return None
        number = int(number)
    if not low <= number <= high:
        return None
    return number
