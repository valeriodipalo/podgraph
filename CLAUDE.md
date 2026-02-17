# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Is

PodGraph is a Python CLI tool that extracts podcast transcript context from YouTube videos using screenshots. Given a YouTube URL and screenshot(s) of the player, it OCRs the timestamp, fetches the transcript via the YouTube API, and returns ~30s of surrounding transcript text as JSON.

## Running

```bash
pip install -r requirements.txt
python podgraph.py --url <youtube_url> --screenshots img1.png img2.png [--context 30] [--output results.json]
```

JSON output goes to stdout; status/warnings go to stderr.

## Architecture

Single-file CLI (`podgraph.py`) with this pipeline:

1. **URL parsing** → extract 11-char video ID via regex
2. **OCR** → crop bottom-left of screenshot (YouTube timestamp region: bottom 15%, left 40%), grayscale + contrast boost, EasyOCR with digit/colon allowlist, regex to extract `M:SS` or `H:MM:SS`
3. **Transcript fetch** → `youtube-transcript-api`, tries English first then falls back to any language
4. **Context extraction** → find nearest transcript segment to OCR'd timestamp, collect all segments within ±context window
5. **Output** → structured JSON with matched segment, before/after context, and concatenated full text

Key design choices:
- EasyOCR reader is initialized once and reused across all screenshots (model load is expensive)
- OCR post-processing normalizes `;` → `:` and strips non-digit/colon characters before regex matching
- The first timestamp match is used (current playback time, not total duration)
- Transcript segments are filtered by midpoint (`start + duration/2`) against the context window
