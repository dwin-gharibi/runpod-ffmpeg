# Runpod ffmpeg — Serverless Video/Audio Toolkit

A pure-CPU serverless worker that wraps `ffmpeg` and `ffprobe` for a long
list of common video/audio jobs. Send media as a URL, base64, or
locally-mounted path; receive a single JSON document with results for one
or many tasks across one or many inputs.

The worker has no GPU dependency, no model weights, and a small container
image. Heavy work is bounded by a per-call timeout and an output-size
budget — small outputs are returned inline as base64; oversize outputs
report `too_large: true` with the actual size so the caller can switch to
a signed-URL upload destination.

## Features

- Multi-tool, multi-task in a single request — request `["probe","thumbnail","extract_audio"]` and they all run on the same input.
- Multi-input batches with per-input error capture — one bad URL doesn't break the rest of the batch.
- 13 tasks out of the box:
  - `probe` — full `ffprobe -show_format -show_streams` JSON.
  - `metadata` — a flattened summary of `ffprobe` output (duration, codec, resolution, bitrate, tags).
  - `thumbnail` — single-frame extraction at a timestamp, PNG/JPG/WEBP.
  - `gif` — palette-optimized animated GIF from a window.
  - `transcode` — re-encode to mp4/webm/mkv/mov/avi/ts/flv with codec/CRF/preset/bitrate/scale/fps knobs.
  - `trim` — fast stream-copy cut by start/end timestamps.
  - `concat` — concatenate N inputs through the demuxer concat list file.
  - `extract_audio` — strip audio to wav/mp3/aac/flac/ogg/m4a/opus.
  - `frames` — N evenly-spaced frame grabs (or one every K seconds).
  - `scene_detect` — `select='gt(scene,X)'` filter, returns scene-change timestamps.
  - `waveform` — `showwavespic` PNG render.
  - `spectrogram` — `showspectrumpic` PNG render.
  - `subtitles_burn` — hard-burn an SRT (URL or base64) into video.
- Every `ffmpeg`/`ffprobe` invocation is wrapped with a timeout (default 180s, configurable per-call and via env) and stderr capture; failed invocations return truncated logs rather than crashing.
- Outputs over `max_output_bytes` (default 64 MiB) are flagged `too_large` instead of being silently dropped.
- Missing binaries are reported from the handler (no module-level crash).

## Input schema

### Inputs (provide at least one)

- `media_url` (string) — single source URL.
- `media_urls` (string[]) — list of source URLs.
- `media_b64` (string) — base64 or `data:...;base64,...` data URI.
- `medias` (Media[]) — list of typed inputs:
  - `{"type": "url",  "data": "https://..."}`
  - `{"type": "b64",  "data": "<base64-string>"}`
  - `{"type": "path", "data": "/mnt/network/clip.mp4"}` (only useful with a volume mount)

### Tasks

`tasks` (string[]) — defaults to `["probe"]`. Allowed values:

| Task | Description |
|------|-------------|
| `probe` | Full `ffprobe` JSON. |
| `metadata` | Flattened format + per-stream summary. |
| `thumbnail` | Frame grab at timestamp. |
| `gif` | Animated GIF over a window with palette generation. |
| `transcode` | Re-encode with full codec/CRF/scale/fps controls. |
| `trim` | Stream-copy cut. |
| `concat` | Concatenate all inputs. |
| `extract_audio` | Strip audio to a chosen container. |
| `frames` | N evenly-spaced frames, or one every K seconds. |
| `scene_detect` | Scene-change timestamps from `select='gt(scene,X)'`. |
| `waveform` | PNG rendered with `showwavespic`. |
| `spectrogram` | PNG rendered with `showspectrumpic`. |
| `subtitles_burn` | Hard-burn SRT subtitles. |

### Global knobs (top-level)

- `timeout` (int) — per-invocation timeout in seconds (env `FFMPEG_TIMEOUT`, default 180).
- `max_output_bytes` (int) — biggest single output to embed (env `MAX_OUTPUT_BYTES`, default 64 MiB).
- `return_b64` (bool) — default true. Set false to suppress base64 (use with `return_path`).
- `return_path` (bool) — default false; only useful with a mounted volume.

### Per-task parameters

Each task reads from `inp[<task_name>]` if present, otherwise from top-level
keys when only one task is requested.

#### `thumbnail`
- `at` — timestamp (number or `HH:MM:SS(.ms)` / `MM:SS`). Default `1.0`.
- `output_format` — `png` | `jpg` | `jpeg` | `webp`. Default `png`.
- `width` — optional integer; height is computed as `-2` (preserving aspect).

#### `gif`
- `start` — timestamp. Default `0.0`.
- `duration` — seconds. Default `3.0`.
- `fps` — frames per second. Default `10`.
- `width` — output width in pixels. Default `320`.

