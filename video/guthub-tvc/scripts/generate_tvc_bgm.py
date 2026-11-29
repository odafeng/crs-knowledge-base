#!/usr/bin/env python3
"""Generate an original instrumental TV commercial score using Google Lyria 3.5 (lyria-3.5)."""

import base64
import subprocess
from pathlib import Path

from google import genai

ROOT = Path(__file__).resolve().parent.parent
OUT_MP3 = ROOT / "assets" / "audio" / "tvc-bgm-raw.mp3"
OUT_WAV = ROOT / "assets" / "audio" / "tvc-bgm.wav"

PROMPT = (
    "Modern prestige medical technology television commercial instrumental score, purely instrumental, "
    "zero vocals, zero singing, 96 BPM in D major. Opens for the first 8 seconds with a restrained, "
    "focused minimal felt piano pulse and subtle low cello sustain evoking quiet early-morning concentration; "
    "then opens smoothly into warm, uplifting acoustic piano arpeggios, crisp light chamber strings, "
    "and a clean modern rhythmic pulse conveying clinical clarity, precision, and quiet human confidence; "
    "builds gently to a warm reassuring emotional swell around 40 seconds and resolves cleanly on a "
    "rich, calm major piano and strings chord. Polished broadcast television mix, spacious midrange "
    "leaving clear room for a male narrator voiceover."
)


def main() -> None:
    if not OUT_MP3.exists():
        client = genai.Client(http_options={"api_version": "v1beta"})
        print("Requesting instrumental score from lyria-3.5 (v1beta)...", flush=True)
        interaction = client.interactions.create(
            model="lyria-3.5",
            input=PROMPT,
            api_version="v1beta",
        )
        audio = getattr(interaction, "output_audio", None)
        if not audio or not getattr(audio, "data", None):
            raise RuntimeError(f"No output_audio returned from lyria-3.5: {interaction}")
        OUT_MP3.write_bytes(base64.b64decode(audio.data))
        print(f"Saved raw BGM: {OUT_MP3} ({OUT_MP3.stat().st_size} bytes)", flush=True)

    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(OUT_MP3),
            "-af",
            "loudnorm=I=-16:TP=-1.5:LRA=11",
            "-ar",
            "48000",
            "-ac",
            "2",
            str(OUT_WAV),
        ],
        check=True,
    )
    dur = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(OUT_WAV),
        ],
        text=True,
    ).strip()
    print(f"Normalized BGM ready: {OUT_WAV} ({dur}s)", flush=True)


if __name__ == "__main__":
    main()
