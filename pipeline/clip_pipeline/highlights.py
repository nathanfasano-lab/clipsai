"""Picks the strongest moments of a long video.

Every half second of the video gets a score built from three signals:

* YouTube's "most replayed" heatmap, when yt-dlp found one. This is the closest
  thing to "what viewers thought was the best part".
* Loudness spikes against the local baseline: laughing, screaming, explosions.
* Hype words in the transcript ("no way", "bro", "what", laughter...).

"moments" mode builds a clip around each peak of that score and snaps the edges to
sentence boundaries. "transcript" mode lets ClipsAI split the video into
self-contained topics (best for people explaining something) and ranks those
topics by the same score.
"""

import logging
import re
import subprocess

import numpy as np

log = logging.getLogger(__name__)

HOP = 0.5  # seconds per score bin

DEFAULT_HYPE_WORDS = [
    "no way", "bro", "what", "oh my god", "omg", "wtf", "insane", "crazy", "bruh",
    "dude", "yo", "let's go", "lets go", "hell", "dead", "dying", "lmao", "lol",
    "haha", "hahaha", "wait", "look at", "watch this", "holy", "oh no",
]


def loudness_curve(video_path, hop=HOP, sample_rate=8000):
    """RMS loudness in dB for every `hop` seconds of the audio track."""
    cmd = [
        "ffmpeg", "-v", "error", "-i", video_path, "-vn", "-ac", "1",
        "-ar", str(sample_rate), "-f", "s16le", "-",
    ]
    raw = subprocess.run(cmd, check=True, capture_output=True).stdout
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    n = int(sample_rate * hop)
    bins = len(samples) // n
    if bins == 0:
        return np.zeros(0)
    frames = samples[: bins * n].reshape(bins, n)
    rms = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-10)
    return 20 * np.log10(rms)


def heatmap_curve(info, n_bins, hop=HOP):
    """yt-dlp's `heatmap` (most replayed) resampled onto the score bins, 0..1."""
    heat = info.get("heatmap") or []
    curve = np.zeros(n_bins)
    if not heat:
        return curve
    for point in heat:
        a = int(point["start_time"] / hop)
        b = max(a + 1, int(point["end_time"] / hop))
        curve[a:b] = point.get("value", 0)
    peak = curve.max()
    return curve / peak if peak > 0 else curve


def hype_curve(words, n_bins, hype_words, hop=HOP):
    """Count of hype words / laughter per bin, from the transcript's word timings."""
    curve = np.zeros(n_bins)
    if not words:
        return curve
    phrases = [p.lower() for p in hype_words]
    singles = {p for p in phrases if " " not in p}
    multis = [p for p in phrases if " " in p]
    tokens = [(_clean(w["word"]), w) for w in words if w.get("start_time") is not None]
    for i, (tok, w) in enumerate(tokens):
        hit = tok in singles or re.fullmatch(r"(ha){2,}h?|a?ha+", tok or "") is not None
        if not hit and multis:
            pair = tok + " " + (tokens[i + 1][0] if i + 1 < len(tokens) else "")
            hit = any(pair.startswith(m) for m in multis)
        if hit:
            b = int(w["start_time"] / hop)
            if b < n_bins:
                curve[b] += 1
    return curve


def _clean(word):
    return re.sub(r"[^a-z0-9' ]", "", (word or "").lower()).strip()


def _zscore_local(x, window_bins):
    """How far each bin sits above its surrounding minute or so, in std devs."""
    if len(x) == 0:
        return x
    kernel = np.ones(window_bins) / window_bins
    mean = np.convolve(x, kernel, mode="same")
    sq = np.convolve(x ** 2, kernel, mode="same")
    std = np.sqrt(np.maximum(sq - mean ** 2, 1e-6))
    return (x - mean) / std


def _smooth(x, bins):
    if len(x) == 0 or bins <= 1:
        return x
    return np.convolve(x, np.ones(bins) / bins, mode="same")


