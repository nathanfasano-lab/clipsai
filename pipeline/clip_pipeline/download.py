"""Finds and downloads source videos with yt-dlp.

A source can be a single video, a playlist, a channel (e.g. its /videos tab) or a
search such as "ytsearch15:GTA 6 funny moments". yt-dlp's download archive makes
sure a video is only fetched once.
"""

import json
import logging
import os

log = logging.getLogger(__name__)


def _yt_dlp():
    try:
        import yt_dlp
    except ImportError as e:  # pragma: no cover - depends on the machine
        raise SystemExit(
            "yt-dlp is not installed. Run `pip install -e path/to/yt-dlp` "
            "(Nathan's fork) or `pip install yt-dlp`."
        ) from e
    return yt_dlp


def list_videos(source_url, limit, max_minutes):
    """Returns [{id, url, title}] for the newest videos of a source, without downloading."""
    yt_dlp = _yt_dlp()
    opts = {
        "quiet": True,
        "extract_flat": "in_playlist",
        "playlistend": max(limit * 3, limit),
        "skip_download": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(source_url, download=False)

    entries = info.get("entries") if info.get("_type") in ("playlist", "multi_video") else [info]
    videos = []
    for entry in entries or []:
        if not entry:
            continue
        duration = entry.get("duration")
        if duration and duration > max_minutes * 60:
            log.info("skip %s: %.0f min is longer than max_video_minutes", entry.get("id"), duration / 60)
            continue
        if entry.get("live_status") in ("is_live", "is_upcoming"):
            continue
        url = entry.get("webpage_url") or entry.get("url")
        if not url:
            continue
        videos.append({"id": entry.get("id"), "url": url, "title": entry.get("title") or ""})
        if len(videos) >= limit:
            break
    return videos


def download(video_url, out_dir, cookies_file=None):
    """Downloads one video as MP4 (max 1080p) and returns (video_path, info_dict).

    info_dict is yt-dlp's full metadata, which includes the YouTube "most replayed"
    heatmap when YouTube shows one for the video.
    """
    yt_dlp = _yt_dlp()
    os.makedirs(out_dir, exist_ok=True)
    opts = {
        "quiet": True,
        "no_warnings": True,
        "format": "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/bv*[height<=1080]+ba/b",
        "merge_output_format": "mp4",
        "outtmpl": os.path.join(out_dir, "%(id)s.%(ext)s"),
        "writeinfojson": True,
        "noplaylist": True,
        "retries": 5,
    }
    if cookies_file:
        opts["cookiefile"] = cookies_file
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(video_url, download=True)
        path = ydl.prepare_filename(info)
    if not path.endswith(".mp4"):
        path = os.path.splitext(path)[0] + ".mp4"
    return path, info


def load_info(video_path):
    """Reads the .info.json next to a downloaded video, if there is one."""
    candidate = os.path.splitext(video_path)[0] + ".info.json"
    if os.path.exists(candidate):
        with open(candidate, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}
