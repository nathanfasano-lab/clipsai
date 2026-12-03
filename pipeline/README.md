# Clip pipeline

Turns long YouTube videos into captioned 9:16 clips and sends them to Postiz.

```
sources (channels, playlists, searches)
   │  yt-dlp: list new videos, download MP4 + metadata (incl. "most replayed" heatmap)
   ▼
ClipsAI / WhisperX: word-level transcript
   ▼
pick moments
   • moments mode: heatmap + loudness spikes + hype words → peaks → clips snapped to sentences
   • transcript mode: ClipsAI topic segments, ranked by the same score
   ▼
render 1080x1920: blur / center / speaker (ClipsAI face tracking) + word-by-word captions
   ▼
Postiz public API: upload → next free slot → post (draft by default) on each channel
```

Content lines live in `config.yaml`. Two are set up in `config.example.yaml`:

| line | finder | reframe | good for |
|---|---|---|---|
| `gta6` | moments | blur | gameplay, reactions, compilations |
| `clipping_tips` | transcript | center (or speaker) | people talking through how to clip |

Add another line by copying one of them and changing its `sources`.

## Setup (on the machine that will run it)

Python 3.10–3.12 is the safest choice for WhisperX and torch, ffmpeg with libass, and libmagic. A GPU (CUDA) makes transcription about 10x faster but isn't required.

```bash
git clone https://github.com/nathanfasano-lab/clipsai && cd clipsai
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e .                                       # ClipsAI from this repo
pip install "whisperx @ git+https://github.com/m-bain/whisperx.git"
pip install -e ../yt-dlp                               # your yt-dlp fork (or: pip install yt-dlp)
pip install -r pipeline/requirements.txt

cd pipeline
cp config.example.yaml config.yaml
export POSTIZ_API_KEY=...        # Postiz > Settings > Public API
```

Then:

```bash
python -m clip_pipeline channels                    # get your channel ids, paste them into config.yaml
python -m clip_pipeline file ~/some-video.mp4 --line gta6   # try it on one local video first
python -m clip_pipeline run --no-post               # download + render everything, don't post
python -m clip_pipeline status                      # see scores and files
python -m clip_pipeline post --limit 3              # send the best 3 pending clips to Postiz
python -m clip_pipeline run                         # the whole thing
```

Finished clips are in `clip-work/clips/<line>/`. `state.json` there remembers what was already
downloaded and posted, so `run` can go on a schedule without duplicates:

```bash
# cron, every 6 hours
0 */6 * * * cd /path/to/clipsai/pipeline && .venv/bin/python -m clip_pipeline run >> run.log 2>&1
```

## Postiz

* Postiz Cloud: `base_url: https://api.postiz.com`.
* Self-hosted: `base_url` is the backend URL (`NEXT_PUBLIC_BACKEND_URL`, often `https://your-host/api`).
* `post_type: draft` puts every clip on the Postiz calendar for you to approve. Switch to `schedule`
  once you trust the picks; clips then go out in the channel's next free time slot (set the slots
  in Postiz under the channel's preferences).
* Each channel's `settings` are passed to Postiz as-is. The required ones per platform are already
  in the example (TikTok privacy/duet/stitch, YouTube title/visibility, Instagram post type, X reply
  setting). `{title}`, `{source_title}`, `{uploader}`, `{hashtags}` are filled in per clip.

## Where to run it

It has to run somewhere that stays on: your own computer (left on while it runs), a home server,
or a cloud VM. A GPU VM is fastest for WhisperX; a CPU-only VM works for a handful of videos a day
with `small` Whisper models. YouTube often blocks downloads from data-centre IPs, so on a VM you may
need `cookies_file` (exported from a browser where you're signed in) or to run it at home.

## Rights and platform rules (read this)

These are other people's videos. Before posting clips of them:

* **Get permission.** Many creators run clipping programs (they pay or allow clippers, often through
  Whop/Discord campaigns) or say yes when asked. Prefer those sources, note it in the source's
  `permission:` field, and set `only_permitted_sources: true` so the pipeline skips everything else.
  Searches like `ytsearch10:...` pull random uploaders and are only a starting point.
* **Copyright claims are per platform.** Unlicensed reuploads can get Content ID claims, takedowns
  and strikes, and the creator can file them on TikTok/Instagram/X too.
* **Reused/unoriginal content rules.** YouTube doesn't monetize channels that mainly repost others'
  content without meaningful changes, and has been reducing reach for reposted Shorts; TikTok also
  limits unoriginal reposts. Captions and a credit help, but your own commentary, hooks, edits or
  compilation with context are what make a clip channel "transformative".
* **Always credit the creator** (`credit_template`), ideally with their @handle per platform.
* GTA VI footage itself belongs to Rockstar; they generally tolerate gameplay videos, but that's
  their call, not a licence.
