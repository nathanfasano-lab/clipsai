"""The pipeline: sources -> download -> transcribe -> pick moments -> render -> Postiz."""

import json
import logging
import os
import re

from . import download as dl
from . import highlights, render
from .postiz import Postiz, channel_settings
from .state import State

log = logging.getLogger(__name__)


def _transcribe(video_path, cache_dir, language=None):
    """ClipsAI (WhisperX) transcription, cached as JSON next to the video."""
    from clipsai import Transcriber, Transcription
    from clipsai.filesys.json_file import JSONFile

    cache = os.path.join(
        cache_dir, os.path.splitext(os.path.basename(video_path))[0] + ".transcription.json"
    )
    if os.path.exists(cache):
        transcription = Transcription(JSONFile(cache))
    else:
        transcription = Transcriber().transcribe(audio_file_path=video_path, iso6391_lang_code=language)
        transcription.store_as_json_file(cache)
    words = [
        {"word": w["word"], "start_time": w["start_time"], "end_time": w["end_time"]}
        for w in transcription.get_word_info()
    ]
    sentences = [
        {"sentence": s["sentence"], "start_time": s["start_time"], "end_time": s["end_time"]}
        for s in transcription.get_sentence_info()
    ]
    return transcription, words, sentences


def _duration(video_path):
    import subprocess

    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video_path],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    return float(out)


def _clip_text(sentences, start, end, limit=90):
    text = " ".join(
        s["sentence"].strip() for s in sentences
        if s.get("start_time") is not None and start - 0.5 <= s["start_time"] < end
    )
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit].rsplit(" ", 1)[0] + "…" if len(text) > limit else text


def process_video(cfg, line, video_path, info, state):
    """Finds and renders the clips of one downloaded video. Returns the clip ids."""
    work = cfg["work_dir"]
    video_id = info.get("id") or os.path.splitext(os.path.basename(video_path))[0]
    need_words = line["captions"] or line["finder"] == "transcript"
    transcription, words, sentences = None, [], []
    if need_words:
        transcription, words, sentences = _transcribe(
            video_path, os.path.dirname(video_path), line.get("language")
        )
    total = _duration(video_path)

    score, parts = highlights.score_video(video_path, info, words, line.get("hype_words"))
    log.info(
        "%s: scored %.0fs of video (%s heatmap)", video_id, total,
        "with" if parts["has_heatmap"] else "no",
    )
    if line["finder"] == "transcript":
        moments = highlights.find_topics(transcription, score, line)
    else:
        moments = highlights.find_moments(score, sentences, line, total)

    title = info.get("title") or video_id
    uploader = info.get("uploader") or info.get("channel") or ""
    page = info.get("webpage_url") or ""
    clip_ids = []
    for n, m in enumerate(moments, 1):
        clip_id = f"{line['name']}-{video_id}-{int(m['start'])}"
        out = os.path.join(work, "clips", line["name"], f"{clip_id}.mp4")
        log.info("rendering %s [%.1fs-%.1fs] score %.2f", clip_id, m["start"], m["end"], m["score"])
        render.render_clip(
            video_path, m["start"], m["end"], out, line, cfg["captions"], words, cfg.get("pyannote_token")
        )
        state.add_clip(
            clip_id,
            {
                "line": line["name"],
                "file": out,
                "start": m["start"],
                "end": m["end"],
                "score": round(m["score"], 3),
                "part": n,
                "source_id": video_id,
                "source_title": title,
                "source_url": page + (f"&t={int(m['start'])}s" if "youtube.com/watch" in page else ""),
                "uploader": uploader,
                "clip_text": _clip_text(sentences, m["start"], m["end"]),
            },
        )
        clip_ids.append(clip_id)
    state.mark_video(video_id, line["name"], title, clip_ids)
    return clip_ids


def _post_fields(line, clip):
    tags = " ".join(h if h.startswith("#") else f"#{h}" for h in line.get("hashtags", []))
    fields = {
        "title": clip.get("clip_text") or clip["source_title"],
        "source_title": clip["source_title"],
        "clip_text": clip.get("clip_text", ""),
        "uploader": clip["uploader"],
        "source_url": clip["source_url"],
        "part": clip["part"],
        "hashtags": tags,
    }
    credit_tpl = line.get("credit_template", "🎥 {uploader}")
    fields["credit"] = credit_tpl.format(**fields) if clip["uploader"] else ""
    title_tpl = line.get("title_template")
    if title_tpl:
        fields["title"] = title_tpl.format(**fields)
    return fields


def post_clip(cfg, line, clip_id, clip, client, state):
    pcfg = cfg["postiz"]
    channels = [c for c in pcfg["channels"] if line["name"] in (c.get("lines") or [line["name"]])]
    if not channels:
        log.warning("no Postiz channels for line %s, leaving %s unposted", line["name"], clip_id)
        return None
    fields = _post_fields(line, clip)
    content = re.sub(r"\n{3,}", "\n\n", line["post_template"].format(**fields)).strip()
    media = client.upload(clip["file"])
    date = client.next_slot(channels[0]["id"])
    result = client.create_post(
        [channel_settings(c, fields) for c in channels],
        content,
        [{"id": media["id"], "path": media["path"]}],
        date,
        post_type=pcfg["post_type"],
        short_link=pcfg["short_link"],
    )
    state.mark_posted(clip_id, {"date": date, "response": result})
    log.info("posted %s to %d channel(s) as %s for %s", clip_id, len(channels), pcfg["post_type"], date)
    return result


def post_pending(cfg, state, line_names, limit=None):
    client = Postiz(cfg["postiz"]["base_url"], cfg["postiz"]["api_key"])
    posted = 0
    for name in line_names:
        line = cfg["lines"][name]
        pending = sorted(state.pending(name), key=lambda kv: -kv[1].get("score", 0))
        cap = limit if limit is not None else line.get("max_posts_per_run")
        for clip_id, clip in pending[: cap or None]:
            if not os.path.exists(clip["file"]):
                log.warning("missing file for %s, skipping", clip_id)
                continue
            post_clip(cfg, line, clip_id, clip, client, state)
            posted += 1
    return posted


def run_line(cfg, line_name, state, post=True):
    line = cfg["lines"][line_name]
    downloads = os.path.join(cfg["work_dir"], "downloads")
    for source in line["sources"]:
        if line["only_permitted_sources"] and not source.get("permission"):
            log.info("skip %s: no `permission` noted for it", source["url"])
            continue
        try:
            videos = dl.list_videos(
                source["url"], source.get("max_videos", line["max_videos_per_source"]), line["max_video_minutes"]
            )
        except Exception as e:  # one bad source shouldn't stop the run
            log.error("could not list %s: %s", source["url"], e)
            continue
        for v in videos:
            if v["id"] and state.video_done(v["id"]):
                continue
            path = None
            try:
                path, info = dl.download(v["url"], downloads, cfg.get("cookies_file"))
                process_video(cfg, line, path, info, state)
            except Exception as e:
                log.exception("failed on %s: %s", v["url"], e)
            finally:
                if path and not cfg.get("keep_downloads") and os.path.exists(path):
                    os.remove(path)
    if post:
        post_pending(cfg, state, [line_name])
