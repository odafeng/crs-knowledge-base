#!/usr/bin/env python3
"""Generate GutHub launch video narration via existing MiniMax speech-2.8-hd clone.

Reads MINIMAX_API_KEY directly from ~/.claude/series-studio/.env (never copied into repo)
and applies Taiwan pronunciation overrides from colon-and-code's tw_lexicon.json.

Usage:
  python3 scripts/generate_minimax_vo.py --dry
  python3 scripts/generate_minimax_vo.py --generate
"""

import argparse
import hashlib
import json
import re
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "assets" / "audio" / "voiceover-script.json"
CACHE_DIR = ROOT / "assets" / "audio" / "minimax-cache"
OUT_DIR = ROOT / "assets" / "audio"
MANIFEST_PATH = OUT_DIR / "minimax-manifest.json"

ENV_FILE = Path.home() / ".claude" / "series-studio" / ".env"
LEXICON_FILE = (
    Path.home() / "Desktop" / "Projects" / "YouTube-Channel" / "colon-and-code" / "voiceover" / "tw_lexicon.json"
)

ENDPOINT = "https://api.minimax.io/v1/t2a_v2"
MODEL = "speech-2.8-hd"
CLONE_ID = "moss_audio_ae939d41-6788-11f1-a909-feb3e5c18eb0"
SPEED = 1.05
RATE_PER_UNIT = 100 / 1_000_000  # conservative US$100 / 1M billable chars

