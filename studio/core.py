"""Shared helpers: paths, settings, logging, cached HTTP, subprocess utilities."""
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
LOG_DIR = ROOT / "logs"
SOURCE_CACHE = ROOT / "research" / "sources"
STORYBOARDS = ROOT / "scripts" / "storyboards"

_settings: dict | None = None


class StudioError(RuntimeError):
    """An error that should be shown to the user as-is (no traceback needed)."""


def settings() -> dict:
    global _settings
    if _settings is None:
        _settings = json.loads((CONFIG_DIR / "settings.json").read_text(encoding="utf-8"))
    return _settings


def voices_config() -> dict:
    return json.loads((CONFIG_DIR / "voices.json").read_text(encoding="utf-8"))


def save_voices_config(data: dict) -> None:
    (CONFIG_DIR / "voices.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logging.getLogger().handlers:
        LOG_DIR.mkdir(exist_ok=True)
        fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S")
        fh = logging.FileHandler(LOG_DIR / "studio.log", encoding="utf-8")
        fh.setFormatter(fmt)
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        root.addHandler(fh)
        root.addHandler(sh)
    return logger


log = get_logger("studio")


def http_json(url: str, *, cache: bool = True, timeout: int = 30, retries: int = 3) -> Any:
    """GET a JSON document, caching the raw response under research/sources/ for provenance."""
    SOURCE_CACHE.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(url.encode()).hexdigest()[:16]
    path = SOURCE_CACHE / f"{key}.json"
    if cache and path.exists():
        return json.loads(path.read_text(encoding="utf-8"))["body"]
    last: Exception | None = None
    for attempt in range(retries):
        try:
            r = requests.get(url, timeout=timeout)
            r.raise_for_status()
            body = r.json()
            path.write_text(json.dumps({"url": url, "fetched": time.strftime("%Y-%m-%dT%H:%M:%S"), "body": body},
                                       ensure_ascii=False, indent=1), encoding="utf-8")
            return body
        except Exception as e:  # noqa: BLE001 - retried then re-raised
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise StudioError(f"Could not fetch {url}: {last}")


def download(url: str, dest: Path, timeout: int = 60) -> Path:
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = requests.get(url, timeout=timeout)
    r.raise_for_status()
    dest.write_bytes(r.content)
    return dest


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    log.debug("run: %s", " ".join(map(str, cmd)))
    res = subprocess.run(list(map(str, cmd)), capture_output=True, text=True, **kw)
    if res.returncode != 0:
        tail = (res.stderr or res.stdout)[-2500:]
        raise StudioError(f"Command failed ({res.returncode}): {' '.join(map(str, cmd[:6]))} ...\n{tail}")
    return res


def ffprobe_duration(path: Path) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path]).stdout
    return float(out.strip())


def ffprobe_streams(path: Path) -> dict:
    out = run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path]).stdout
    return json.loads(out)


def which(binary: str) -> str | None:
    return shutil.which(binary)


def load_storyboard(video_id: str) -> dict:
    p = STORYBOARDS / f"{video_id}.json"
    if not p.exists():
        raise StudioError(f"No storyboard named '{video_id}' in {STORYBOARDS}")
    return json.loads(p.read_text(encoding="utf-8"))


def save_storyboard(sb: dict) -> Path:
    STORYBOARDS.mkdir(parents=True, exist_ok=True)
    p = STORYBOARDS / f"{sb['id']}.json"
    p.write_text(json.dumps(sb, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return p


def list_storyboards() -> list[dict]:
    out = []
    for p in sorted(STORYBOARDS.glob("*.json")):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except json.JSONDecodeError:
            log.warning("Skipping unreadable storyboard %s", p)
    return out


def state_path(video_id: str) -> Path:
    return ROOT / "renders" / video_id / "state.json"


def load_state(video_id: str) -> dict:
    p = state_path(video_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def update_state(video_id: str, **changes) -> dict:
    p = state_path(video_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    st = load_state(video_id)
    st.update(changes)
    p.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    return st