#### `transcode`
- `output_format` — `mp4` | `webm` | `mkv` | `mov` | `avi` | `ts` | `flv`. Default `mp4`.
- `vcodec`, `acodec` — passed through as `-c:v` / `-c:a` (e.g. `libx264`, `libvpx-vp9`, `aac`, `libopus`).
- `crf` — integer for CRF rate control.
- `preset` — codec preset, e.g. `medium`, `slow`, `veryfast`.
- `bitrate` — video bitrate, e.g. `"2M"`, `"800k"`.
- `scale` — `"W:H"` ffmpeg scale spec; expressions like `iw/2:ih/2`, `1280:-2` are allowed.
- `fps` — output frame rate.

#### `trim`
- `start`, `end` — timestamps (same parsing rules).
- `output_format` — default `mp4`.
- `copy_codecs` — bool, default `true` (faster but cuts on keyframes).

#### `concat`
- `output_format` — default `mp4`.
- `copy_codecs` — bool, default `true`. Inputs must share codecs/params for stream-copy concat.

#### `extract_audio`
- `output_format` — `wav` | `mp3` | `aac` | `flac` | `ogg` | `m4a` | `opus`. Default `mp3`.
- `acodec` — auto-mapped from `output_format` but overridable.
- `bitrate` — e.g. `"128k"`.

#### `frames`
- `n` — number of frames; default `8`. Used when `every` is not provided.
- `every` — seconds between frames. When set, overrides `n`.
- `duration` — explicit clip duration so we can pick timestamps without probing first.
- `output_format` — `png` | `jpg` | `jpeg` | `webp`. Default `png`.

#### `scene_detect`
- `threshold` — float in `(0, 1)`. Default `0.4`.

#### `waveform`
- `width` (default `1200`), `height` (default `240`), `colors` (default `"blue"`).

#### `spectrogram`
- `width` (default `1200`), `height` (default `480`), `mode` (default `"combined"`).

#### `subtitles_burn`
- `srt_url` OR `srt_b64` — required.
- `output_format` — default `mp4`.
- `vcodec` — default `libx264`.
- `crf` — default `23`.

## Example payloads

### 1) Probe a public MP4

```json
{
  "input": {
    "media_url": "https://download.blender.org/peach/bigbuckbunny_movies/BigBuckBunny_320x180.mp4",
    "tasks": ["probe"]
  }
}
```

### 2) Thumbnail at 5s

```json
{
  "input": {
    "media_url": "https://example.com/clip.mp4",
    "tasks": ["thumbnail"],
    "thumbnail": {"at": 5.0, "output_format": "png", "width": 640}
  }
}
```

### 3) 3-second GIF at 10 fps, width 240

```json
{
  "input": {
    "media_url": "https://example.com/clip.mp4",
    "tasks": ["gif"],
    "gif": {"start": "00:01:00", "duration": 3, "fps": 10, "width": 240}
  }
}
```

### 4) Transcode to WebM (VP9 + Opus)

```json
{
  "input": {
    "media_url": "https://example.com/clip.mp4",
    "tasks": ["transcode"],
    "transcode": {
      "output_format": "webm",
      "vcodec": "libvpx-vp9",
      "acodec": "libopus",
      "crf": 32,
      "scale": "1280:-2",
      "fps": 30
    }
  }
}
```

### 5) Extract audio to MP3

```json
{
  "input": {
    "media_url": "https://example.com/clip.mp4",
    "tasks": ["extract_audio"],
    "extract_audio": {"output_format": "mp3", "bitrate": "192k"}
  }
}
```

### 6) Trim 00:00:05 to 00:00:10

```json
{
  "input": {
    "media_url": "https://example.com/clip.mp4",
    "tasks": ["trim"],
    "trim": {"start": "00:00:05", "end": "00:00:10"}
  }
}
```

### 7) 8 evenly-spaced frames

```json
{
  "input": {
    "media_url": "https://example.com/clip.mp4",
    "tasks": ["frames"],
    "frames": {"n": 8, "output_format": "jpg"}
  }
}
```

### 8) Scene detection at 0.4

```json
{
  "input": {
    "media_url": "https://example.com/clip.mp4",
    "tasks": ["scene_detect"],
    "scene_detect": {"threshold": 0.4}
  }
}
```

### 9) Concatenate two clips

```json
{
  "input": {
    "media_urls": [
      "https://example.com/intro.mp4",
      "https://example.com/main.mp4"
    ],
    "tasks": ["concat"],
    "concat": {"output_format": "mp4", "copy_codecs": true}
  }
}
```

### 10) Burn-in SRT subtitles from a URL

```json
{
  "input": {
    "media_url": "https://example.com/clip.mp4",
    "tasks": ["subtitles_burn"],
    "subtitles_burn": {"srt_url": "https://example.com/captions.srt", "crf": 22}
  }
}
```

### 11) Multi-task on one input (probe + thumbnail + waveform + metadata)

```json
{
  "input": {
    "media_url": "https://example.com/clip.mp4",
    "tasks": ["probe", "thumbnail", "waveform", "metadata"],
    "thumbnail": {"at": 1.5},
    "waveform": {"width": 800, "height": 200}
  }
}
```

## Output shape

