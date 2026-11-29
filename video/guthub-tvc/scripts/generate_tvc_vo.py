#!/usr/bin/env python3
"""Synthesize 60s TVC voiceover via existing MiniMax speech-2.8-hd clone, trim silence, and normalize to -16 LUFS."""

import hashlib
import json
import re
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "assets" / "audio" / "tvc-vo-script.json"
CACHE_DIR = ROOT / "assets" / "audio" / "minimax-cache"
OUT_DIR = ROOT / "assets" / "audio"
MANIFEST_PATH = OUT_DIR / "tvc-vo-manifest.json"

ENV_FILE = Path.home() / ".claude" / "series-studio" / ".env"
LEXICON_FILE = (
    Path.home() / "Desktop" / "Projects" / "YouTube-Channel" / "colon-and-code" / "voiceover" / "tw_lexicon.json"
)
ENDPOINT = "https://api.minimax.io/v1/t2a_v2"

EXTRA_LEX = {
    "更新": "(geng1)(xin1)",
    "給付": "(ji3)(fu4)",
    "條文": "(tiao2)(wen2)",
    "核准": "(he2)(zhun3)",
    "匿名": "(ni4)(ming2)",
    "審核": "(shen3)(he2)",
}


def load_lexicon() -> dict[str, str]:
    lex: dict[str, str] = {}
    if LEXICON_FILE.exists():
        raw = json.loads(LEXICON_FILE.read_text(encoding="utf-8"))
        for k, v in raw.items():
            if not k.startswith("_"):
                lex[k] = v
    lex.update(EXTRA_LEX)
    return lex


def prepare_text(text: str) -> str:
    t = text.replace("「", "").replace("」", "")
    t = t.replace("guthub.tw", "GutHub 點 T W")
    t = re.sub(r"\b(?:mCRC|TFDA|DOI|RAS|RSS)\b", lambda m: " ".join(m.group(0)), t)
    return t


def read_key() -> str:
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            if k.strip() == "MINIMAX_API_KEY":
                val = v.strip().strip("\"'")
                if val:
                    return val
    raise RuntimeError("MINIMAX_API_KEY missing")


def probe_duration(p: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(p),
        ],
        text=True,
    )
    return float(out.strip())


def call_minimax(payload: dict, key: str) -> dict:
    req = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.load(r)


def main() -> None:
    spec = json.loads(SCRIPT_PATH.read_text(encoding="utf-8"))
    lex = load_lexicon()
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    socket.getaddrinfo("api.minimax.io", 443)
    key = read_key()

    manifest = []
    total_usage = 0
    for seg in spec["segments"]:
        spoken = prepare_text(seg["text"])
        tones = [f"{w}/{lex[w]}" for w in sorted(lex, key=len, reverse=True) if w in spoken]
        payload = {
            "model": spec["model"],
            "text": spoken,
            "stream": False,
            "output_format": "hex",
            "language_boost": "auto",
            "subtitle_enable": True,
            "subtitle_type": "word",
            "voice_setting": {
                "voice_id": spec["cloneId"],
                "speed": spec["speed"],
                "vol": 1.0,
                "pitch": 0,
            },
            "audio_setting": {"sample_rate": 44100, "format": "mp3", "channel": 1},
        }
        if tones:
            payload["pronunciation_dict"] = {"tone": tones}

        sig = hashlib.sha1(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
        raw_mp3 = CACHE_DIR / f"{seg['id']}-{sig}.mp3"
        norm_wav = OUT_DIR / f"{seg['id']}.wav"

        if not raw_mp3.exists():
            for wait in (0, 5, 15, 30):
                if wait:
                    time.sleep(wait)
                resp = call_minimax(payload, key)
                br = resp.get("base_resp", {})
                if br.get("status_code") == 1002:
                    continue
                if br.get("status_code") not in (0, None):
                    raise RuntimeError(f"MiniMax error on {seg['id']}: {br}")
                raw_bytes = bytes.fromhex((resp.get("data") or {}).get("audio", ""))
                tmp = raw_mp3.with_suffix(".part")
                tmp.write_bytes(raw_bytes)
                tmp.replace(raw_mp3)
                usage = resp.get("extra_info", {}).get("usage_characters", 0)
                total_usage += usage
                print(f"✓ synthesized {seg['id']} (usage={usage})", flush=True)
                break
            else:
                raise SystemExit(f"Rate limit on {seg['id']}")

        # Trim MiniMax leading/trailing silence and normalize to -16 LUFS 48kHz mono WAV
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(raw_mp3),
                "-af",
                "silenceremove=start_periods=1:start_threshold=-45dB:detection=peak,areverse,silenceremove=start_periods=1:start_threshold=-45dB:detection=peak,areverse,loudnorm=I=-16:TP=-1.5:LRA=11",
                "-ar",
                "48000",
                "-ac",
                "1",
                str(norm_wav),
            ],
            check=True,
        )
        dur = round(probe_duration(norm_wav), 3)
        manifest.append(
            {
                "id": seg["id"],
                "role": seg["role"],
                "file": f"assets/audio/{norm_wav.name}",
                "durationSec": dur,
                "text": seg["text"],
                "spoken": spoken,
            }
        )
        print(f"  → {norm_wav.name}: {dur:.2f}s", flush=True)

    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Done. Total usage_characters={total_usage}, manifest={MANIFEST_PATH}")


if __name__ == "__main__":
    main()
