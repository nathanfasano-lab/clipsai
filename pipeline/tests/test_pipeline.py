"""Runs without the ML stack: synthetic video, fake transcript, fake Postiz server."""

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np
import pytest

from clip_pipeline import highlights, render
from clip_pipeline.config import CAPTION_DEFAULTS, LINE_DEFAULTS
from clip_pipeline.postiz import Postiz, channel_settings


@pytest.fixture(scope="module")
def video(tmp_path_factory):
    """120s 1280x720 video, quiet tone with a loud burst at 70-73s."""
    path = str(tmp_path_factory.mktemp("v") / "src.mp4")
    audio = "volume='if(between(t,70,73),1.0,0.05)':eval=frame"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=120",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=120",
        "-af", audio, "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", path,
    ], check=True)
    return path


def _words():
    words, sentences = [], []
    t = 0.0
    while t < 118:
        text = "no way bro" if 69 <= t <= 73 else "this is a normal sentence here"
        toks = text.split()
        s0 = t
        for tok in toks:
            words.append({"word": tok, "start_time": round(t, 2), "end_time": round(t + 0.3, 2)})
            t += 0.4
        sentences.append({"sentence": text, "start_time": s0, "end_time": round(t - 0.1, 2)})
        t += 0.5
    return words, sentences


def test_loud_moment_is_found(video):
    words, sentences = _words()
    info = {"heatmap": [{"start_time": i, "end_time": i + 1.2, "value": 1.0 if 60 <= i <= 75 else 0.1}
                        for i in np.arange(0, 120, 1.2)]}
    score, parts = highlights.score_video(video, info, words)
    assert parts["has_heatmap"]
    line = {**LINE_DEFAULTS, "clips_per_video": 2, "min_duration": 10, "max_duration": 30, "target_duration": 20}
    moments = highlights.find_moments(score, sentences, line, 120.0)
    assert moments, "no moments found"
    best = moments[0]
    assert best["start"] <= 71 <= best["end"], best
    assert 10 <= best["end"] - best["start"] <= 30
    if len(moments) > 1:
        a, b = moments[0], moments[1]
        assert a["end"] <= b["start"] or b["end"] <= a["start"]


@pytest.mark.parametrize("mode", ["blur", "center"])
def test_render_vertical_with_captions(video, tmp_path, mode):
    words, _ = _words()
    out = str(tmp_path / f"{mode}.mp4")
    line = {**LINE_DEFAULTS, "reframe": mode, "hook_text": "wait for it"}
    render.render_clip(video, 60, 75, out, line, CAPTION_DEFAULTS, words)
    probe = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", out],
        capture_output=True, text=True, check=True).stdout)
    v = [s for s in probe["streams"] if s["codec_type"] == "video"][0]
    assert (v["width"], v["height"]) == (1080, 1920)
    assert any(s["codec_type"] == "audio" for s in probe["streams"])
    assert abs(float(probe["format"]["duration"]) - 15) < 0.6


def test_ass_highlights_spoken_word():
    words = [{"word": "no", "start_time": 10.0, "end_time": 10.3},
             {"word": "way", "start_time": 10.4, "end_time": 10.7}]
    ass = render.build_ass(words, 9.0, 20.0, CAPTION_DEFAULTS)
    lines = [l for l in ass.splitlines() if l.startswith("Dialogue")]
    assert len(lines) == 2
    assert "0:00:01.00" in lines[0] and "{\\c&H0000FFFF&}NO" in lines[0]
    assert "{\\c&H0000FFFF&}WAY" in lines[1]


class _FakePostiz(BaseHTTPRequestHandler):
    calls = []

    def _reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.calls.append(("GET", self.path, self.headers.get("Authorization"), None))
        if self.path.startswith("/public/v1/find-slot/"):
            self._reply({"date": "2026-12-04T15:00:00.000Z"})
        else:
            self._reply([{"id": "ch1", "identifier": "tiktok", "name": "me"}])

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.calls.append(("POST", self.path, self.headers.get("Authorization"), body))
        if self.path == "/public/v1/upload":
            self._reply({"id": "m1", "path": "https://uploads.example/m1.mp4"})
        else:
            self._reply([{"postId": "p1", "integration": "ch1"}])

    def log_message(self, *a):
        pass


def test_postiz_client_flow(tmp_path):
    server = HTTPServer(("127.0.0.1", 0), _FakePostiz)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        f = tmp_path / "c.mp4"
        f.write_bytes(b"\x00" * 100)
        client = Postiz(f"http://127.0.0.1:{server.server_port}", "KEY")
        media = client.upload(str(f))
        date = client.next_slot("ch1")
        ch = channel_settings(
            {"id": "ch1", "settings": {"title": "{title} #shorts", "privacy_level": "SELF_ONLY"},
             "max_lengths": {"title": 10}},
            {"title": "a long clip title"},
        )
        client.create_post([ch], "hello", [media], date, post_type="draft")
    finally:
        server.shutdown()

    calls = _FakePostiz.calls
    assert all(c[2] == "KEY" for c in calls)
    post = json.loads(calls[-1][3])
    assert post["type"] == "draft" and post["date"] == "2026-12-04T15:00:00.000Z"
    assert post["posts"][0]["integration"] == {"id": "ch1"}
    assert post["posts"][0]["settings"]["title"] == "a long cli"
    assert post["posts"][0]["value"][0]["image"][0]["path"].endswith(".mp4")
