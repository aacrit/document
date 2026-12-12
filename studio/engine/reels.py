"""Muted reel tracks (founder ruling 2026-12-12, relayed by the CoS: "Yes, add muted reel tracks").

Every archival clip the film plays muted (``sound.mode: mute``) gets its reel's own sound as a file of its own, cut to
exactly what its picture plate holds: from the plate's first frame (its head handle) to its last (its tail handle), so
the sound file's sample k * 48000 / fps is the reel at the plate's frame k. loom places it on a DISABLED track, item
for item under its picture with the same source range, and links the two: nothing changes in the mix unless the
founder enables it in Resolve, and a trim of the picture finds the sound beside it in sync.

The reels are written after the layers (they read the plates' own source mapping from layers.json) under
``<route>/stems/reels/`` and listed in stems.json under ``reels``, outside the mix: never in the stems' sum, never in
``finish``'s programme. ``finish`` treats an enabled reel item as a declared founder edit (``enabled_spans``).
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from studio.engine import render as R
from studio.engine.journal import Journal, sha256_file

REEL_DIR = "reels"


def muted_clips(plan: dict) -> dict[str, dict]:
    """The shots that play an archival clip muted and whose reel has sound: {shot id: shot}."""
    out = {}
    for s in plan["shots"]:
        if s.get("kind") != "archive_video" or (s.get("sound") or {}).get("mode", "own") != "mute":
            continue
        probe = ((s.get("_video") or {}).get("probe") or {})
        if probe.get("has_audio") is False or not ((s.get("_item") or {}).get("_path")):
            continue
        out[s["id"]] = s
    return out


def reel_records(plan: dict, layers: dict) -> list[dict]:
    """Each muted clip's reel file as its plate holds it: {shot, plate, file, reel, from_s, frames, fps, plate_in,
    record_frames}. Pure."""
    shots = muted_clips(plan)
    used: set[str] = set()
    out = []
    for p in layers.get("plates") or []:
        s = shots.get(p.get("shot"))
        src = p.get("source") or {}
        if s is None or "plate_frame_0_s" not in src:
            continue
        name = R.stem_file_name(f"reel-{p['shot']}", used)
        out.append({"shot": p["shot"], "plate": p["file"], "file": f"{REEL_DIR}/{name}.wav",
                    "reel": str(s["_item"]["_path"]), "from_s": float(src["plate_frame_0_s"]),
                    "frames": int(p["frames"]), "fps": float(p.get("fps") or R.fps_of(plan)),
                    "plate_in": int(p["plate_in"]), "record_frames": int(p["record_frames"])})
    return out


def write(run_dir: Path, plan: dict, journal: Journal, *, gain_db: float = 0.0, reel_audio=None) -> list[dict]:
    """Write every muted clip's reel file under run_dir/stems/reels and list them in stems.json (``reels``). The
    level is the programme's own post gain (``gain_db``), so an enabled reel sits near the mix it joins. Returns the
    records."""
    import soundfile as sf
    reel_audio = reel_audio or R.reel_audio
    stems_dir = run_dir / "stems"
    sj_path = stems_dir / "stems.json"
    layers = json.loads((run_dir / "layers" / "layers.json").read_text(encoding="utf-8"))
    recs = reel_records(plan, layers)
    (stems_dir / REEL_DIR).mkdir(parents=True, exist_ok=True)
    sr = R.AUDIO_RATE
    g = np.float32(10 ** (gain_db / 20))
    for r in recs:
        n = int(round(r["frames"] * sr / r["fps"]))
        x = reel_audio(r["reel"], max(0.0, r["from_s"]), r["from_s"] + n / sr, channels=2)
        lead = int(round(max(0.0, -r["from_s"]) * sr))          # a plate that starts before the reel: silence first
        y = np.zeros((n, 2), np.float32)
        k = max(0, min(len(x), n - lead))
        y[lead:lead + k] = x[:k] * g
        p = stems_dir / r["file"]
        sf.write(str(p), y, sr, subtype="PCM_24")
        r.update(samples=n, gain_db=round(gain_db, 4), sha256=sha256_file(p), enabled=False,
                 placed="a disabled track, linked to its picture, the plate's own source range")
        journal.artifact("assembly", p, unit="stems", role=f"stems/{r['file']}")
    sj = json.loads(sj_path.read_text(encoding="utf-8"))
    sj["reels"] = [{k: v for k, v in r.items() if k != "reel"} for r in recs]
    sj["reels_note"] = ("muted clips' own sound (founder 2026-12-12): never in the mix or its sum; placed disabled; an "
                        "enabled one is a declared founder edit at finish")
    for r in recs:
        sj.setdefault("files", {})[r["file"]] = r["sha256"]
    sj_path.write_text(json.dumps(sj, indent=1), encoding="utf-8")
    journal.decision("assembly", f"{len(recs)} muted clips' reel sound written beside the stems (placed disabled)",
                     "founder ruling 2026-12-12: muted reel tracks", unit="stems",
                     evidence={"reels": [r["shot"] for r in recs]})
    return recs


def enabled_spans(edits: dict | None, sj: dict) -> list[dict]:
    """The reel items the founder enabled (deliver's timeline: an audio item on a reel file whose item and track are
    enabled), as declared edit spans (frames from the timeline's start, half-open)."""
    reels = {Path(r["file"]).name.lower(): r for r in sj.get("reels") or []}
    tracks = {(t.get("kind"), t.get("index")): t for t in ((edits or {}).get("timeline") or {}).get("tracks") or []}
    out = []
    for it in ((edits or {}).get("timeline") or {}).get("audio") or []:
        r = reels.get(Path(str(it.get("file") or "")).name.lower())
        if r is None or it.get("enabled") is False:
            continue
        if (tracks.get(("audio", it.get("track"))) or {}).get("enabled") is False:
            continue
        out.append({"start_frame": int(it["record_in"]), "end_frame": int(it["record_in"]) + int(it["duration"]),
                    "what": f"the founder enabled {r['shot']}'s reel sound", "shot": r["shot"]})
    return out
