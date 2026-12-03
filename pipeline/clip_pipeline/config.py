"""Loads the YAML config and fills in defaults.

Values written as ${NAME} are read from the environment, so API keys never have to
live in the config file.
"""

import copy
import os
import re

import yaml

_ENV = re.compile(r"\$\{([A-Z0-9_]+)\}")

LINE_DEFAULTS = {
    # "moments": loudness + YouTube "most replayed" + hype words (gameplay, reactions)
    # "transcript": ClipsAI topic segmentation, ranked by the same signals (talking videos)
    "finder": "moments",
    "clips_per_video": 3,
    "min_duration": 15,
    "max_duration": 45,
    "target_duration": 28,
    # "blur": whole 16:9 frame on a blurred 9:16 background (safe for gameplay)
    # "center": crop the middle of the frame
    # "speaker": ClipsAI face/speaker tracking (needs a HuggingFace token for pyannote)
    "reframe": "blur",
    "captions": True,
    "language": None,
    "hook_text": None,
    "only_permitted_sources": False,
    "max_videos_per_source": 3,
    "max_video_minutes": 90,
    "hashtags": [],
    "post_template": "{title}\n\n{credit}\n\n{hashtags}",
    "hype_words": [],
}

CAPTION_DEFAULTS = {
    "font": "DejaVu Sans",
    "font_size": 84,
    "words_per_line": 3,
    "margin_bottom": 520,
    "highlight_color": "&H0000FFFF&",  # ASS colours are &HAABBGGRR&: this is yellow
}

POSTIZ_DEFAULTS = {
    "base_url": "https://api.postiz.com",
    "api_key": "${POSTIZ_API_KEY}",
    # draft: lands in the Postiz calendar for you to approve; schedule: goes out
    # at the next free slot; now: posts immediately
    "post_type": "draft",
    "short_link": False,
    "channels": [],
}


def _expand(value):
    if isinstance(value, str):
        return _ENV.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, list):
        return [_expand(v) for v in value]
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    return value


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    cfg = _expand(raw)

    cfg["work_dir"] = os.path.abspath(
        os.path.expanduser(cfg.get("work_dir") or "./clip-work")
    )
    cfg["postiz"] = {**POSTIZ_DEFAULTS, **_expand(cfg.get("postiz") or {})}
    cfg["postiz"]["api_key"] = _expand(cfg["postiz"]["api_key"])
    cfg["captions"] = {**CAPTION_DEFAULTS, **(cfg.get("captions") or {})}
    cfg["pyannote_token"] = cfg.get("pyannote_token") or os.environ.get(
        "HUGGINGFACE_TOKEN", ""
    )

    lines = {}
    for name, line in (cfg.get("lines") or {}).items():
        merged = {**copy.deepcopy(LINE_DEFAULTS), **(line or {})}
        merged["name"] = name
        merged["sources"] = [
            s if isinstance(s, dict) else {"url": s} for s in merged.get("sources", [])
        ]
        lines[name] = merged
    if not lines:
        raise ValueError("The config has no content lines under `lines:`")
    cfg["lines"] = lines
    return cfg