# Extra clinical / domain pronunciation overrides on top of tw_lexicon.json
EXTRA_LEX = {
    "更新": "(geng1)(xin1)",
    "給付": "(ji3)(fu4)",
    "條文": "(tiao2)(wen2)",
    "核准": "(he2)(zhun3)",
    "掃描": "(sao3)(miao2)",
    "匿名": "(ni4)(ming2)",
    "署名": "(shu3)(ming2)",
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


def prepare_speech_text(text: str) -> str:
    """Normalize punctuation and acronyms so speech-2.8-hd pronounces clinical terms clearly."""
    t = text.replace("「", "").replace("」", "")
    # Domain URL spoken naturally in Taiwan clinical context
    t = t.replace("guthub.tw", "GutHub 點 T W")
    # Spell out clinical acronyms that TTS models otherwise slur
    t = re.sub(
        r"\b(?:mCRC|TFDA|DOI|RAS|RSS)\b",
        lambda m: " ".join(m.group(0)),
        t,
    )
    return t


def matched_tones(text: str, lex: dict[str, str]) -> list[str]:
    return [f"{w}/{lex[w]}" for w in sorted(lex, key=len, reverse=True) if w in text]


def read_api_key() -> str:
    if not ENV_FILE.exists():
        raise RuntimeError(f"Missing MiniMax env file: {ENV_FILE}")
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            if k.strip() == "MINIMAX_API_KEY":
                val = v.strip().strip("\"'")
                if val:
                    return val
    raise RuntimeError("MINIMAX_API_KEY not found in ~/.claude/series-studio/.env")


def billable_units(text: str) -> int:
    return sum(2 if "\u4e00" <= c <= "\u9fff" else 1 for c in text)


def probe_duration(path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        text=True,
    )
    return float(out.strip())


def call_minimax(payload: dict, api_key: str) -> dict:
    req = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        return json.load(resp)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generate", action="store_true", help="Actually call MiniMax API")
    parser.add_argument("--dry", action="store_true", help="Dry run only (default)")
    parser.add_argument("--speed", type=float, default=SPEED, help=f"Speech speed (default {SPEED})")
    args = parser.parse_args()

    spec = json.loads(SCRIPT_PATH.read_text(encoding="utf-8"))
    lex = load_lexicon()
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    jobs = []
    for seg in spec["segments"]:
        spoken = prepare_speech_text(seg["text"])
        tones = matched_tones(spoken, lex)
        payload = {
            "model": MODEL,
            "text": spoken,
            "stream": False,
            "output_format": "hex",
            "language_boost": "auto",
            "subtitle_enable": True,
            "subtitle_type": "word",
            "voice_setting": {
                "voice_id": CLONE_ID,
                "speed": args.speed,
                "vol": 1.0,
                "pitch": 0,
            },
            "audio_setting": {
                "sample_rate": 44100,
                "format": "mp3",
                "channel": 1,
            },
        }
        if tones:
            payload["pronunciation_dict"] = {"tone": tones}

        sig = hashlib.sha1(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
        cache_mp3 = CACHE_DIR / f"{seg['id']}-{sig}.mp3"
        out_mp3 = OUT_DIR / f"{seg['id']}.mp3"
        jobs.append(
            {
                "seg": seg,
                "spoken": spoken,
                "tones": tones,
                "payload": payload,
                "sig": sig,
                "cache_mp3": cache_mp3,
                "out_mp3": out_mp3,
            }
        )

    todo = [j for j in jobs if not j["cache_mp3"].exists()]
    units = sum(billable_units(j["spoken"]) for j in todo)
    est_usd = units * RATE_PER_UNIT

    print(f"Model: {MODEL} | Clone: {CLONE_ID} | Speed: {args.speed}")
    print(f"Segments: {len(jobs)} total, {len(todo)} to synthesize, {len(jobs) - len(todo)} cached")
    print(f"Billable chars (est): {units} | Conservative cost: US${est_usd:.4f}")
    for j in jobs:
        tag = "CACHED" if j["cache_mp3"].exists() else "TODO"
        print(f"  [{tag}] {j['seg']['id']}: {j['spoken']}")
        if j["tones"]:
            print(f"         tones: {', '.join(j['tones'])}")

    if not args.generate:
        print("\nDry run only; no API request sent. Pass --generate to synthesize.")
        return

    socket.getaddrinfo("api.minimax.io", 443)
    api_key = read_api_key()
    manifest = []

    for j in jobs:
        cache_mp3: Path = j["cache_mp3"]
        sub_path = CACHE_DIR / f"{j['seg']['id']}-{j['sig']}.subtitles.json"
        if not cache_mp3.exists():
            for wait in (0, 5, 15, 30, 60):
                if wait:
                    time.sleep(wait)
                resp = call_minimax(j["payload"], api_key)
                br = resp.get("base_resp", {})
                code = br.get("status_code")
                if code == 1002:
                    continue
                if code not in (0, None):
                    raise RuntimeError(f"MiniMax error on {j['seg']['id']}: {br}")
                audio_hex = (resp.get("data") or {}).get("audio", "")
                audio_bytes = bytes.fromhex(audio_hex)
                tmp = cache_mp3.with_suffix(".part")
                tmp.write_bytes(audio_bytes)
                tmp.replace(cache_mp3)
                sub_url = (resp.get("data") or {}).get("subtitle_file")
                if sub_url and sub_url.startswith("https://"):
                    with urllib.request.urlopen(sub_url, timeout=60) as sr:
                        sub_path.write_text(
                            json.dumps(json.load(sr), ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
                print(
                    f"  ✓ {j['seg']['id']} saved ({len(audio_bytes)} bytes, usage={resp.get('extra_info', {}).get('usage_characters')})",
                    flush=True,
                )
                break
            else:
                raise SystemExit(f"Rate limit persisted on {j['seg']['id']}")

        # Copy cached mp3 to stable assets/audio/vo-0X.mp3
        j["out_mp3"].write_bytes(cache_mp3.read_bytes())
        dur = round(probe_duration(j["out_mp3"]), 3)
        manifest.append(
            {
                "id": j["seg"]["id"],
                "scene": j["seg"]["scene"],
                "file": f"assets/audio/{j['out_mp3'].name}",
                "cache": str(cache_mp3.relative_to(ROOT)),
                "durationSec": dur,
                "maxDurationSec": j["seg"]["maxDurationSec"],
                "startSec": j["seg"]["startSec"],
                "spoken": j["spoken"],
            }
        )

    MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {MANIFEST_PATH.relative_to(ROOT)}")
    for m in manifest:
        over = " [OVER SLOT!]" if m["durationSec"] > m["maxDurationSec"] else ""
        print(f"  {m['id']} ({m['scene']}): {m['durationSec']:.2f}s / slot {m['maxDurationSec']:.1f}s{over}")


if __name__ == "__main__":
    main()
