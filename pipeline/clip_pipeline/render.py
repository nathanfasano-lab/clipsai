"""Cuts a moment out of the source, reframes it to 1080x1920 and burns in captions."""

import logging
import os
import shutil
import subprocess
import tempfile

log = logging.getLogger(__name__)

W, H = 1080, 1920

REFRAME_FILTERS = {
    # Full frame in the middle, the same video zoomed and blurred behind it.
    "blur": (
        "[0:v]split=2[bgsrc][fgsrc];"
        f"[bgsrc]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
        "boxblur=luma_radius=30:luma_power=2,eq=brightness=-0.08[bg];"
        f"[fgsrc]scale={W}:-2[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[framed]"
    ),
    # Middle 9:16 slice of the frame.
    "center": (
        f"[0:v]crop='min(iw,ih*9/16)':ih,scale={W}:{H},setsar=1[framed]"
    ),
    # Already reframed by ClipsAI, only scale to the final size.
    "speaker": f"[0:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
    f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1[framed]",
}


def _ass_time(t):
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _ass_escape(text):
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", " ")


def build_ass(words, clip_start, clip_end, style, hook_text=None):
    """Word-by-word captions: a few words at a time, the spoken word highlighted."""
    font, size = style["font"], style["font_size"]
    margin = style["margin_bottom"]
    hl = style["highlight_color"]
    per_line = max(1, int(style["words_per_line"]))

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,7,2,2,60,60,{margin},1
Style: Hook,{font},{int(size * 0.8)},&H00FFFFFF,&H00FFFFFF,&H00000000,&HB4000000,-1,0,0,0,100,100,0,0,3,18,0,8,80,80,260,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    if hook_text:
        events.append(
            f"Dialogue: 1,{_ass_time(0)},{_ass_time(min(4.0, clip_end - clip_start))},Hook,,0,0,0,,"
            f"{_ass_escape(hook_text)}"
        )

    timed = []
    for w in words:
        st, en = w.get("start_time"), w.get("end_time")
        text = (w.get("word") or "").strip()
        if not text or st is None:
            continue
        if en is None or en <= st:
            en = st + 0.25
        if en <= clip_start or st >= clip_end:
            continue
        timed.append((max(st, clip_start) - clip_start, min(en, clip_end) - clip_start, text))

    for i in range(0, len(timed), per_line):
        chunk = timed[i : i + per_line]
        for j, (st, en, _) in enumerate(chunk):
            # Hold the line until the next word starts so captions don't flicker.
            nxt = chunk[j + 1][0] if j + 1 < len(chunk) else (
                timed[i + per_line][0] if i + per_line < len(timed) else en
            )
            show_until = max(en, min(nxt, en + 0.6))
            parts = []
            for k, (_, _, t) in enumerate(chunk):
                t = _ass_escape(t.upper())
                parts.append(f"{{\\c{hl}}}{t}{{\\c&H00FFFFFF&}}" if k == j else t)
            events.append(
                f"Dialogue: 0,{_ass_time(st)},{_ass_time(show_until)},Caption,,0,0,0,,{' '.join(parts)}"
            )
    return header + "\n".join(events) + "\n"


def _run(cmd):
    log.debug("ffmpeg: %s", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr[-1500:]}")


def _filter_path(path):
    # ffmpeg filter arguments need ':' and '\' escaped (Windows drive letters, etc.)
    return path.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


def _cut(src, start, end, out):
    _run([
        "ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-i", src, "-t", f"{end - start:.2f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-c:a", "aac", "-b:a", "192k", out,
    ])


def _speaker_reframe(src_clip, out, pyannote_token):
    """ClipsAI's face and speaker tracking crop, applied to an already cut clip."""
    from clipsai import MediaEditor, VideoFile, resize

    if not pyannote_token:
        raise RuntimeError(
            "reframe: speaker needs a HuggingFace token (HUGGINGFACE_TOKEN) for pyannote"
        )
    crops = resize(video_file_path=src_clip, pyannote_auth_token=pyannote_token, aspect_ratio=(9, 16))
    MediaEditor().resize_video(
        original_video_file=VideoFile(src_clip),
        resized_video_file_path=out,
        width=crops.crop_width,
        height=crops.crop_height,
        segments=[s.to_dict() for s in crops.segments],
    )


def render_clip(src, start, end, out_path, line, caption_style, words, pyannote_token=None):
    """Writes a finished 1080x1920 MP4 for source seconds [start, end] to out_path."""
    mode = line["reframe"]
    if mode not in REFRAME_FILTERS:
        raise ValueError(f"Unknown reframe mode {mode!r}, use blur, center or speaker")

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="clip-")
    try:
        input_args = ["-ss", f"{start:.2f}", "-i", src, "-t", f"{end - start:.2f}"]
        if mode == "speaker":
            cut = os.path.join(tmp, "cut.mp4")
            framed = os.path.join(tmp, "framed.mp4")
            _cut(src, start, end, cut)
            _speaker_reframe(cut, framed, pyannote_token)
            input_args = ["-i", framed]

        graph = REFRAME_FILTERS[mode]
        last = "framed"
        if line.get("captions", True) and (words or line.get("hook_text")):
            ass_path = os.path.join(tmp, "captions.ass")
            with open(ass_path, "w", encoding="utf-8") as f:
                f.write(build_ass(words or [], start, end, caption_style, line.get("hook_text")))
            graph += f";[framed]ass='{_filter_path(ass_path)}'[captioned]"
            last = "captioned"

        _run([
            "ffmpeg", "-y", "-v", "error", *input_args,
            "-filter_complex", graph, "-map", f"[{last}]", "-map", "0:a?",
            "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
            "-r", "30", "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
            "-movflags", "+faststart", out_path,
        ])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out_path
