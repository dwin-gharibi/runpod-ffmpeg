"""CPU-runnable tests for the ffmpeg serverless handler.

The tests are organized in two layers:

  1. Pure-Python tests that don't need ffmpeg at all (param parsers,
     argv builders, probe JSON parsing, output size enforcement,
     scene-timestamp parsing).
  2. End-to-end tests that *do* exercise ffmpeg if it is installed; if
     ffmpeg is missing on PATH we monkey-patch `subprocess.run` and assert
     the constructed argv is correct for each task.

Run:
    python3 test_handler.py
"""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from typing import Any, Dict, List
from unittest import mock

import handler as H




def _has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _make_tiny_mp4(path: str) -> bool:
    """Try to synthesize a tiny mp4 with a real ffmpeg, for live tests.

    Returns True on success, False otherwise.
    """
    if not _has_ffmpeg():
        return False
    argv = [
        shutil.which("ffmpeg"),
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=160x120:rate=10:duration=2",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=2",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-shortest",
        path,
    ]
    proc = subprocess.run(argv, capture_output=True, timeout=60)
    return proc.returncode == 0 and os.path.exists(path) and os.path.getsize(path) > 0


class FakeProc:
    def __init__(self, returncode=0, stdout=b"", stderr=b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class FakeRunner:
    def __init__(self):
        self.calls: List[List[str]] = []
        self.next_results: List[FakeProc] = []
        self.default_stdout = b""
        self.default_stderr = b""

    def queue(self, stdout=b"", stderr=b"", returncode=0):
        self.next_results.append(FakeProc(returncode, stdout, stderr))

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        if argv and isinstance(argv[-1], str) and "/" in argv[-1] and not argv[-1].endswith("-"):
            out_path = argv[-1]
            try:
                os.makedirs(os.path.dirname(out_path), exist_ok=True)
                with open(out_path, "wb") as f:
                    f.write(b"fake-output-bytes")
            except Exception:
                pass
        if self.next_results:
            return self.next_results.pop(0)
        return FakeProc(0, self.default_stdout, self.default_stderr)




class TestParsers(unittest.TestCase):
    def test_parse_timestamp_numeric(self):
        self.assertEqual(H.parse_timestamp(5), 5.0)
        self.assertEqual(H.parse_timestamp(5.5), 5.5)
        self.assertEqual(H.parse_timestamp("5.5"), 5.5)

    def test_parse_timestamp_hms(self):
        self.assertEqual(H.parse_timestamp("00:00:05"), 5.0)
        self.assertEqual(H.parse_timestamp("00:01:30"), 90.0)
        self.assertEqual(H.parse_timestamp("01:02:03.5"), 3723.5)

    def test_parse_timestamp_mmss(self):
        self.assertEqual(H.parse_timestamp("01:30"), 90.0)

    def test_parse_timestamp_default(self):
        self.assertEqual(H.parse_timestamp(None, default=2.0), 2.0)
        self.assertEqual(H.parse_timestamp("", default=1.0), 1.0)

    def test_parse_timestamp_invalid(self):
        with self.assertRaises(ValueError):
            H.parse_timestamp("not a time")
        with self.assertRaises(ValueError):
            H.parse_timestamp({"bad": "type"})

    def test_parse_scale_valid(self):
        self.assertEqual(H.parse_scale("1280:720"), "1280:720")
        self.assertEqual(H.parse_scale("iw/2:ih/2"), "iw/2:ih/2")
        self.assertEqual(H.parse_scale("iw*2:-2"), "iw*2:-2")
        self.assertIsNone(H.parse_scale(None))
        self.assertIsNone(H.parse_scale(""))

    def test_parse_scale_invalid(self):
        with self.assertRaises(ValueError):
            H.parse_scale("1280x720")
        with self.assertRaises(ValueError):
            H.parse_scale("1280")
        with self.assertRaises(ValueError):
            H.parse_scale(1280)

    def test_parse_fps(self):
        self.assertEqual(H.parse_fps(30), 30.0)
        self.assertEqual(H.parse_fps("23.976"), 23.976)
        self.assertIsNone(H.parse_fps(None))
        with self.assertRaises(ValueError):
            H.parse_fps(0)
        with self.assertRaises(ValueError):
            H.parse_fps(-1)
        with self.assertRaises(ValueError):
            H.parse_fps("not a number")




class TestArgvBuilders(unittest.TestCase):
    def test_probe_argv(self):
        argv = H.build_probe_argv("/tmp/in.mp4")
        self.assertEqual(argv[-1], "/tmp/in.mp4")
        self.assertIn("-show_format", argv)
        self.assertIn("-show_streams", argv)
        self.assertIn("-of", argv)
        self.assertEqual(argv[argv.index("-of") + 1], "json")
        self.assertIn("-v", argv)
        self.assertEqual(argv[argv.index("-v") + 1], "error")

    def test_thumbnail_argv(self):
        argv = H.build_thumbnail_argv("/tmp/in.mp4", "/tmp/t.png", at=5.0)
        self.assertIn("-ss", argv)
        self.assertEqual(argv[argv.index("-ss") + 1], "5.0")
        self.assertIn("-frames:v", argv)
        self.assertEqual(argv[argv.index("-frames:v") + 1], "1")
        self.assertEqual(argv[-1], "/tmp/t.png")

    def test_thumbnail_with_width(self):
        argv = H.build_thumbnail_argv("/tmp/in.mp4", "/tmp/t.jpg", at=2.0, width=640)
        vf_idx = argv.index("-vf")
        self.assertIn("scale=640:-2", argv[vf_idx + 1])

    def test_gif_argv(self):
        argv = H.build_gif_argv("/tmp/in.mp4", "/tmp/o.gif", start=2, duration=3, fps=10, width=240)
        self.assertIn("-ss", argv)
        self.assertIn("-t", argv)
        self.assertEqual(argv[argv.index("-t") + 1], "3")
        self.assertIn("-filter_complex", argv)
        fc = argv[argv.index("-filter_complex") + 1]
        self.assertIn("fps=10", fc)
        self.assertIn("scale=240:-2", fc)
        self.assertIn("palettegen", fc)
        self.assertIn("paletteuse", fc)
        self.assertEqual(argv[-1], "/tmp/o.gif")

    def test_transcode_argv_basic(self):
        argv = H.build_transcode_argv(
            "/tmp/in.mp4",
            "/tmp/out.mp4",
            vcodec="libx264",
            acodec="aac",
            crf=23,
            preset="medium",
            bitrate="2M",
            scale="1280:720",
            fps=30.0,
        )
        self.assertIn("-c:v", argv)
        self.assertEqual(argv[argv.index("-c:v") + 1], "libx264")
        self.assertIn("-c:a", argv)
        self.assertEqual(argv[argv.index("-c:a") + 1], "aac")
        self.assertIn("-crf", argv)
        self.assertEqual(argv[argv.index("-crf") + 1], "23")
        self.assertIn("-preset", argv)
        self.assertEqual(argv[argv.index("-preset") + 1], "medium")
        self.assertIn("-b:v", argv)
        self.assertEqual(argv[argv.index("-b:v") + 1], "2M")
        vf = argv[argv.index("-vf") + 1]
        self.assertIn("scale=1280:720", vf)
        self.assertIn("fps=30", vf)
        self.assertEqual(argv[-1], "/tmp/out.mp4")

    def test_trim_argv_copy_codecs(self):
        argv = H.build_trim_argv("/tmp/in.mp4", "/tmp/o.mp4", start=5, end=10)
        self.assertEqual(argv[argv.index("-ss") + 1], "5.0")
        self.assertEqual(argv[argv.index("-t") + 1], "5.0")
        self.assertIn("-c", argv)
        self.assertEqual(argv[argv.index("-c") + 1], "copy")

    def test_concat_argv(self):
        argv = H.build_concat_argv("/tmp/list.txt", "/tmp/o.mp4")
        self.assertIn("-f", argv)
        self.assertEqual(argv[argv.index("-f") + 1], "concat")
        self.assertIn("-safe", argv)
        self.assertEqual(argv[argv.index("-safe") + 1], "0")
        self.assertEqual(argv[argv.index("-i") + 1], "/tmp/list.txt")

    def test_extract_audio_argv(self):
        argv = H.build_extract_audio_argv("/tmp/in.mp4", "/tmp/a.mp3", acodec="libmp3lame", bitrate="128k")
        self.assertIn("-vn", argv)
        self.assertEqual(argv[argv.index("-c:a") + 1], "libmp3lame")
        self.assertEqual(argv[argv.index("-b:a") + 1], "128k")
        self.assertEqual(argv[-1], "/tmp/a.mp3")

    def test_frames_argv_one_per_ts(self):
        argv_list = H.build_frames_argv("/tmp/in.mp4", "/tmp/f_{i:04d}.png", [0.5, 1.5, 2.5])
        self.assertEqual(len(argv_list), 3)
        for i, argv in enumerate(argv_list):
            self.assertIn("-ss", argv)
            self.assertIn("-frames:v", argv)
            self.assertEqual(argv[argv.index("-frames:v") + 1], "1")
            self.assertEqual(argv[-1], f"/tmp/f_{i:04d}.png")

    def test_scene_detect_argv(self):
        argv = H.build_scene_detect_argv("/tmp/in.mp4", 0.4)
        f = argv[argv.index("-filter:v") + 1]
        self.assertIn("gt(scene,0.4)", f)
        self.assertIn("showinfo", f)
        self.assertIn("-f", argv)
        self.assertEqual(argv[argv.index("-f") + 1], "null")
        self.assertEqual(argv[-1], "-")

    def test_waveform_argv(self):
        argv = H.build_waveform_argv("/tmp/in.mp4", "/tmp/w.png", width=1024, height=200, colors="red")
        fc = argv[argv.index("-filter_complex") + 1]
        self.assertIn("showwavespic", fc)
        self.assertIn("s=1024x200", fc)
        self.assertIn("colors=red", fc)

    def test_spectrogram_argv(self):
        argv = H.build_spectrogram_argv("/tmp/in.mp4", "/tmp/s.png", width=800, height=400, mode="separate")
        fc = argv[argv.index("-filter_complex") + 1]
        self.assertIn("showspectrumpic", fc)
        self.assertIn("s=800x400", fc)
        self.assertIn("mode=separate", fc)

    def test_subtitles_burn_argv(self):
        argv = H.build_subtitles_burn_argv("/tmp/in.mp4", "/tmp/subs.srt", "/tmp/o.mp4", vcodec="libx264", crf=20)
        vf = argv[argv.index("-vf") + 1]
        self.assertIn("subtitles=", vf)
        self.assertIn("subs.srt", vf)
        self.assertEqual(argv[argv.index("-c:v") + 1], "libx264")
        self.assertEqual(argv[argv.index("-crf") + 1], "20")




_FAKE_PROBE_JSON = json.dumps(
    {
        "format": {
            "filename": "in.mp4",
            "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
            "duration": "10.123",
            "size": "123456",
            "bit_rate": "98765",
            "tags": {"title": "Test"},
        },
        "streams": [
            {
                "index": 0,
                "codec_type": "video",
                "codec_name": "h264",
                "width": 320,
                "height": 180,
            },
            {
                "index": 1,
                "codec_type": "audio",
                "codec_name": "aac",
                "sample_rate": "48000",
                "channels": 2,
            },
        ],
    }
)


class TestProbeAndScenes(unittest.TestCase):
    def test_parse_probe_json_ok(self):
        data = H.parse_probe_json(_FAKE_PROBE_JSON)
        self.assertEqual(data["format"]["format_name"], "mov,mp4,m4a,3gp,3g2,mj2")
        self.assertEqual(len(data["streams"]), 2)

    def test_parse_probe_json_broken(self):
        self.assertEqual(H.parse_probe_json(""), {})
        self.assertEqual(H.parse_probe_json("{not json"), {})

    def test_parse_scene_timestamps(self):
        sample = (
            "[Parsed_showinfo_1 @ 0x55] n:0 pts:0 pts_time:0.0 ...\n"
            "[Parsed_showinfo_1 @ 0x55] n:1 pts:240 pts_time:2.4 dur:..."
            "[Parsed_showinfo_1 @ 0x55] n:2 pts:520 pts_time:5.2"
        )
        ts = H.parse_scene_timestamps(sample)
        self.assertEqual(ts, [0.0, 2.4, 5.2])

    def test_parse_scene_timestamps_empty(self):
        self.assertEqual(H.parse_scene_timestamps(""), [])
        self.assertEqual(H.parse_scene_timestamps("nothing here"), [])




class TestReadOutput(unittest.TestCase):
    def test_under_limit_returns_b64(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.bin")
            with open(p, "wb") as f:
                f.write(b"hello")
            r = H.read_output(p, max_output_bytes=10, return_b64=True)
            self.assertEqual(r["size_bytes"], 5)
            self.assertEqual(base64.b64decode(r["b64"]), b"hello")
            self.assertNotIn("error", r)

    def test_over_limit_errors(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.bin")
            with open(p, "wb") as f:
                f.write(b"x" * 1024)
            r = H.read_output(p, max_output_bytes=100, return_b64=True)
            self.assertTrue(r.get("too_large"))
            self.assertIn("error", r)
            self.assertNotIn("b64", r)

    def test_missing_file(self):
        r = H.read_output("/tmp/_does_not_exist_xyzzy", max_output_bytes=10)
        self.assertIn("error", r)

    def test_return_path_only(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.bin")
            with open(p, "wb") as f:
                f.write(b"abc")
            r = H.read_output(p, max_output_bytes=100, return_b64=False, return_path=True)
            self.assertEqual(r["path"], p)
            self.assertNotIn("b64", r)




class TestCollectInputs(unittest.TestCase):
    def test_media_url(self):
        items = H.collect_inputs({"media_url": "https://x.com/a.mp4"})
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["kind"], "url")

    def test_media_urls_list(self):
        items = H.collect_inputs({"media_urls": ["a", "b", "c"]})
        self.assertEqual(len(items), 3)
        self.assertTrue(all(i["kind"] == "url" for i in items))

    def test_medias_mixed(self):
        good_b64 = base64.b64encode(b"hi").decode("ascii")
        items = H.collect_inputs(
            {
                "medias": [
                    {"type": "url", "data": "https://x.com/a.mp4"},
                    {"type": "b64", "data": good_b64},
                    {"type": "b64", "data": "!!!notbase64"},
                    {"type": "path", "data": "/tmp/local.mp4"},
                    {"type": "garbage", "data": "x"},
                ]
            }
        )
        self.assertEqual(len(items), 5)
        self.assertEqual(items[0]["kind"], "url")
        self.assertEqual(items[1]["bytes"], b"hi")
        self.assertTrue("error" in items[2] or "bytes" in items[2])
        self.assertEqual(items[3]["kind"], "path")
        self.assertEqual(items[3]["path"], "/tmp/local.mp4")
        self.assertIn("error", items[4])

    def test_data_uri_b64(self):
        items = H.collect_inputs(
            {"media_b64": "data:video/mp4;base64," + base64.b64encode(b"hi").decode("ascii")}
        )
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["bytes"], b"hi")

    def test_empty(self):
        self.assertEqual(H.collect_inputs({}), [])




class TestTaskArgvUnderMock(unittest.TestCase):
    """Drive each task through the handler with a fake subprocess.run.

    We force FFMPEG_BIN / FFPROBE_BIN to plausible values so argv assertions
    work even when the binaries are absent.
    """

    def setUp(self):
        self._saved_bins = (H.FFMPEG_BIN, H.FFPROBE_BIN)
        H.FFMPEG_BIN = "/fake/ffmpeg"
        H.FFPROBE_BIN = "/fake/ffprobe"
        self.runner = FakeRunner()
        self._patcher = mock.patch.object(subprocess, "run", side_effect=self.runner)
        self._patcher.start()

    def tearDown(self):
        self._patcher.stop()
        H.FFMPEG_BIN, H.FFPROBE_BIN = self._saved_bins

    def _b64_dummy(self) -> str:
        return base64.b64encode(b"fakevideo").decode("ascii")

    def test_handler_probe(self):
        self.runner.queue(stdout=_FAKE_PROBE_JSON.encode("utf-8"))
        event = {"input": {"media_b64": self._b64_dummy(), "tasks": ["probe"]}}
        resp = H.handler(event)
        self.assertIn("results", resp)
        r0 = resp["results"][0]
        self.assertIn("probe", r0, msg=r0)
        self.assertEqual(r0["probe"]["format"]["format_name"], "mov,mp4,m4a,3gp,3g2,mj2")
        argv = self.runner.calls[0]
        self.assertEqual(argv[0], "/fake/ffprobe")
        self.assertIn("-show_format", argv)
        self.assertIn("-show_streams", argv)

    def test_handler_thumbnail(self):
        self.runner.queue()
        event = {
            "input": {
                "media_b64": self._b64_dummy(),
                "tasks": ["thumbnail"],
                "thumbnail": {"at": 5, "output_format": "png", "width": 320},
            }
        }
        resp = H.handler(event)
        r0 = resp["results"][0]
        self.assertIn("thumbnail", r0, msg=r0)
        argv = self.runner.calls[0]
        self.assertEqual(argv[0], "/fake/ffmpeg")
        self.assertIn("-ss", argv)
        self.assertEqual(argv[argv.index("-ss") + 1], "5.0")
        self.assertIn("-frames:v", argv)
        vf = argv[argv.index("-vf") + 1]
        self.assertIn("scale=320:-2", vf)
        self.assertTrue(argv[-1].endswith(".png"))

    def test_handler_gif(self):
        self.runner.queue()
        event = {
            "input": {
                "media_b64": self._b64_dummy(),
                "tasks": ["gif"],
                "gif": {"start": 2, "duration": 3, "fps": 10, "width": 240},
            }
        }
        resp = H.handler(event)
        r0 = resp["results"][0]
        self.assertIn("gif", r0, msg=r0)
        argv = self.runner.calls[0]
        fc = argv[argv.index("-filter_complex") + 1]
        self.assertIn("fps=10", fc)
        self.assertIn("scale=240:-2", fc)
        self.assertIn("palettegen", fc)
        self.assertIn("paletteuse", fc)

    def test_handler_transcode_to_webm(self):
        self.runner.queue()
        event = {
            "input": {
                "media_b64": self._b64_dummy(),
                "tasks": ["transcode"],
                "transcode": {
                    "output_format": "webm",
                    "vcodec": "libvpx-vp9",
                    "acodec": "libopus",
                    "crf": 36,
                    "scale": "640:-2",
                },
            }
        }
        resp = H.handler(event)
        argv = self.runner.calls[0]
        self.assertEqual(argv[argv.index("-c:v") + 1], "libvpx-vp9")
        self.assertEqual(argv[argv.index("-c:a") + 1], "libopus")
        self.assertEqual(argv[argv.index("-crf") + 1], "36")
        vf = argv[argv.index("-vf") + 1]
        self.assertIn("scale=640:-2", vf)
        self.assertTrue(argv[-1].endswith(".webm"))

    def test_handler_trim(self):
        self.runner.queue()
        event = {
            "input": {
                "media_b64": self._b64_dummy(),
                "tasks": ["trim"],
                "trim": {"start": 5, "end": 10, "output_format": "mp4"},
            }
        }
        resp = H.handler(event)
        argv = self.runner.calls[0]
        self.assertEqual(argv[argv.index("-ss") + 1], "5.0")
        self.assertEqual(argv[argv.index("-t") + 1], "5.0")
        self.assertIn("-c", argv)
        self.assertEqual(argv[argv.index("-c") + 1], "copy")

    def test_handler_extract_audio_mp3(self):
        self.runner.queue()
        event = {
            "input": {
                "media_b64": self._b64_dummy(),
                "tasks": ["extract_audio"],
                "extract_audio": {"output_format": "mp3", "bitrate": "128k"},
            }
        }
        resp = H.handler(event)
        argv = self.runner.calls[0]
        self.assertIn("-vn", argv)
        self.assertEqual(argv[argv.index("-c:a") + 1], "libmp3lame")
        self.assertEqual(argv[argv.index("-b:a") + 1], "128k")
        self.assertTrue(argv[-1].endswith(".mp3"))

    def test_handler_frames_with_explicit_duration(self):
        for _ in range(8):
            self.runner.queue()
        event = {
            "input": {
                "media_b64": self._b64_dummy(),
                "tasks": ["frames"],
                "frames": {"n": 8, "duration": 8.0, "output_format": "png"},
            }
        }
        resp = H.handler(event)
        r0 = resp["results"][0]
        self.assertIn("frames", r0, msg=r0)
        self.assertEqual(len(self.runner.calls), 8)
        for argv in self.runner.calls:
            self.assertIn("-ss", argv)
            self.assertIn("-frames:v", argv)
            self.assertTrue(argv[-1].endswith(".png"))

    def test_handler_scene_detect(self):
        fake_stderr = (
            b"[Parsed_showinfo_1 @ 0x55] n:0 pts:0 pts_time:0.0\n"
            b"[Parsed_showinfo_1 @ 0x55] n:1 pts:240 pts_time:2.4\n"
            b"[Parsed_showinfo_1 @ 0x55] n:2 pts:520 pts_time:5.2\n"
        )
        self.runner.queue(stderr=fake_stderr)
        event = {
            "input": {
                "media_b64": self._b64_dummy(),
                "tasks": ["scene_detect"],
                "scene_detect": {"threshold": 0.4},
            }
        }
        resp = H.handler(event)
        r0 = resp["results"][0]
        sd = r0["scene_detect"]
        self.assertEqual(sd["scenes"], [0.0, 2.4, 5.2])
        self.assertEqual(sd["count"], 3)
        argv = self.runner.calls[0]
        f = argv[argv.index("-filter:v") + 1]
        self.assertIn("gt(scene,0.4)", f)

    def test_handler_waveform(self):
        self.runner.queue()
        event = {
            "input": {
                "media_b64": self._b64_dummy(),
                "tasks": ["waveform"],
                "waveform": {"width": 800, "height": 200},
            }
        }
        resp = H.handler(event)
        argv = self.runner.calls[0]
        fc = argv[argv.index("-filter_complex") + 1]
        self.assertIn("showwavespic", fc)
        self.assertIn("s=800x200", fc)

    def test_handler_spectrogram(self):
        self.runner.queue()
        event = {
            "input": {
                "media_b64": self._b64_dummy(),
                "tasks": ["spectrogram"],
                "spectrogram": {"width": 640, "height": 320, "mode": "combined"},
            }
        }
        resp = H.handler(event)
        argv = self.runner.calls[0]
        fc = argv[argv.index("-filter_complex") + 1]
        self.assertIn("showspectrumpic", fc)
        self.assertIn("s=640x320", fc)
        self.assertIn("mode=combined", fc)

    def test_handler_metadata(self):
        self.runner.queue(stdout=_FAKE_PROBE_JSON.encode("utf-8"))
        event = {"input": {"media_b64": self._b64_dummy(), "tasks": ["metadata"]}}
        resp = H.handler(event)
        r0 = resp["results"][0]
        self.assertIn("metadata", r0)
        m = r0["metadata"]
        self.assertEqual(m["format_name"], "mov,mp4,m4a,3gp,3g2,mj2")
        self.assertEqual(m["streams"][0]["codec_name"], "h264")

    def test_handler_subtitles_burn_b64(self):
        self.runner.queue()
        srt_b64 = base64.b64encode(b"1\n00:00:01,000 --> 00:00:02,000\nhello\n").decode("ascii")
        event = {
            "input": {
                "media_b64": self._b64_dummy(),
                "tasks": ["subtitles_burn"],
                "subtitles_burn": {"srt_b64": srt_b64, "output_format": "mp4"},
            }
        }
        resp = H.handler(event)
        argv = self.runner.calls[0]
        vf = argv[argv.index("-vf") + 1]
        self.assertIn("subtitles=", vf)
        self.assertEqual(argv[argv.index("-c:v") + 1], "libx264")

    def test_handler_concat_two_b64_inputs(self):
        self.runner.queue()
        event = {
            "input": {
                "medias": [
                    {"type": "b64", "data": self._b64_dummy()},
                    {"type": "b64", "data": self._b64_dummy()},
                ],
                "tasks": ["concat"],
                "concat": {"output_format": "mp4"},
            }
        }
        resp = H.handler(event)
        concat_calls = [c for c in self.runner.calls if "-f" in c and c[c.index("-f") + 1] == "concat"]
        self.assertEqual(len(concat_calls), 1)
        argv = concat_calls[0]
        self.assertEqual(argv[argv.index("-safe") + 1], "0")
        self.assertEqual(argv[argv.index("-c") + 1], "copy")

    def test_handler_unknown_task(self):
        event = {"input": {"media_b64": self._b64_dummy(), "tasks": ["bogus_task"]}}
        resp = H.handler(event)
        self.assertIn("error", resp)
        self.assertIn("bogus_task", resp["error"])

    def test_handler_no_input(self):
        resp = H.handler({"input": {"tasks": ["probe"]}})
        self.assertIn("error", resp)




class TestPerInputErrors(unittest.TestCase):
    def setUp(self):
        self._saved_bins = (H.FFMPEG_BIN, H.FFPROBE_BIN)
        H.FFMPEG_BIN = "/fake/ffmpeg"
        H.FFPROBE_BIN = "/fake/ffprobe"

    def tearDown(self):
        H.FFMPEG_BIN, H.FFPROBE_BIN = self._saved_bins

    def test_ffprobe_failure_surfaces_per_input(self):
        runner = FakeRunner()
        runner.queue(returncode=1, stderr=b"could not open input")
        with mock.patch.object(subprocess, "run", side_effect=runner):
            event = {
                "input": {
                    "media_b64": base64.b64encode(b"abc").decode("ascii"),
                    "tasks": ["probe"],
                }
            }
            resp = H.handler(event)
            r0 = resp["results"][0]
            self.assertIn("error", r0)
            self.assertIn("could not open input", r0["error"])

    def test_one_bad_one_good_input(self):
        runner = FakeRunner()
        runner.queue(stdout=_FAKE_PROBE_JSON.encode("utf-8"))
        runner.queue(returncode=1, stderr=b"bad file")
        with mock.patch.object(subprocess, "run", side_effect=runner):
            event = {
                "input": {
                    "medias": [
                        {"type": "b64", "data": base64.b64encode(b"good").decode("ascii")},
                        {"type": "b64", "data": base64.b64encode(b"bad").decode("ascii")},
                    ],
                    "tasks": ["probe"],
                }
            }
            resp = H.handler(event)
            self.assertEqual(len(resp["results"]), 2)
            self.assertIn("probe", resp["results"][0])
            self.assertIn("error", resp["results"][1])

    def test_missing_binaries(self):
        H.FFMPEG_BIN = None
        H.FFPROBE_BIN = None
        resp = H.handler({"input": {"media_url": "x"}})
        self.assertIn("error", resp)
        self.assertIn("ffmpeg", resp["error"])




@unittest.skipUnless(_has_ffmpeg(), "ffmpeg not on PATH")
class TestLiveFFmpeg(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.mkdtemp(prefix="ffmpeg_live_")
        cls.fixture = os.path.join(cls.tmpdir, "tiny.mp4")
        cls.ok = _make_tiny_mp4(cls.fixture)
        H.FFMPEG_BIN = shutil.which("ffmpeg")
        H.FFPROBE_BIN = shutil.which("ffprobe")

    @classmethod
    def tearDownClass(cls):
        try:
            shutil.rmtree(cls.tmpdir)
        except Exception:
            pass

    def setUp(self):
        if not self.ok:
            self.skipTest("could not build fixture mp4")

    def test_live_probe(self):
        with open(self.fixture, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        resp = H.handler({"input": {"media_b64": b64, "tasks": ["probe"]}})
        r0 = resp["results"][0]
        self.assertIn("probe", r0, msg=r0)
        self.assertIn("format", r0["probe"])

    def test_live_thumbnail(self):
        with open(self.fixture, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        resp = H.handler(
            {
                "input": {
                    "media_b64": b64,
                    "tasks": ["thumbnail"],
                    "thumbnail": {"at": 1.0, "output_format": "png"},
                }
            }
        )
        r0 = resp["results"][0]
        self.assertIn("thumbnail", r0, msg=r0)
        self.assertIn("b64", r0["thumbnail"], msg=r0["thumbnail"])

    def test_live_extract_audio(self):
        with open(self.fixture, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        resp = H.handler(
            {
                "input": {
                    "media_b64": b64,
                    "tasks": ["extract_audio"],
                    "extract_audio": {"output_format": "wav"},
                }
            }
        )
        r0 = resp["results"][0]
        self.assertIn("extract_audio", r0, msg=r0)
        self.assertIn("b64", r0["extract_audio"], msg=r0["extract_audio"])




if __name__ == "__main__":
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for cls in (
        TestParsers,
        TestArgvBuilders,
        TestProbeAndScenes,
        TestReadOutput,
        TestCollectInputs,
        TestTaskArgvUnderMock,
        TestPerInputErrors,
        TestLiveFFmpeg,
    ):
        suite.addTests(loader.loadTestsFromTestCase(cls))
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    if result.wasSuccessful():
        print("ALL TESTS PASSED")
        sys.exit(0)
    sys.exit(1)
