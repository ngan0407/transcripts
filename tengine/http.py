"""Polite HTTP for the laptop runs: one request at a time, a minimum interval per host, an on-disk cache
(data/cache/<host>/<sha1>), honest User-Agent, no login, no paywall or bot-protection workarounds.
A 403/429 or a challenge page is reported as blocked and never retried with tricks.

Pages gathered in the user's Chrome (reader/*.js) are imported into the same cache with `put()`, so the
parsers see identical input whichever way a page was read.
"""

from __future__ import annotations

import gzip
import hashlib
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from .config import Settings

UA_BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) TranscriptEngine/0.1 (personal research; low rate)"
_last: dict[str, float] = {}


class Blocked(Exception):
    """The site refused (403/429/challenge). Not retried; read it another approved way or skip."""


def _key(url: str) -> str:
    return hashlib.sha1(url.encode()).hexdigest()


def cache_path(cfg: Settings, url: str, binary: bool = False) -> Path:
    host = urlparse(url).netloc or "local"
    return cfg.data / "cache" / host / (_key(url) + (".bin" if binary else ""))


def _ssl_context():
    """Verified TLS. Uses certifi's CA bundle when installed (Windows' own store can hold an expired
    intermediate: 'certificate has expired' on 30 Nov for investor.nvidia.com). Never disables verification."""
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def put(cfg: Settings, url: str, body: str) -> Path:
    p = cache_path(cfg, url)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")
    return p


def cached(cfg: Settings, url: str) -> str | None:
    p = cache_path(cfg, url)
    return p.read_text(encoding="utf-8") if p.exists() else None


def get(cfg: Settings, url: str, *, ua: str | None = None, max_age_s: float | None = None, binary: bool = False,
        accept: str = "text/html,application/json;q=0.9,*/*;q=0.8"):
    """Return text (or bytes if binary). Uses the cache unless older than max_age_s (None = forever)."""
    p = cache_path(cfg, url, binary)
    if p.exists() and (max_age_s is None or time.time() - p.stat().st_mtime < max_age_s):
        return p.read_bytes() if binary else p.read_text(encoding="utf-8", errors="replace")
    host = urlparse(url).netloc
    gaps = cfg["min_interval_s"]
    gap = float(gaps.get(host, gaps.get("default", 3.0)))
    wait = _last.get(host, 0) + gap - time.time()
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(url, headers={"User-Agent": ua or UA_BROWSER, "Accept": accept,
                                               "Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(req, timeout=40, context=_ssl_context()) as r:
            data = r.read()
            if r.headers.get("Content-Encoding") == "gzip":
                data = gzip.decompress(data)
    except urllib.error.HTTPError as e:
        _last[host] = time.time()
        if e.code in (401, 403, 429, 451):
            raise Blocked(f"{host} answered {e.code}") from e
        raise
    _last[host] = time.time()
    if not binary:
        text = data.decode("utf-8", errors="replace")
        low = text[:4000].lower()
        if "just a moment" in low and "cloudflare" in low or "captcha" in low[:2000]:
            raise Blocked(f"{host} returned a bot-check page")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return text
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return data
