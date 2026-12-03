"""Small client for the Postiz public API (/public/v1), the same calls as @postiz/node.

Postiz Cloud: base_url https://api.postiz.com
Self-hosted:  base_url is your backend URL (NEXT_PUBLIC_BACKEND_URL), e.g. https://postiz.example.com/api
API key:      Postiz > Settings > Public API
"""

import json
import logging
import os
import time

import requests

log = logging.getLogger(__name__)


class PostizError(RuntimeError):
    pass


class Postiz:
    def __init__(self, base_url, api_key, timeout=120):
        if not api_key:
            raise PostizError("No Postiz API key. Set POSTIZ_API_KEY or postiz.api_key in the config.")
        self.base = base_url.rstrip("/") + "/public/v1"
        self.session = requests.Session()
        self.session.headers["Authorization"] = api_key
        self.timeout = timeout

    def _call(self, method, path, **kwargs):
        for attempt in range(4):
            res = self.session.request(method, self.base + path, timeout=self.timeout, **kwargs)
            if res.status_code == 429 or res.status_code >= 500:
                wait = 2 ** attempt * 5
                log.warning("Postiz %s %s -> %s, retrying in %ss", method, path, res.status_code, wait)
                time.sleep(wait)
                continue
            break
        if res.status_code >= 400:
            raise PostizError(f"Postiz {method} {path} -> {res.status_code}: {res.text[:500]}")
        return res.json() if res.content else None

    def integrations(self):
        """Connected channels: [{id, name, identifier (provider), picture, disabled, ...}]"""
        return self._call("GET", "/integrations")

    def upload(self, file_path):
        """Uploads a video/image, returns {id, path, ...} to reference in a post."""
        with open(file_path, "rb") as f:
            return self._call(
                "POST", "/upload",
                files={"file": (os.path.basename(file_path), f, "video/mp4")},
            )

    def next_slot(self, integration_id):
        """Next free time on the channel's posting schedule, as an ISO date."""
        return self._call("GET", f"/find-slot/{integration_id}")["date"]

    def create_post(self, channels, content, media, date, post_type="draft", short_link=False, tags=None):
        """Creates one post on several channels.

        channels: [{"id": integration id, "settings": {...provider settings...}}]
        media:    [{"id": ..., "path": ...}] from upload()
        """
        body = {
            "type": post_type,
            "shortLink": short_link,
            "date": date,
            "tags": tags or [],
            "posts": [
                {
                    "integration": {"id": ch["id"]},
                    "value": [{"content": content, "image": media}],
                    "settings": ch.get("settings") or {},
                }
                for ch in channels
            ],
        }
        log.debug("Postiz create_post %s", json.dumps(body)[:1000])
        return self._call("POST", "/posts", json=body)


def _fill(value, fields):
    if isinstance(value, str):
        try:
            return value.format(**fields)
        except (KeyError, IndexError, ValueError):
            return value
    if isinstance(value, list):
        return [_fill(v, fields) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, fields) for k, v in value.items()}
    return value


def channel_settings(channel, fields):
    """Provider settings from the config, with {title} etc. filled in per clip.

    Each provider has its own required settings (TikTok privacy, YouTube title...),
    so they live in the config next to the channel instead of in code.
    """
    settings = _fill(channel.get("settings") or {}, fields)
    for key, limit in (channel.get("max_lengths") or {}).items():
        if isinstance(settings.get(key), str):
            settings[key] = settings[key][: int(limit)]
    return {"id": channel["id"], "settings": settings}
