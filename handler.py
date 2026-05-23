import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

try:
    import runpod
except Exception:
    runpod = None




FFMPEG_BIN = shutil.which("ffmpeg")
FFPROBE_BIN = shutil.which("ffprobe")


def _default_timeout() -> int:
    try:
        return int(os.getenv("FFMPEG_TIMEOUT", "180"))
    except Exception:
        return 180


def _default_max_output_bytes() -> int:
    try:
        return int(os.getenv("MAX_OUTPUT_BYTES", str(64 * 1024 * 1024)))
    except Exception:
        return 64 * 1024 * 1024




_DATA_URI_RE = re.compile(r"^data:([^;,]+);base64,(.+)$", re.IGNORECASE | re.DOTALL)


def download_bytes(url: str, timeout: int = 120) -> bytes:
    resp = requests.get(url, timeout=timeout)
    resp.raise_for_status()
    return resp.content


def decode_b64(s: str) -> bytes:
    if not isinstance(s, str) or not s:
        raise ValueError("base64 data must be a non-empty string")
    m = _DATA_URI_RE.match(s.strip())
    payload = m.group(2) if m else s
    payload = "".join(payload.split())
    try:
        return base64.b64decode(payload, validate=False)
    except Exception as e:
        raise ValueError(f"invalid base64 data: {e}") from e


