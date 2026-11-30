"""v3: audio/video -> transcript via Groq Whisper (paid per use, cheap). Key in api_key.env in this folder
(GROQ_API_KEY=...), copied there by the user; it is read, never printed or moved.

  python run.py audio --source <audio URL | local file> --ticker T --event-type conference --title "..." --date D
Sources: any audio the user can legitimately access (IR webcast replay files, podcast episode MP3s, conference
replays, testimony). Only URLs the user gives are downloaded. Video pages (YouTube) need yt-dlp: ask first.
Audio is converted to 16 kHz mono MP3 and cut into 10-minute parts (Groq's upload limit is 25 MB).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import urllib.request
import uuid
from pathlib import Path

from . import http
from .config import Settings

GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
MODEL = "whisper-large-v3"


class NoKey(Exception):
    pass


def groq_key(cfg: Settings) -> str:
    env = cfg.root / "api_key.env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("GROQ_API_KEY="):
                k = line.split("=", 1)[1].strip().strip('"').strip("'")
                if k:
                    return k
    if os.environ.get("GROQ_API_KEY"):
        return os.environ["GROQ_API_KEY"]
    raise NoKey("no GROQ_API_KEY in api_key.env (copy your key there; it is never printed)")


def ffmpeg() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        from shutil import which
        exe = which("ffmpeg")
        if not exe:
            raise RuntimeError("ffmpeg missing: python -m pip install imageio-ffmpeg")
        return exe


def split_audio(src: Path, out_dir: Path, seconds: int = 600) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg(), "-y", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000",
                    "-b:a", "32k", "-f", "segment", "-segment_time", str(seconds), str(out_dir / "part_%03d.mp3")],
                   check=True)
    return sorted(out_dir.glob("part_*.mp3"))


def multipart(fields: dict, file_field: str, file_path: Path) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{file_path.name}"\r\n'
                 f"Content-Type: audio/mpeg\r\n\r\n".encode() + file_path.read_bytes() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def transcribe_part(key: str, part: Path) -> dict:
    body, ctype = multipart({"model": MODEL, "response_format": "verbose_json", "language": "en",
                             "temperature": "0"}, "file", part)
    req = urllib.request.Request(GROQ_URL, data=body, method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": ctype,
                                          "User-Agent": "TranscriptEngine/0.3"})
    with urllib.request.urlopen(req, timeout=300, context=http._ssl_context()) as r:
        return json.loads(r.read())


def paragraphs(segments: list[dict], gap_s: float = 1.5) -> list[str]:
    """Whisper segments -> paragraphs, breaking at pauses longer than gap_s (no speaker labels from Whisper)."""
    out, cur, last_end = [], [], None
    for s in segments:
        if last_end is not None and s.get("start", 0) - last_end > gap_s and cur:
            out.append(" ".join(cur).strip())
            cur = []
        cur.append(s.get("text", "").strip())
        last_end = s.get("end", 0)
    if cur:
        out.append(" ".join(cur).strip())
    return [p for p in out if p]


def run(cfg: Settings, source: str, ticker: str, event_type: str, title: str, day: str, company: str = "",
        speaker: str = "", log=print) -> dict:
    key = groq_key(cfg)
    work = Path(tempfile.mkdtemp(prefix="te_audio_"))
    if re.match(r"https?://", source):
        data = http.get(cfg, source, binary=True)
        src = work / ("input" + (Path(source.split("?")[0]).suffix or ".mp3"))
        src.write_bytes(data)
    else:
        src = Path(source)
    parts = split_audio(src, work / "parts")
    log(f"  audio: {len(parts)} part(s) of up to 10 minutes")
    texts, offset = [], 0.0
    for i, p in enumerate(parts):
        js = transcribe_part(key, p)
        for s in js.get("segments", []):
            s["start"] = s.get("start", 0) + offset
            s["end"] = s.get("end", 0) + offset
        texts += js.get("segments", [])
        offset += float(js.get("duration") or 600)
        log(f"  transcribed part {i + 1}/{len(parts)}")
    paras = paragraphs(texts)
    raw = cfg.data / "raw" / "audio" / ticker.upper() / f"{day}_{re.sub(r'[^a-z0-9]+', '-', title.lower())[:50]}.txt"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text("\n\n".join(paras), encoding="utf-8")
    who = speaker or (company or ticker)
    turns = [{"speaker": who, "role": "Speaker (audio, not diarised)" if not speaker else "Executive",
              "firm": "", "role_class": "executive", "section": "prepared", "text": p} for p in paras]
    return {"ticker": ticker.upper(), "company": company, "event_type": event_type, "date": day, "title": title,
            "source_url": source if re.match(r"https?://", source) else f"file://{Path(source).name}",
            "source_kind": "audio_transcribed", "source": "groq", "speakers": [], "turns": turns}