```json
{
  "results": [
    {
      "input": {"kind": "url", "url": "https://..."},
      "probe": {"format": {...}, "streams": [...]},
      "metadata": {"format_name": "...", "duration": 12.3, "streams": [...]},
      "thumbnail": {"size_bytes": 12345, "b64": "iVBORw0...", "at": 1.0, "format": "png"},
      "gif": {"size_bytes": 234567, "b64": "R0lGOD..."},
      "transcode": {"size_bytes": 1234567, "b64": "AAAAGGZ0eXBp..."},
      "trim": {"size_bytes": 5678, "b64": "..."},
      "extract_audio": {"size_bytes": 56789, "b64": "...", "format": "mp3"},
      "frames": {"count": 8, "format": "png", "frames": [{"at": 0.5, "size_bytes": 1234, "b64": "..."}, ...]},
      "scene_detect": {"threshold": 0.4, "scenes": [0.0, 2.4, 5.2], "count": 3},
      "waveform": {"size_bytes": 9876, "b64": "...", "width": 1200, "height": 240},
      "spectrogram": {"size_bytes": 9876, "b64": "..."},
      "concat": {"size_bytes": 12345678, "b64": "...", "inputs": 2},
      "subtitles_burn": {"size_bytes": 12345678, "b64": "..."},
      "warnings": ["task scene_detect timed out after 120s"]
    }
  ],
  "tasks": ["probe", "thumbnail"],
  "ffmpeg": "/usr/bin/ffmpeg",
  "ffprobe": "/usr/bin/ffprobe",
  "max_output_bytes": 67108864,
  "timeout": 180
}
```

Notes:

- Per-input errors set `result.error` and skip remaining tasks for that
  input. Per-task failures inside an input are captured as either a
  task-specific `error` field or a `warnings` entry on the result; other
  tasks on the same input still run.
- For `concat`, the operation is only executed once over all non-error
  inputs and the result is attached to the first input's result object.

## Size limits and signed-URL uploads

When a produced file exceeds `max_output_bytes` you get back

```json
{ "size_bytes": 100000000, "too_large": true, "error": "output size 100000000 exceeds max_output_bytes 67108864; use a signed-URL upload destination instead" }
```

instead of the base64 payload. RunPod requests have body-size limits, so
returning a 200 MB transcode inline isn't an option even if you bump the
local limit. Typical patterns:

1. Pre-sign a PUT URL on the caller side (S3, GCS, R2, etc.) and post-process by uploading from the worker.
2. Mount a network volume in the RunPod template and request `return_path: true`.

This worker keeps the upload step deliberately out of scope so it stays
storage-agnostic; the size flag is the integration hook.

## Local testing

```
pip install -r requirements.txt
python3 test_handler.py
```

The suite runs in two layers:

1. **Always-on tests** that don't need ffmpeg — parameter parsers, argv
   builders for every task, probe-JSON parsing, scene-timestamp parsing,
   output size enforcement, and input collection.
2. **Mocked end-to-end tests** that drive the full handler with a fake
   `subprocess.run` and assert the constructed argv carries the expected
   flags (`-ss`, `-t`, `-vf scale=...`, `-c:v libx264`, etc.).
3. **Live tests** that only run if `ffmpeg`/`ffprobe` are on PATH; they
   synthesize a tiny `testsrc`+`sine` mp4 and exercise `probe`,
   `thumbnail`, and `extract_audio` against it.

## Deployment

1. Build: `docker build -t runpod-ffmpeg .`
2. Push to your registry or connect the repo to RunPod Hub.
3. Create a release on GitHub to trigger Hub ingestion.

The container is pure CPU (`python:3.11-slim-bookworm` + `apt install
ffmpeg`) and is small enough to stay on the 10 GB container disk preset.

## Common recipes

| Goal | Tasks | Notes |
|------|-------|-------|
| Quick poster image for a video | `["thumbnail"]` | `thumbnail.at` at 1–5s; pick `output_format: "jpg"` for tiny payloads. |
| Build a video preview card | `["thumbnail","metadata","scene_detect"]` | Use a scene timestamp for the thumbnail `at` value. |
| Loopable share GIF | `["gif"]` | Keep `duration<=4`, `width<=480` to stay under size limit. |
| Audio podcast strip | `["extract_audio"]` | `mp3` 128k for sharing, `wav` for further processing. |
| Clip a highlight | `["trim"]` | `copy_codecs:true` is fastest but snaps to keyframes; set false for frame-accurate. |
| Burn-in captions | `["subtitles_burn"]` | Provide SRT inline as `srt_b64` for hermetic runs. |
| Storyboard / film strip | `["frames"]` | `n=12` is a good thumbnail strip. |
| Audio visualization | `["waveform","spectrogram"]` | Both produce a single PNG. |

## Notes

- `subprocess.run` is invoked with explicit `timeout` and `capture_output=True`. On `TimeoutExpired` the task adds a warning and the orchestrator continues with the remaining tasks.
- Probe parsing tolerates malformed JSON (returns `{}`) and clamps invalid scene-detect output to an empty list.
- The Docker image ships with vanilla `ffmpeg` from Debian (no NVENC/CUDA), which is fine for CPU workers; if you need hardware encoders, swap the base image and rebuild.