def collect_inputs(inp: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Normalize media_url/media_urls/media_b64/medias into typed items.

    Returned items: {"kind": "url"|"b64"|"path", ...} or with "error".
    """
    items: List[Dict[str, Any]] = []

    media_urls = inp.get("media_urls")
    if isinstance(media_urls, str):
        media_urls = [media_urls]
    if not media_urls:
        single = inp.get("media_url")
        media_urls = [single] if single else []
    for u in media_urls or []:
        if isinstance(u, str) and u:
            items.append({"kind": "url", "url": u})

    if inp.get("media_b64"):
        try:
            b = decode_b64(inp["media_b64"])
            items.append({"kind": "b64", "bytes": b})
        except Exception as e:
            items.append({"kind": "b64", "error": str(e)})

    medias = inp.get("medias") or []
    if isinstance(medias, dict):
        medias = [medias]
    for i, m in enumerate(medias):
        if not isinstance(m, dict):
            items.append({"kind": "b64", "error": f"medias[{i}] is not an object"})
            continue
        t = m.get("type")
        data = m.get("data")
        if t == "url":
            if not isinstance(data, str) or not data:
                items.append({"kind": "url", "error": f"medias[{i}].data missing"})
            else:
                items.append({"kind": "url", "url": data})
        elif t == "b64":
            try:
                b = decode_b64(data)
                items.append({"kind": "b64", "bytes": b})
            except Exception as e:
                items.append({"kind": "b64", "error": str(e)})
        elif t == "path":
            if not isinstance(data, str) or not data:
                items.append({"kind": "path", "error": f"medias[{i}].data missing"})
            else:
                items.append({"kind": "path", "path": data})
        else:
            items.append(
                {"kind": "b64", "error": f"medias[{i}].type must be 'url', 'b64', or 'path'"}
            )
    return items




def parse_timestamp(t: Any, default: float = 0.0) -> float:
    """Parse a timestamp value. Accepts numbers, 'HH:MM:SS(.ms)', 'MM:SS', or seconds string."""
    if t is None:
        return float(default)
    if isinstance(t, (int, float)):
        return float(t)
    if not isinstance(t, str):
        raise ValueError(f"timestamp must be a number or string, got {type(t).__name__}")
    s = t.strip()
    if not s:
        return float(default)
    if ":" in s:
        parts = s.split(":")
        if len(parts) == 2:
            mm, ss = parts
            return float(mm) * 60 + float(ss)
        if len(parts) == 3:
            hh, mm, ss = parts
            return float(hh) * 3600 + float(mm) * 60 + float(ss)
        raise ValueError(f"invalid timestamp '{t}'")
    try:
        return float(s)
    except Exception as e:
        raise ValueError(f"invalid timestamp '{t}'") from e


_SCALE_RE = re.compile(r"^[\w/().*+\-:]+:[\w/().*+\-:]+$")


def parse_scale(scale: Any) -> Optional[str]:
    """Validate a scale spec like '1280:720' or 'iw/2:ih/2'. Returns it as-is or None."""
    if scale is None:
        return None
    if not isinstance(scale, str):
        raise ValueError("scale must be a string like '1280:720' or 'iw/2:ih/2'")
    s = scale.strip()
    if not s:
        return None
    if not _SCALE_RE.match(s):
        raise ValueError(f"invalid scale spec '{scale}' (expected 'W:H')")
    return s


def parse_fps(fps: Any) -> Optional[float]:
    if fps is None:
        return None
    try:
        v = float(fps)
    except Exception as e:
        raise ValueError(f"invalid fps '{fps}'") from e
    if v <= 0:
        raise ValueError("fps must be > 0")
    return v




def _truncate_log(s: str, limit: int = 4000) -> str:
    if not s:
        return ""
    if len(s) <= limit:
        return s
    return s[: limit // 2] + "\n...[truncated]...\n" + s[-limit // 2 :]


def run_ffmpeg(argv: List[str], timeout: Optional[int] = None) -> Tuple[int, str, str]:
    """Run ffmpeg/ffprobe; return (returncode, stdout, stderr)."""
    if timeout is None:
        timeout = _default_timeout()
    proc = subprocess.run(
        argv,
        check=False,
        capture_output=True,
        timeout=timeout,
    )
    out = proc.stdout.decode("utf-8", errors="replace") if proc.stdout else ""
    err = proc.stderr.decode("utf-8", errors="replace") if proc.stderr else ""
    return proc.returncode, out, err


def _check_binaries() -> Optional[str]:
    missing = []
    if not FFMPEG_BIN:
        missing.append("ffmpeg")
    if not FFPROBE_BIN:
        missing.append("ffprobe")
    if missing:
        return f"required binary not found on PATH: {', '.join(missing)}"
    return None




def build_probe_argv(input_path: str) -> List[str]:
    return [
        FFPROBE_BIN or "ffprobe",
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        input_path,
    ]


def build_thumbnail_argv(
    input_path: str, output_path: str, at: float, width: Optional[int] = None
) -> List[str]:
    argv = [
        FFMPEG_BIN or "ffmpeg",
        "-y",
        "-ss",
        f"{at}",
        "-i",
        input_path,
        "-frames:v",
        "1",
    ]
    if width:
        argv += ["-vf", f"scale={int(width)}:-2"]
    argv += [output_path]
    return argv


def build_gif_argv(
    input_path: str,
    output_path: str,
    start: float,
    duration: float,
    fps: float,
    width: int,
) -> List[str]:
    vf = (
        f"fps={fps},scale={int(width)}:-2:flags=lanczos,"
        f"split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"
    )
    return [
        FFMPEG_BIN or "ffmpeg",
        "-y",
        "-ss",
        f"{start}",
        "-t",
        f"{duration}",
        "-i",
        input_path,
        "-filter_complex",
        vf,
        "-loop",
        "0",
        output_path,
    ]


def build_transcode_argv(
    input_path: str,
    output_path: str,
    vcodec: Optional[str] = None,
    acodec: Optional[str] = None,
    crf: Optional[int] = None,
    preset: Optional[str] = None,
    bitrate: Optional[str] = None,
    scale: Optional[str] = None,
    fps: Optional[float] = None,
) -> List[str]:
    argv = [FFMPEG_BIN or "ffmpeg", "-y", "-i", input_path]
    if vcodec:
        argv += ["-c:v", vcodec]
    if acodec:
        argv += ["-c:a", acodec]
    if crf is not None:
        argv += ["-crf", str(int(crf))]
    if preset:
        argv += ["-preset", preset]
    if bitrate:
        argv += ["-b:v", bitrate]
    filters: List[str] = []
    if scale:
        filters.append(f"scale={scale}")
    if fps is not None:
        filters.append(f"fps={fps}")
    if filters:
        argv += ["-vf", ",".join(filters)]
    argv += [output_path]
    return argv


def build_trim_argv(
    input_path: str,
    output_path: str,
    start: float,
    end: float,
    copy_codecs: bool = True,
) -> List[str]:
    duration = max(0.0, float(end) - float(start))
    argv = [
        FFMPEG_BIN or "ffmpeg",
        "-y",
        "-ss",
        f"{float(start)}",
        "-i",
        input_path,
        "-t",
        f"{duration}",
    ]
    if copy_codecs:
        argv += ["-c", "copy"]
    argv += [output_path]
    return argv


def build_concat_argv(concat_list_path: str, output_path: str, copy_codecs: bool = True) -> List[str]:
    argv = [
        FFMPEG_BIN or "ffmpeg",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        concat_list_path,
    ]
    if copy_codecs:
        argv += ["-c", "copy"]
    argv += [output_path]
    return argv


def build_extract_audio_argv(
    input_path: str,
    output_path: str,
    acodec: Optional[str] = None,
    bitrate: Optional[str] = None,
) -> List[str]:
    argv = [FFMPEG_BIN or "ffmpeg", "-y", "-i", input_path, "-vn"]
    if acodec:
        argv += ["-c:a", acodec]
    if bitrate:
        argv += ["-b:a", bitrate]
    argv += [output_path]
    return argv


def build_frames_argv(
    input_path: str, output_pattern: str, timestamps: List[float]
) -> List[List[str]]:
    """Returns one argv per frame extraction (one ffmpeg call per timestamp).

    Using one call per frame keeps things robust across formats.
    """
    out: List[List[str]] = []
    for i, ts in enumerate(timestamps):
        out.append(
            [
                FFMPEG_BIN or "ffmpeg",
                "-y",
                "-ss",
                f"{ts}",
                "-i",
                input_path,
                "-frames:v",
                "1",
                output_pattern.format(i=i, ts=ts),
            ]
        )
    return out


def build_scene_detect_argv(input_path: str, threshold: float) -> List[str]:
    return [
        FFMPEG_BIN or "ffmpeg",
        "-i",
        input_path,
        "-filter:v",
        f"select='gt(scene,{threshold})',showinfo",
        "-f",
        "null",
        "-",
    ]


def build_waveform_argv(
    input_path: str, output_path: str, width: int = 1200, height: int = 240, colors: str = "blue"
) -> List[str]:
    vf = f"showwavespic=s={int(width)}x{int(height)}:colors={colors}"
    return [
        FFMPEG_BIN or "ffmpeg",
        "-y",
        "-i",
        input_path,
        "-filter_complex",
        vf,
        "-frames:v",
        "1",
        output_path,
    ]


def build_spectrogram_argv(
    input_path: str, output_path: str, width: int = 1200, height: int = 480, mode: str = "combined"
) -> List[str]:
    vf = f"showspectrumpic=s={int(width)}x{int(height)}:mode={mode}"
    return [
        FFMPEG_BIN or "ffmpeg",
        "-y",
        "-i",
        input_path,
        "-filter_complex",
        vf,
        "-frames:v",
        "1",
        output_path,
    ]


def build_subtitles_burn_argv(
    input_path: str, srt_path: str, output_path: str, vcodec: str = "libx264", crf: int = 23
) -> List[str]:
    safe = srt_path.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
    return [
        FFMPEG_BIN or "ffmpeg",
        "-y",
        "-i",
        input_path,
        "-vf",
        f"subtitles='{safe}'",
        "-c:v",
        vcodec,
        "-crf",
        str(int(crf)),
        "-c:a",
        "copy",
        output_path,
    ]




def parse_probe_json(s: str) -> Dict[str, Any]:
    try:
        data = json.loads(s) if s else {}
    except Exception:
        data = {}
    return data


_PTS_TIME_RE = re.compile(r"pts_time:([0-9.eE+-]+)")


def parse_scene_timestamps(stderr_text: str) -> List[float]:
    """Extract pts_time values from `select=gt(scene,...),showinfo` stderr."""
    out: List[float] = []
    for m in _PTS_TIME_RE.finditer(stderr_text or ""):
        try:
            out.append(float(m.group(1)))
        except Exception:
            continue
    return out




def read_output(
    path: str, max_output_bytes: int, return_b64: bool = True, return_path: bool = False
) -> Dict[str, Any]:
    """Read a produced file and return either b64 bytes or path, enforcing size."""
    if not os.path.exists(path):
        return {"error": "output not produced"}
    size = os.path.getsize(path)
    out: Dict[str, Any] = {"size_bytes": size}
    if size > max_output_bytes:
        out["error"] = (
            f"output size {size} exceeds max_output_bytes {max_output_bytes}; "
            "use a signed-URL upload destination instead"
        )
        out["too_large"] = True
        return out
    if return_path:
        out["path"] = path
    if return_b64:
        with open(path, "rb") as f:
            out["b64"] = base64.b64encode(f.read()).decode("ascii")
    return out




def materialize_input(item: Dict[str, Any], tmpdir: str, suggested_ext: str = ".bin") -> str:
    """Return a path to the input bytes; either downloads, decodes, or echoes a path."""
    if item.get("kind") == "url":
        data = download_bytes(item["url"])
        ext = suggested_ext
        try:
            tail = item["url"].split("?")[0].rsplit(".", 1)[-1].lower()
            if 1 <= len(tail) <= 5 and tail.isalnum():
                ext = "." + tail
        except Exception:
            pass
        path = os.path.join(tmpdir, f"in{ext}")
        with open(path, "wb") as f:
            f.write(data)
        return path
    if item.get("kind") == "b64":
        path = os.path.join(tmpdir, f"in{suggested_ext}")
        with open(path, "wb") as f:
            f.write(item["bytes"])
        return path
    if item.get("kind") == "path":
        p = item["path"]
        if not os.path.exists(p):
            raise FileNotFoundError(f"local path not found: {p}")
        return p
    raise ValueError(f"unsupported input kind: {item.get('kind')}")




_VALID_TASKS = {
    "probe",
    "thumbnail",
    "gif",
    "transcode",
    "trim",
    "concat",
    "extract_audio",
    "frames",
    "scene_detect",
    "waveform",
    "spectrogram",
    "metadata",
    "subtitles_burn",
}


def task_probe(input_path: str, timeout: int) -> Dict[str, Any]:
    rc, out, err = run_ffmpeg(build_probe_argv(input_path), timeout=timeout)
    if rc != 0:
        return {"error": f"ffprobe failed (rc={rc}): {_truncate_log(err)}"}
    return {"probe": parse_probe_json(out)}


def task_metadata(input_path: str, timeout: int) -> Dict[str, Any]:
    """Probe convenience: return just format-level + per-stream summaries."""
    rc, out, err = run_ffmpeg(build_probe_argv(input_path), timeout=timeout)
    if rc != 0:
        return {"error": f"ffprobe failed (rc={rc}): {_truncate_log(err)}"}
    data = parse_probe_json(out)
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    summary = {
        "format_name": fmt.get("format_name"),
        "duration": float(fmt.get("duration", 0.0)) if fmt.get("duration") else None,
        "size_bytes": int(fmt.get("size", 0)) if fmt.get("size") else None,
        "bit_rate": int(fmt.get("bit_rate", 0)) if fmt.get("bit_rate") else None,
        "streams": [
            {
                "index": s.get("index"),
                "codec_type": s.get("codec_type"),
                "codec_name": s.get("codec_name"),
                "width": s.get("width"),
                "height": s.get("height"),
                "sample_rate": s.get("sample_rate"),
                "channels": s.get("channels"),
                "duration": s.get("duration"),
            }
            for s in streams
        ],
        "tags": fmt.get("tags") or {},
    }
    return {"metadata": summary}


def task_thumbnail(
    input_path: str, opts: Dict[str, Any], tmpdir: str, timeout: int, max_bytes: int
) -> Dict[str, Any]:
    at = parse_timestamp(opts.get("at", 1.0), default=1.0)
    fmt = (opts.get("output_format") or "png").lower()
    if fmt not in {"png", "jpg", "jpeg", "webp"}:
        return {"error": f"unsupported thumbnail format '{fmt}'"}
    out_path = os.path.join(tmpdir, f"thumbnail.{fmt}")
    width = opts.get("width")
    argv = build_thumbnail_argv(input_path, out_path, at, width=width)
    rc, out, err = run_ffmpeg(argv, timeout=timeout)
    if rc != 0:
        return {"error": f"thumbnail failed (rc={rc}): {_truncate_log(err)}"}
    r = read_output(
        out_path,
        max_bytes,
        return_b64=bool(opts.get("return_b64", True)),
        return_path=bool(opts.get("return_path", False)),
    )
    r["at"] = at
    r["format"] = fmt
    return {"thumbnail": r}


def task_gif(
    input_path: str, opts: Dict[str, Any], tmpdir: str, timeout: int, max_bytes: int
) -> Dict[str, Any]:
    start = parse_timestamp(opts.get("start", 0.0), default=0.0)
    duration = float(opts.get("duration", 3.0))
    fps = parse_fps(opts.get("fps", 10.0)) or 10.0
    width = int(opts.get("width", 320))
    out_path = os.path.join(tmpdir, "out.gif")
    argv = build_gif_argv(input_path, out_path, start, duration, fps, width)
    rc, out, err = run_ffmpeg(argv, timeout=timeout)
    if rc != 0:
        return {"error": f"gif failed (rc={rc}): {_truncate_log(err)}"}
    r = read_output(
        out_path,
        max_bytes,
        return_b64=bool(opts.get("return_b64", True)),
        return_path=bool(opts.get("return_path", False)),
    )
    r.update({"start": start, "duration": duration, "fps": fps, "width": width})
    return {"gif": r}


def task_transcode(
    input_path: str, opts: Dict[str, Any], tmpdir: str, timeout: int, max_bytes: int
) -> Dict[str, Any]:
    fmt = (opts.get("output_format") or "mp4").lower()
    if fmt not in {"mp4", "webm", "mkv", "mov", "avi", "ts", "flv"}:
        return {"error": f"unsupported transcode output_format '{fmt}'"}
    out_path = os.path.join(tmpdir, f"out.{fmt}")
    scale = parse_scale(opts.get("scale"))
    fps = parse_fps(opts.get("fps"))
    argv = build_transcode_argv(
        input_path,
        out_path,
        vcodec=opts.get("vcodec"),
        acodec=opts.get("acodec"),
        crf=opts.get("crf"),
        preset=opts.get("preset"),
        bitrate=opts.get("bitrate"),
        scale=scale,
        fps=fps,
    )
    rc, _o, err = run_ffmpeg(argv, timeout=timeout)
    if rc != 0:
        return {"error": f"transcode failed (rc={rc}): {_truncate_log(err)}"}
    r = read_output(
        out_path,
        max_bytes,
        return_b64=bool(opts.get("return_b64", True)),
        return_path=bool(opts.get("return_path", False)),
    )
    r["output_format"] = fmt
    return {"transcode": r}


def task_trim(
    input_path: str, opts: Dict[str, Any], tmpdir: str, timeout: int, max_bytes: int
) -> Dict[str, Any]:
    start = parse_timestamp(opts.get("start", 0.0), default=0.0)
    end = parse_timestamp(opts.get("end", start + 1.0), default=start + 1.0)
    if end <= start:
        return {"error": f"trim end ({end}) must be > start ({start})"}
    fmt = (opts.get("output_format") or "mp4").lower()
    out_path = os.path.join(tmpdir, f"trim.{fmt}")
    copy_codecs = bool(opts.get("copy_codecs", True))
    argv = build_trim_argv(input_path, out_path, start, end, copy_codecs=copy_codecs)
    rc, _o, err = run_ffmpeg(argv, timeout=timeout)
    if rc != 0:
        return {"error": f"trim failed (rc={rc}): {_truncate_log(err)}"}
    r = read_output(
        out_path,
        max_bytes,
        return_b64=bool(opts.get("return_b64", True)),
        return_path=bool(opts.get("return_path", False)),
    )
    r.update({"start": start, "end": end})
    return {"trim": r}


def task_concat(
    input_paths: List[str], opts: Dict[str, Any], tmpdir: str, timeout: int, max_bytes: int
) -> Dict[str, Any]:
    if len(input_paths) < 2:
        return {"error": "concat requires at least 2 inputs"}
    list_path = os.path.join(tmpdir, "concat.txt")
    with open(list_path, "w", encoding="utf-8") as f:
        for p in input_paths:
            esc = p.replace("'", "'\\''")
            f.write(f"file '{esc}'\n")
    fmt = (opts.get("output_format") or "mp4").lower()
    out_path = os.path.join(tmpdir, f"concat.{fmt}")
    copy_codecs = bool(opts.get("copy_codecs", True))
    argv = build_concat_argv(list_path, out_path, copy_codecs=copy_codecs)
    rc, _o, err = run_ffmpeg(argv, timeout=timeout)
    if rc != 0:
        return {"error": f"concat failed (rc={rc}): {_truncate_log(err)}"}
    r = read_output(
        out_path,
        max_bytes,
        return_b64=bool(opts.get("return_b64", True)),
        return_path=bool(opts.get("return_path", False)),
    )
    r["inputs"] = len(input_paths)
    return {"concat": r}


def task_extract_audio(
    input_path: str, opts: Dict[str, Any], tmpdir: str, timeout: int, max_bytes: int
) -> Dict[str, Any]:
    fmt = (opts.get("output_format") or "mp3").lower()
    if fmt not in {"wav", "mp3", "aac", "flac", "ogg", "m4a", "opus"}:
        return {"error": f"unsupported extract_audio output_format '{fmt}'"}
    codec_map = {
        "wav": "pcm_s16le",
        "mp3": "libmp3lame",
        "aac": "aac",
        "flac": "flac",
        "ogg": "libvorbis",
        "m4a": "aac",
        "opus": "libopus",
    }
    acodec = opts.get("acodec") or codec_map.get(fmt)
    bitrate = opts.get("bitrate")
    out_path = os.path.join(tmpdir, f"audio.{fmt}")
    argv = build_extract_audio_argv(input_path, out_path, acodec=acodec, bitrate=bitrate)
    rc, _o, err = run_ffmpeg(argv, timeout=timeout)
    if rc != 0:
        return {"error": f"extract_audio failed (rc={rc}): {_truncate_log(err)}"}
    r = read_output(
        out_path,
        max_bytes,
        return_b64=bool(opts.get("return_b64", True)),
        return_path=bool(opts.get("return_path", False)),
    )
    r.update({"format": fmt, "acodec": acodec})
    return {"extract_audio": r}


def task_frames(
    input_path: str, opts: Dict[str, Any], tmpdir: str, timeout: int, max_bytes: int
) -> Dict[str, Any]:
    """Extract N evenly-spaced frames or one every K seconds."""
    duration_hint = opts.get("duration")
    if duration_hint is None:
        rc, out, _err = run_ffmpeg(build_probe_argv(input_path), timeout=timeout)
        if rc == 0:
            data = parse_probe_json(out)
            try:
                duration_hint = float((data.get("format") or {}).get("duration", 0.0))
            except Exception:
                duration_hint = 0.0
    try:
        duration_hint = float(duration_hint or 0.0)
    except Exception:
        duration_hint = 0.0

    timestamps: List[float] = []
    every = opts.get("every")
    n = opts.get("n", 8)
    if every is not None:
        every = float(every)
        if every <= 0:
            return {"error": "frames.every must be > 0"}
        if duration_hint <= 0:
            return {"error": "could not determine duration; pass 'duration' explicitly"}
        t = 0.0
        while t < duration_hint and len(timestamps) < 256:
            timestamps.append(t)
            t += every
    else:
        n = max(1, int(n))
        if duration_hint <= 0:
            timestamps = [float(i) for i in range(n)]
        else:
            for i in range(n):
                frac = (i + 0.5) / n
                timestamps.append(round(duration_hint * frac, 3))

    fmt = (opts.get("output_format") or "png").lower()
    if fmt not in {"png", "jpg", "jpeg", "webp"}:
        return {"error": f"unsupported frames output_format '{fmt}'"}

    pattern = os.path.join(tmpdir, "frame_{i:04d}." + fmt)
    argv_list = build_frames_argv(input_path, pattern, timestamps)
    frames_out: List[Dict[str, Any]] = []
    for ts, argv in zip(timestamps, argv_list):
        rc, _o, err = run_ffmpeg(argv, timeout=timeout)
        out_path = argv[-1]
        if rc != 0 or not os.path.exists(out_path):
            frames_out.append({"at": ts, "error": _truncate_log(err)})
            continue
        r = read_output(
            out_path,
            max_bytes,
            return_b64=bool(opts.get("return_b64", True)),
            return_path=bool(opts.get("return_path", False)),
        )
        r["at"] = ts
        frames_out.append(r)
    return {"frames": frames_out, "count": len(frames_out), "format": fmt}


def task_scene_detect(input_path: str, opts: Dict[str, Any], timeout: int) -> Dict[str, Any]:
    threshold = float(opts.get("threshold", 0.4))
    if not 0.0 < threshold < 1.0:
        return {"error": "scene_detect threshold must be in (0, 1)"}
    argv = build_scene_detect_argv(input_path, threshold)
    rc, _o, err = run_ffmpeg(argv, timeout=timeout)
    if rc != 0:
        return {"error": f"scene_detect failed (rc={rc}): {_truncate_log(err)}"}
    timestamps = parse_scene_timestamps(err)
    return {"scene_detect": {"threshold": threshold, "scenes": timestamps, "count": len(timestamps)}}


def task_waveform(
    input_path: str, opts: Dict[str, Any], tmpdir: str, timeout: int, max_bytes: int
) -> Dict[str, Any]:
    width = int(opts.get("width", 1200))
    height = int(opts.get("height", 240))
    colors = str(opts.get("colors", "blue"))
    out_path = os.path.join(tmpdir, "waveform.png")
    argv = build_waveform_argv(input_path, out_path, width=width, height=height, colors=colors)
    rc, _o, err = run_ffmpeg(argv, timeout=timeout)
    if rc != 0:
        return {"error": f"waveform failed (rc={rc}): {_truncate_log(err)}"}
    r = read_output(
        out_path,
        max_bytes,
        return_b64=bool(opts.get("return_b64", True)),
        return_path=bool(opts.get("return_path", False)),
    )
    r.update({"width": width, "height": height, "colors": colors})
    return {"waveform": r}


def task_spectrogram(
    input_path: str, opts: Dict[str, Any], tmpdir: str, timeout: int, max_bytes: int
) -> Dict[str, Any]:
    width = int(opts.get("width", 1200))
    height = int(opts.get("height", 480))
    mode = str(opts.get("mode", "combined"))
    out_path = os.path.join(tmpdir, "spectrogram.png")
    argv = build_spectrogram_argv(input_path, out_path, width=width, height=height, mode=mode)
    rc, _o, err = run_ffmpeg(argv, timeout=timeout)
    if rc != 0:
        return {"error": f"spectrogram failed (rc={rc}): {_truncate_log(err)}"}
    r = read_output(
        out_path,
        max_bytes,
        return_b64=bool(opts.get("return_b64", True)),
        return_path=bool(opts.get("return_path", False)),
    )
    r.update({"width": width, "height": height, "mode": mode})
    return {"spectrogram": r}


def task_subtitles_burn(
    input_path: str, opts: Dict[str, Any], tmpdir: str, timeout: int, max_bytes: int
) -> Dict[str, Any]:
    srt_path = None
    srt_url = opts.get("srt_url")
    srt_b64 = opts.get("srt_b64")
    if srt_url:
        try:
            data = download_bytes(srt_url)
        except Exception as e:
            return {"error": f"failed to fetch srt_url: {e}"}
        srt_path = os.path.join(tmpdir, "subs.srt")
        with open(srt_path, "wb") as f:
            f.write(data)
    elif srt_b64:
        try:
            data = decode_b64(srt_b64)
        except Exception as e:
            return {"error": f"failed to decode srt_b64: {e}"}
        srt_path = os.path.join(tmpdir, "subs.srt")
        with open(srt_path, "wb") as f:
            f.write(data)
    else:
        return {"error": "subtitles_burn requires srt_url or srt_b64"}

    fmt = (opts.get("output_format") or "mp4").lower()
    out_path = os.path.join(tmpdir, f"burned.{fmt}")
    vcodec = opts.get("vcodec") or "libx264"
    crf = int(opts.get("crf", 23))
    argv = build_subtitles_burn_argv(input_path, srt_path, out_path, vcodec=vcodec, crf=crf)
    rc, _o, err = run_ffmpeg(argv, timeout=timeout)
    if rc != 0:
        return {"error": f"subtitles_burn failed (rc={rc}): {_truncate_log(err)}"}
    r = read_output(
        out_path,
        max_bytes,
        return_b64=bool(opts.get("return_b64", True)),
        return_path=bool(opts.get("return_path", False)),
    )
    r.update({"vcodec": vcodec, "crf": crf, "output_format": fmt})
    return {"subtitles_burn": r}




def process_input(
    item: Dict[str, Any],
    all_items: List[Dict[str, Any]],
    tasks: List[str],
    opts: Dict[str, Any],
) -> Dict[str, Any]:
    """Run all tasks on one input. For 'concat', all inputs are materialized."""
    out: Dict[str, Any] = {"input": {"kind": item.get("kind")}}
    if item.get("kind") == "url":
        out["input"]["url"] = item.get("url")
    if item.get("error"):
        out["error"] = item["error"]
        return out

    timeout = int(opts.get("timeout", _default_timeout()))
    max_bytes = int(opts.get("max_output_bytes", _default_max_output_bytes()))

    with tempfile.TemporaryDirectory(prefix="ffmpeg_job_") as tmpdir:
        try:
            input_path = materialize_input(item, tmpdir)
        except Exception as e:
            out["error"] = f"materialize failed: {e}"
            return out

        for t in tasks:
            try:
                if t == "probe":
                    out.update(task_probe(input_path, timeout))
                elif t == "metadata":
                    out.update(task_metadata(input_path, timeout))
                elif t == "thumbnail":
                    out.update(task_thumbnail(input_path, opts.get("thumbnail") or {}, tmpdir, timeout, max_bytes))
                elif t == "gif":
                    out.update(task_gif(input_path, opts.get("gif") or {}, tmpdir, timeout, max_bytes))
                elif t == "transcode":
                    out.update(task_transcode(input_path, opts.get("transcode") or {}, tmpdir, timeout, max_bytes))
                elif t == "trim":
                    out.update(task_trim(input_path, opts.get("trim") or {}, tmpdir, timeout, max_bytes))
                elif t == "extract_audio":
                    out.update(task_extract_audio(input_path, opts.get("extract_audio") or {}, tmpdir, timeout, max_bytes))
                elif t == "frames":
                    out.update(task_frames(input_path, opts.get("frames") or {}, tmpdir, timeout, max_bytes))
                elif t == "scene_detect":
                    out.update(task_scene_detect(input_path, opts.get("scene_detect") or {}, timeout))
                elif t == "waveform":
                    out.update(task_waveform(input_path, opts.get("waveform") or {}, tmpdir, timeout, max_bytes))
                elif t == "spectrogram":
                    out.update(task_spectrogram(input_path, opts.get("spectrogram") or {}, tmpdir, timeout, max_bytes))
                elif t == "subtitles_burn":
                    out.update(task_subtitles_burn(input_path, opts.get("subtitles_burn") or {}, tmpdir, timeout, max_bytes))
                elif t == "concat":
                    paths = [input_path]
                    for other in all_items:
                        if other is item or other.get("error"):
                            continue
                        sub_dir = tempfile.mkdtemp(prefix="ffmpeg_concat_", dir=tmpdir)
                        try:
                            paths.append(materialize_input(other, sub_dir))
                        except Exception as e:
                            out.setdefault("warnings", []).append(f"concat: failed to fetch input: {e}")
                    out.update(task_concat(paths, opts.get("concat") or {}, tmpdir, timeout, max_bytes))
                else:
                    out.setdefault("warnings", []).append(f"unknown task: {t}")
            except subprocess.TimeoutExpired:
                out.setdefault("warnings", []).append(f"task {t} timed out after {timeout}s")
            except Exception as e:
                out.setdefault("warnings", []).append(f"task {t} raised: {e}")
    return out




def handler(event: Dict[str, Any]) -> Dict[str, Any]:
    bin_err = _check_binaries()
    if bin_err:
        return {"error": bin_err}

    inp = event.get("input") or {}
    items = collect_inputs(inp)
    if not items:
        return {
            "error": "missing input: provide media_url, media_urls, media_b64, or medias[]"
        }

    tasks = inp.get("tasks") or ["probe"]
    if isinstance(tasks, str):
        tasks = [tasks]
    bad = [t for t in tasks if t not in _VALID_TASKS]
    if bad:
        return {"error": f"unknown task(s): {bad}. Valid: {sorted(_VALID_TASKS)}"}

    opts: Dict[str, Any] = {
        "timeout": int(inp.get("timeout", _default_timeout())),
        "max_output_bytes": int(inp.get("max_output_bytes", _default_max_output_bytes())),
        "return_b64": bool(inp.get("return_b64", True)),
        "return_path": bool(inp.get("return_path", False)),
    }
    for t in _VALID_TASKS:
        if t in inp and isinstance(inp[t], dict):
            opts[t] = inp[t]

    if len(tasks) == 1 and tasks[0] in _VALID_TASKS:
        merged = dict(inp)
        for key in (
            "media_url",
            "media_urls",
            "media_b64",
            "medias",
            "tasks",
            "timeout",
            "max_output_bytes",
        ):
            merged.pop(key, None)
        for t in _VALID_TASKS:
            merged.pop(t, None)
        base = opts.get(tasks[0]) or {}
        merged.update(base)
        merged.setdefault("return_b64", opts["return_b64"])
        merged.setdefault("return_path", opts["return_path"])
        opts[tasks[0]] = merged
    else:
        for t in tasks:
            block = opts.get(t) or {}
            block.setdefault("return_b64", opts["return_b64"])
            block.setdefault("return_path", opts["return_path"])
            opts[t] = block

    if "concat" in tasks:
        results: List[Dict[str, Any]] = []
        first_done = False
        for item in items:
            non_concat_tasks = [t for t in tasks if t != "concat"]
            r = process_input(item, items, non_concat_tasks, opts) if non_concat_tasks else {
                "input": {"kind": item.get("kind"), "url": item.get("url")}
            }
            if not first_done and not item.get("error"):
                concat_only = process_input(item, items, ["concat"], opts)
                for k, v in concat_only.items():
                    if k == "input":
                        continue
                    r[k] = v
                first_done = True
            results.append(r)
        response = {"results": results, "tasks": tasks}
    else:
        results = [process_input(item, items, tasks, opts) for item in items]
        response = {"results": results, "tasks": tasks}

    response["ffmpeg"] = FFMPEG_BIN
    response["ffprobe"] = FFPROBE_BIN
    response["max_output_bytes"] = opts["max_output_bytes"]
    response["timeout"] = opts["timeout"]
    return response


if runpod is not None:
    runpod.serverless.start({"handler": handler})
