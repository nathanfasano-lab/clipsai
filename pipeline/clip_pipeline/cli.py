"""Command line entry point: `python -m clip_pipeline <command> --config config.yaml`."""

import argparse
import json
import logging
import os

from .config import load_config
from .download import load_info
from .postiz import Postiz
from .run import post_pending, process_video, run_line
from .state import State


def main(argv=None):
    p = argparse.ArgumentParser(prog="clip_pipeline", description=__doc__)
    p.add_argument("--config", default="config.yaml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="download new videos, make clips, send them to Postiz")
    r.add_argument("--line", action="append", help="content line(s) to run, default all")
    r.add_argument("--no-post", action="store_true", help="only render clips, post later")

    f = sub.add_parser("file", help="make clips from a video you already have")
    f.add_argument("video")
    f.add_argument("--line", required=True)
    f.add_argument("--post", action="store_true")

    pp = sub.add_parser("post", help="send rendered clips that are not posted yet")
    pp.add_argument("--line", action="append")
    pp.add_argument("--limit", type=int)

    sub.add_parser("channels", help="list the Postiz channels and their ids")
    sub.add_parser("status", help="show rendered and posted clips")

    args = p.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cfg = load_config(args.config)
    state = State(cfg["work_dir"])

    if args.cmd == "run":
        for name in args.line or list(cfg["lines"]):
            run_line(cfg, name, state, post=not args.no_post)
    elif args.cmd == "file":
        video = os.path.abspath(args.video)
        line = cfg["lines"][args.line]
        clips = process_video(cfg, line, video, load_info(video), state)
        print("\n".join(state.data["clips"][c]["file"] for c in clips))
        if args.post:
            post_pending(cfg, state, [args.line])
    elif args.cmd == "post":
        n = post_pending(cfg, state, args.line or list(cfg["lines"]), args.limit)
        print(f"posted {n} clip(s)")
    elif args.cmd == "channels":
        client = Postiz(cfg["postiz"]["base_url"], cfg["postiz"]["api_key"])
        for ch in client.integrations():
            print(f"{ch.get('id')}  {ch.get('identifier'):<20} {ch.get('name')}"
                  + ("  (disabled)" if ch.get("disabled") else ""))
    elif args.cmd == "status":
        clips = state.data["clips"]
        posted = sum(1 for c in clips.values() if c.get("posted"))
        print(json.dumps({"videos": len(state.data["videos"]), "clips": len(clips), "posted": posted}))
        for cid, c in clips.items():
            print(f"{'posted ' if c.get('posted') else 'pending'}  {c['score']:.2f}  {cid}  {c['file']}")
