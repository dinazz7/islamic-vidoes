"""ElevenLabs text-to-speech for English and Arabic narration.

* The API key is read from the ELEVENLABS_API_KEY environment variable - never from files.
* Every request uses the /with-timestamps endpoint so captions can be synced to the voice.
* Results are cached by (text, voice, settings) so re-running a pipeline never re-spends credits.
* Each billed request is appended to logs/elevenlabs_usage.jsonl.
* Quranic verses are never sent here (see recitation in sources.py).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from pathlib import Path

import requests

from .core import LOG_DIR, ROOT, StudioError, log, voices_config

API = "https://api.elevenlabs.io"
LANGUAGE_CODE_MODELS = {"eleven_flash_v2_5", "eleven_turbo_v2_5", "eleven_v3"}


def _key() -> str:
    key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    if not key:
        raise StudioError("ELEVENLABS_API_KEY is not set. Add it to your environment (see README) to generate narration.")
    return key


def _headers() -> dict:
    return {"xi-api-key": _key(), "Accept": "application/json"}


def _check(r: requests.Response) -> dict:
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except ValueError:
            detail = r.text
        if isinstance(detail, dict):
            detail = detail.get("message", detail)
        raise StudioError(f"ElevenLabs API error {r.status_code}: {detail}")
    return r.json()


def subscription() -> dict:
    d = _check(requests.get(f"{API}/v1/user/subscription", headers=_headers(), timeout=30))
    return {k: d.get(k) for k in ("tier", "character_count", "character_limit", "next_character_count_reset_unix", "status")}


def list_voices() -> list[dict]:
    voices, token = [], None
    while True:
        params = {"page_size": 100}
        if token:
            params["next_page_token"] = token
        d = _check(requests.get(f"{API}/v2/voices", headers=_headers(), params=params, timeout=30))
        for v in d.get("voices", []):
            labels = v.get("labels") or {}
            voices.append({"voice_id": v["voice_id"], "name": v["name"], "category": v.get("category"),
                           "labels": labels, "preview_url": v.get("preview_url"),
                           "languages": [x.get("language") for x in (v.get("verified_languages") or [])]})
        if not d.get("has_more"):
            return voices
        token = d.get("next_page_token")


def score_voice(v: dict, prefer: dict) -> int:
    lab = {k: str(val).lower() for k, val in (v.get("labels") or {}).items()}
    score = 0
    for k, wanted in prefer.items():
        wanted = wanted if isinstance(wanted, list) else [wanted]
        have = lab.get(k, "")
        if k == "language":
            have = " ".join([have] + [str(x).lower() for x in v.get("languages") or []])
        if any(str(w).lower() in have for w in wanted):
            score += 3 if k in ("gender", "language") else 2
    return score


def auto_select_voices(save: bool = True) -> dict:
    """Pick the best-matching voices from the account for any role that has no voice yet."""
    from .core import save_voices_config
    cfg = voices_config()
    voices = list_voices()
    if not voices:
        raise StudioError("Your ElevenLabs account has no voices available.")
    for role in ("english_narration", "arabic_narration"):
        if cfg[role].get("voice_id"):
            continue
        best = max(voices, key=lambda v: score_voice(v, cfg[role].get("prefer", {})))
        cfg[role]["voice_id"], cfg[role]["voice_name"] = best["voice_id"], best["name"]
        log.info("Selected %s voice: %s (%s)", role, best["name"], best["voice_id"])
    if save:
        save_voices_config(cfg)
    return cfg


def _record_usage(role: str, chars: int, voice_id: str, model: str) -> None:
    LOG_DIR.mkdir(exist_ok=True)
    with open(LOG_DIR / "elevenlabs_usage.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "role": role, "chars": chars,
                            "voice_id": voice_id, "model": model}) + "\n")


def usage_summary() -> dict:
    p = LOG_DIR / "elevenlabs_usage.jsonl"
    if not p.exists():
        return {"requests": 0, "characters": 0}
    rows = [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
    return {"requests": len(rows), "characters": sum(r["chars"] for r in rows)}


def synthesize(text: str, role: str, out_path: Path, *, previous_text: str = "", next_text: str = "") -> dict:
    """Generate speech + character alignment. Returns {"audio": path, "alignment": {...}, "cached": bool}."""
    cfg = voices_config()[role]
    voice_id = cfg.get("voice_id")
    if not voice_id:
        raise StudioError(f"No voice selected for {role}. Choose one in the dashboard or run `python main.py voices --auto`.")
    settings = {k: cfg[k] for k in ("stability", "similarity_boost", "style", "use_speaker_boost", "speed") if k in cfg}
    body = {"text": text, "model_id": cfg["model_id"], "voice_settings": settings}
    if cfg["model_id"] in LANGUAGE_CODE_MODELS and cfg.get("language_code"):
        body["language_code"] = cfg["language_code"]
    if previous_text:
        body["previous_text"] = previous_text
    if next_text:
        body["next_text"] = next_text
    digest = hashlib.sha1(json.dumps([body, voice_id], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    cache_dir = ROOT / "audio" / ".tts_cache"
    cache_mp3, cache_json = cache_dir / f"{digest}.mp3", cache_dir / f"{digest}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if cache_mp3.exists() and cache_json.exists():
        out_path.write_bytes(cache_mp3.read_bytes())
        return {"audio": out_path, "alignment": json.loads(cache_json.read_text()), "cached": True}

    url = f"{API}/v1/text-to-speech/{voice_id}/with-timestamps?output_format=mp3_44100_128"
    last = None
    for attempt in range(3):
        try:
            r = requests.post(url, headers={**_headers(), "Content-Type": "application/json"}, json=body, timeout=120)
            if r.status_code == 429 or r.status_code >= 500:
                last = StudioError(f"ElevenLabs busy ({r.status_code}); retrying")
                time.sleep(4 * (attempt + 1))
                continue
            d = _check(r)
            break
        except requests.RequestException as e:
            last = e
            time.sleep(3 * (attempt + 1))
    else:
        raise StudioError(f"ElevenLabs request failed: {last}")
    audio = base64.b64decode(d["audio_base64"])
    alignment = d.get("alignment") or d.get("normalized_alignment") or {}
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_mp3.write_bytes(audio)
    cache_json.write_text(json.dumps(alignment, ensure_ascii=False))
    out_path.write_bytes(audio)
    _record_usage(role, len(text), voice_id, cfg["model_id"])
    log.info("TTS %s: %d chars -> %s", role, len(text), out_path.name)
    return {"audio": out_path, "alignment": alignment, "cached": False}


def preview(role: str, text: str | None = None) -> Path:
    sample = text or ("Assalamu alaikum. Welcome. Today we will learn a beautiful lesson together."
                      if role == "english_narration" else "السلام عليكم ورحمة الله. أهلاً بكم في درس جميل.")
    return synthesize(sample, role, ROOT / "audio" / "previews" / f"{role}.mp3")["audio"]
