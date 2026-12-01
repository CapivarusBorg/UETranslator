"""Pure functions of the Ollama server: what address this is, how a network error is explained,
how much a GGUF weighs."""
from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request
from .ai import normalize_url
from .messages import msg


def is_native_url(url: str) -> bool:
    return normalize_url(url).rstrip("/").lower().endswith("/api/generate")


def endpoint_key(url: str) -> str:
    normalized = normalize_url(url).rstrip("/")
    return normalized.replace("://localhost:", "://127.0.0.1:").casefold()


def model_key(model: str) -> str:
    key = (model or "").strip().casefold()
    return key[:-len(":latest")] if key.endswith(":latest") else key


def net_error(exc: Exception) -> str:
    """Turns the raw urllib error into a short sentence for the UI."""
    text = str(exc)
    low = text.lower()
    # "recusou" is how Windows in Portuguese words "refused"
    if "10061" in text or "refused" in low or "recusou" in low:
        return msg("net_refused")
    if "timed out" in low or "timeout" in low:
        return msg("net_timeout")
    if "getaddrinfo" in low or "name or service not known" in low:
        return msg("net_host")
    return text if len(text) <= 160 else text[:157] + "..."


def ollama_down(exc: Exception) -> bool:
    """True when the failure means nothing is listening on that address.

    A refused connection is definitive: the model cannot be loaded, so an
    unload request is pointless and must not be retried or reported.
    """
    text = str(getattr(exc, "reason", "") or exc)
    low = text.lower()
    return (
        "10061" in text
        or "refused" in low
        or "recusou" in low
        or "getaddrinfo" in low
        or "name or service not known" in low
        or "no route to host" in low
    )


def is_local_url(url) -> bool:
    """True when the server address is this machine (the only Ollama uetl may touch)."""
    host = (urllib.parse.urlparse(normalize_url(url or "")).hostname or "").casefold()
    return host in ("127.0.0.1", "localhost", "::1")


# AP1: a listening port on this machine accepts in well under a millisecond, while Windows takes 2 s
# to refuse one that is closed (4 s for "localhost", which is tried on ::1 and then on 127.0.0.1).
PROBE_SECONDS = 0.25
# The text of the error raised when nothing listens: net_error and ollama_down read "10061"/"refused".
REFUSED_TEXT = "connection refused (10061): nothing is listening at {base}"


def listening_address(base: str, timeout: float = PROBE_SECONDS, tried: set | None = None) -> str:
    """The address of this machine that accepts a connection on the port of ``base`` ('' when none does).

    Only for a local ``base`` (see ``is_local_url``). Each address of the host (``localhost`` is
    ``::1`` and ``127.0.0.1``) gets ``timeout`` seconds. The answer is an IP literal, so the HTTP
    request that follows goes straight to the address that answered instead of waiting again for
    the one that refuses. ``tried`` (filled in) skips the addresses an earlier call already tried.
    """
    import socket  # noqa: PLC0415

    parts = urllib.parse.urlparse(base)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return ""
    seen = tried if tried is not None else set()
    for family, kind, proto, _name, address in infos:
        ip = address[0]
        if ip in seen:
            continue
        seen.add(ip)
        sock = socket.socket(family, kind, proto)
        sock.settimeout(timeout)
        try:
            sock.connect(address)
            return ip
        except OSError:
            continue
        finally:
            sock.close()
    return ""


def with_host(base: str, ip: str) -> str:
    """``base`` with its host replaced by the IP literal ``ip`` (in brackets for IPv6)."""
    parts = urllib.parse.urlparse(base)
    host = f"[{ip}]" if ":" in ip else ip
    netloc = f"{host}:{parts.port}" if parts.port else host
    return urllib.parse.urlunparse(parts._replace(netloc=netloc))


def gguf_total(resp, have: int) -> int:
    """Size of the whole file a download response belongs to; 0 when the server does not say."""
    headers = resp.headers
    whole = (headers.get("Content-Range") or "").rpartition("/")[2].strip()
    if whole.isdigit():  # "bytes 400-1023/1024" on a 206
        return int(whole)
    try:
        length = int(headers.get("Content-Length") or 0)
    except ValueError:
        return 0
    return have + length if length > 0 else 0
