#!/usr/bin/env python3
"""PodGraph: Extract podcast transcript context from YouTube video screenshots."""

import argparse
import json
import re
import sys

import easyocr
import numpy as np
from PIL import Image, ImageEnhance
from youtube_transcript_api import YouTubeTranscriptApi


def extract_video_id(url: str) -> str:
    """Extract the 11-char video ID from various YouTube URL formats."""
    patterns = [
        r'(?:youtube\.com/watch\?.*v=|youtu\.be/|youtube\.com/embed/)([A-Za-z0-9_-]{11})',
    ]
    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    raise ValueError(f"Could not extract video ID from URL: {url}")



# Crop regions to try, ordered from most specific to broadest.
# Each is (top_frac, bottom_frac, left_frac, right_frac) as fractions of image size.
CROP_REGIONS = [
    # YouTube web/app player: timestamp in bottom-left overlay
    (0.85, 1.0, 0.0, 0.40),
    # iOS lock screen media widget: progress bar area (roughly 68-82% height, left third)
    (0.65, 0.85, 0.0, 0.35),
    # Broader bottom half, left half (catches most player UIs)
    (0.50, 1.0, 0.0, 0.50),
]


def _ocr_region(image: Image.Image, region: tuple, reader: easyocr.Reader) -> str | None:
    """OCR a specific region of an image for a timestamp.

    region is (top_frac, bottom_frac, left_frac, right_frac).
    Returns the timestamp string or None.
    """
    w, h = image.size
    top_frac, bottom_frac, left_frac, right_frac = region
    cropped = image.crop((
        int(w * left_frac),
        int(h * top_frac),
        int(w * right_frac),
        int(h * bottom_frac),
    ))

    gray = cropped.convert("L")
    enhanced = ImageEnhance.Contrast(gray).enhance(2.0)
    img_array = np.array(enhanced)

    results = reader.readtext(
        img_array,
        allowlist="0123456789:/",
        paragraph=False,
    )

    raw_text = " ".join(r[1] for r in results)
    raw_text = raw_text.replace(";", ":")
    raw_text = re.sub(r"[^0-9: /]", "", raw_text)

    match = re.search(r"(\d{1,2}:\d{2}(?::\d{2})?)", raw_text)
    if match:
        return match.group(1)
    return None


def extract_timestamp_from_screenshot(image_path: str, reader: easyocr.Reader) -> str | None:
    """OCR a screenshot to extract the current playback timestamp.

    Tries multiple crop regions to handle different player layouts (YouTube web,
    iOS lock screen, etc.). Returns the timestamp string or None if not found.
    """
    try:
        image = Image.open(image_path)
    except Exception as e:
        print(f"Warning: could not open {image_path}: {e}", file=sys.stderr)
        return None

    for region in CROP_REGIONS:
        ts = _ocr_region(image, region, reader)
        if ts is not None:
            return ts

    print(f"Warning: no timestamp found in {image_path}", file=sys.stderr)
    return None


def timestamp_to_seconds(timestamp: str) -> float:
    """Convert a timestamp like '1:23:45' or '12:34' to seconds."""
    parts = timestamp.split(":")
    parts = [int(p) for p in parts]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    raise ValueError(f"Invalid timestamp format: {timestamp}")


def fetch_transcript(video_id: str) -> list[dict]:
    """Fetch the transcript for a YouTube video.

    Returns a list of dicts with keys: text, start, duration.
    """
    api = YouTubeTranscriptApi()
    try:
        transcript = api.fetch(video_id, languages=["en"])
    except Exception:
        # Fall back to any available language
        transcript = api.fetch(video_id)

    return [
        {"text": snippet.text, "start": snippet.start, "duration": snippet.duration}
        for snippet in transcript
    ]


def extract_context(
    transcript: list[dict], target_seconds: float, context_window: float = 30.0
) -> dict:
    """Find the segment closest to target_seconds and collect segments within ±context_window."""
    if not transcript:
        return {"before": [], "matched": None, "after": []}

    # Find closest segment
    closest = min(transcript, key=lambda s: abs(s["start"] - target_seconds))

    before = []
    after = []
    for seg in transcript:
        seg_mid = seg["start"] + seg["duration"] / 2
        if seg_mid < target_seconds - context_window:
            continue
        if seg_mid > target_seconds + context_window:
            continue
        if seg["start"] < closest["start"]:
            before.append(seg)
        elif seg["start"] > closest["start"]:
            after.append(seg)

    return {"before": before, "matched": closest, "after": after}


def format_output(video_id: str, url: str, results: list[dict]) -> dict:
    """Structure the final JSON output."""
    return {
        "video_id": video_id,
        "url": url,
        "results": results,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Extract podcast transcript context from YouTube video screenshots."
    )
    parser.add_argument("--url", required=True, help="YouTube video URL")
    parser.add_argument(
        "--screenshots", required=True, nargs="+", help="Screenshot image file(s)"
    )
    parser.add_argument(
        "--context",
        type=float,
        default=30.0,
        help="Context window in seconds (default: 30)",
    )
    parser.add_argument("--output", help="Output file path (default: stdout)")
    args = parser.parse_args()

    # Validate URL and extract video ID
    try:
        video_id = extract_video_id(args.url)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    # Init OCR reader once (expensive — loads model)
    print("Initializing OCR engine...", file=sys.stderr)
    reader = easyocr.Reader(["en"], gpu=False, verbose=False)

    # Process each screenshot
    extracted = []
    for screenshot in args.screenshots:
        ts = extract_timestamp_from_screenshot(screenshot, reader)
        if ts is None:
            continue
        seconds = timestamp_to_seconds(ts)
        extracted.append({"screenshot": screenshot, "timestamp": ts, "seconds": seconds})

    if not extracted:
        print("Error: could not extract a timestamp from any screenshot.", file=sys.stderr)
        sys.exit(1)

    # Fetch transcript once
    print("Fetching transcript...", file=sys.stderr)
    try:
        transcript = fetch_transcript(video_id)
    except Exception as e:
        print(f"Error fetching transcript: {e}", file=sys.stderr)
        sys.exit(1)

    # Check max duration for warnings
    max_time = max(s["start"] + s["duration"] for s in transcript) if transcript else 0

    # Build results
    results = []
    for item in extracted:
        ctx = extract_context(transcript, item["seconds"], args.context)
        all_segments = ctx["before"] + ([ctx["matched"]] if ctx["matched"] else []) + ctx["after"]
        full_text = " ".join(seg["text"] for seg in all_segments)

        result = {
            "screenshot": item["screenshot"],
            "timestamp": item["timestamp"],
            "timestamp_seconds": item["seconds"],
            "matched_segment": ctx["matched"],
            "context": {"before": ctx["before"], "after": ctx["after"]},
            "full_text": full_text,
        }

        if item["seconds"] > max_time:
            result["warning"] = "Timestamp exceeds video duration"

        results.append(result)

    output = format_output(video_id, args.url, results)
    json_str = json.dumps(output, indent=2, ensure_ascii=False)

    if args.output:
        with open(args.output, "w") as f:
            f.write(json_str + "\n")
        print(f"Results written to {args.output}", file=sys.stderr)
    else:
        print(json_str)


if __name__ == "__main__":
    main()