def score_video(video_path, info, words, hype_words=None, hop=HOP):
    """Returns one combined score per bin, plus the individual curves for logging."""
    loud = loudness_curve(video_path, hop)
    n = len(loud)
    loud_z = np.clip(_zscore_local(loud, int(60 / hop)), 0, 4) / 4
    heat = heatmap_curve(info, n, hop)
    hype = hype_curve(words, n, (hype_words or []) + DEFAULT_HYPE_WORDS, hop)
    hype = np.clip(_smooth(hype, int(4 / hop)) * int(4 / hop), 0, 3) / 3

    has_heat = heat.max() > 0
    if has_heat:
        score = 0.5 * heat + 0.3 * _smooth(loud_z, int(3 / hop)) + 0.2 * hype
    else:
        score = 0.6 * _smooth(loud_z, int(3 / hop)) + 0.4 * hype
    # Skip the intro and the outro/sponsor slots most creators put there.
    edge = int(min(20, n * hop * 0.05) / hop)
    score[:edge] *= 0.3
    score[max(0, n - edge):] *= 0.3
    return score, {"loudness": loud_z, "heatmap": heat, "hype": hype, "has_heatmap": has_heat}


def _sentence_bounds(sentences):
    starts = sorted(s["start_time"] for s in sentences if s.get("start_time") is not None)
    ends = sorted(s["end_time"] for s in sentences if s.get("end_time") is not None)
    return starts, ends


def _snap(start, end, starts, ends, min_d, max_d, total):
    """Move clip edges to the nearest sentence start/end so nobody gets cut mid-word."""
    if starts:
        before = [s for s in starts if start - 4 <= s <= start + 1]
        if before:
            start = before[0] if start - before[0] < 4 else before[-1]
    if ends:
        after = [e for e in ends if end - 1 <= e <= end + 5 and e - start <= max_d]
        if after:
            end = after[0]
    start = max(0.0, start)
    end = min(total, end)
    if end - start < min_d:
        end = min(total, start + min_d)
    if end - start > max_d:
        end = start + max_d
    return round(start, 2), round(end, 2)


def find_moments(score, sentences, line, total_duration, hop=HOP):
    """Peak-picking: the best bins, each grown into a clip, no overlaps."""
    count = line["clips_per_video"]
    target = line["target_duration"]
    min_d, max_d = line["min_duration"], line["max_duration"]
    starts, ends = _sentence_bounds(sentences)

    order = np.argsort(score)[::-1]
    taken = []
    for b in order:
        if len(taken) >= count:
            break
        if score[b] <= 0:
            break
        peak_t = b * hop
        # The payoff usually lands at the peak, so most of the clip is the build-up.
        start = peak_t - target * 0.65
        end = start + target
        if start < 0:
            start, end = 0, target
        start, end = _snap(start, end, starts, ends, min_d, max_d, total_duration)
        if end - start < min_d:
            continue
        if any(not (end <= t["start"] or start >= t["end"]) for t in taken):
            continue
        a, z = int(start / hop), int(end / hop)
        taken.append(
            {"start": start, "end": end, "score": float(np.mean(score[a:z])), "peak": round(peak_t, 1)}
        )
    return sorted(taken, key=lambda c: -c["score"])


def find_topics(transcription, score, line, device=None, hop=HOP):
    """ClipsAI topic clips, filtered to the length limits and ranked by score."""
    from clipsai import ClipFinder

    finder = ClipFinder(
        device=device,
        min_clip_duration=line["min_duration"],
        max_clip_duration=line["max_duration"],
    )
    clips = finder.find_clips(transcription=transcription)
    ranked = []
    for c in clips:
        d = c.end_time - c.start_time
        if d < line["min_duration"] or d > line["max_duration"]:
            continue
        a, z = int(c.start_time / hop), max(int(c.start_time / hop) + 1, int(c.end_time / hop))
        ranked.append(
            {
                "start": round(c.start_time, 2),
                "end": round(c.end_time, 2),
                "score": float(np.mean(score[a:z])) if len(score) else 0.0,
                "peak": None,
            }
        )
    ranked.sort(key=lambda c: -c["score"])
    picked = []
    for c in ranked:
        if len(picked) >= line["clips_per_video"]:
            break
        if any(not (c["end"] <= p["start"] or c["start"] >= p["end"]) for p in picked):
            continue
        picked.append(c)
    return picked
