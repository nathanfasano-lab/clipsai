"""Remembers which videos were processed and which clips were posted, so the pipeline
can run on a schedule (cron, Task Scheduler) without making duplicates."""

import json
import os
import time


class State:
    def __init__(self, work_dir):
        self.path = os.path.join(work_dir, "state.json")
        os.makedirs(work_dir, exist_ok=True)
        self.data = {"videos": {}, "clips": {}}
        if os.path.exists(self.path):
            with open(self.path, "r", encoding="utf-8") as f:
                self.data.update(json.load(f))

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self.path)

    def video_done(self, video_id):
        return video_id in self.data["videos"]

    def mark_video(self, video_id, line, title, clips):
        self.data["videos"][video_id] = {
            "line": line, "title": title, "clips": clips, "at": int(time.time())
        }
        self.save()

    def add_clip(self, clip_id, record):
        self.data["clips"][clip_id] = {**record, "posted": None}
        self.save()

    def mark_posted(self, clip_id, result):
        self.data["clips"][clip_id]["posted"] = {"at": int(time.time()), "result": result}
        self.save()

    def pending(self, line=None):
        return [
            (cid, c) for cid, c in self.data["clips"].items()
            if not c.get("posted") and (line is None or c.get("line") == line)
        ]
