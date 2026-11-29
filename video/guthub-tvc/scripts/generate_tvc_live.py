#!/usr/bin/env python3
"""Generate the 5 live-action 1080p TVC shots via Gemini Omni 1.2 Flash (v1beta) with shared studio identity refs."""

import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from google import genai
from google.genai import types

ROOT = Path(__file__).resolve().parent.parent
JOBS_PATH = ROOT / "scripts" / "tvc-live-jobs.json"
MODEL = "gemini-omni-1.2-flash"


def upload_once(client: genai.Client, path_str: str) -> tuple[str, str]:
    p = Path(path_str)
    print(f"Uploading ref image: {p.name}...", flush=True)
    f = client.files.upload(file=str(p), config={"mime_type": "image/png"})
    while f.state and f.state.name == "PROCESSING":
        time.sleep(1.5)
        f = client.files.get(name=f.name)
    if f.state and f.state.name != "ACTIVE":
        raise RuntimeError(f"Upload failed for {p.name}: {f.state}")
    print(f"  ✓ {p.name} -> {f.uri}", flush=True)
    return f.uri, "image/png"


def generate_one(job: dict, uploaded_refs: dict[str, tuple[str, str]]) -> dict:
    out_path = Path(job["output"])
    if out_path.exists() and out_path.stat().st_size > 100_000:
        print(f"[SKIP] Already exists: {out_path.name}", flush=True)
        return {"output": str(out_path), "status": "CACHED"}

    client = genai.Client(http_options=types.HttpOptions(api_version="v1beta", timeout=600_000))
    input_parts = []
    for img_path in job.get("image", []):
        uri, mime = uploaded_refs[img_path]
        input_parts.append({"type": "image", "uri": uri, "mime_type": mime})
    input_parts.append({"type": "text", "text": job["prompt"]})

    dur_raw = job.get("duration", 8)
    dur_str = dur_raw if isinstance(dur_raw, str) and dur_raw.endswith("s") else f"{int(dur_raw)}s"
    video_config = {
        "type": "video",
        "delivery": "uri",
        "aspect_ratio": job.get("aspect_ratio", "16:9"),
        "duration": dur_str,
        "resolution": job.get("resolution", "1080p"),
    }

    print(f"[GEN] {out_path.name} ({video_config['duration']}s {video_config['resolution']})...", flush=True)
    interaction = client.interactions.create(
        model=MODEL,
        input=input_parts,
        response_format=video_config,
        api_version="v1beta",
    )

    output_video = interaction.output_video
    if not output_video or not output_video.uri:
        raise RuntimeError(f"No video returned for {out_path.name}: id={interaction.id}")

    print(f"[DL] {out_path.name} (interaction={interaction.id})...", flush=True)
    data = client.files.download(file=output_video.uri)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".part.mp4")
    tmp.write_bytes(data)
    tmp.replace(out_path)

    info = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,width,height,r_frame_rate:format=duration",
            "-of",
            "json",
            str(out_path),
        ],
        text=True,
    )
    meta = json.loads(info)
    dur = float(meta["format"]["duration"])
    print(f"[OK] {out_path.name} saved ({out_path.stat().st_size // 1024} KB, {dur:.2f}s)", flush=True)
    return {"output": str(out_path), "status": "OK", "duration": dur, "interaction_id": interaction.id}


def main() -> None:
    jobs = json.loads(JOBS_PATH.read_text(encoding="utf-8"))
    todo = [j for j in jobs if not (Path(j["output"]).exists() and Path(j["output"]).stat().st_size > 100_000)]
    if not todo:
        print("All 5 live-action TVC shots already exist.")
        return

    client = genai.Client(http_options=types.HttpOptions(api_version="v1beta", timeout=120_000))
    unique_imgs = sorted({img for j in todo for img in j.get("image", [])})
    uploaded_refs = {img: upload_once(client, img) for img in unique_imgs}

    results = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = {pool.submit(generate_one, j, uploaded_refs): j for j in jobs}
        for fut in as_completed(futs):
            j = futs[fut]
            try:
                results.append(fut.result())
            except Exception as e:
                print(f"[FAILED] {Path(j['output']).name}: {e}", file=sys.stderr, flush=True)
                results.append({"output": j["output"], "status": "FAILED", "error": str(e)})

    ok_count = sum(1 for r in results if r["status"] in ("OK", "CACHED"))
    print(f"\nSummary: {ok_count}/{len(jobs)} live-action shots ready.", flush=True)
    if ok_count < len(jobs):
        sys.exit(1)


if __name__ == "__main__":
    main()
