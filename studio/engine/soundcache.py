"""Surgical first, for sound (CoS 2026-12-12, after NFA's sound stage pushed C: under its floor twice).

A Resolve route run (``--no-master --stems``) whose sound inputs have not changed reuses the stems it already wrote and
skips the whole sound stage: the mix, its pre-flight lints (they judged these same inputs), the loudness pass and the
stems. A picture-only change (the camera, the text, the footer) then costs no sound at all.

The key (``sound_key``) is everything the sound stage reads: the plan's sound fields (lines, cues, voices, silences,
the bed contract, the waivers, the timing of every shot and its sound), every audio file the film folder and the
takes cache hold (path, size, modified time), and the source of the code that mixes. After a run writes the stems,
``save`` keeps the key beside them (``stems/sound.json``) with what the rest of the run needs from the sound stage:
``placed`` (the cards' filled numbers, the hold lints, the voice shares) and ``loud`` (the loudness lints, the reels'
gain). ``reuse`` hands those back when the key and the stems still match.

A route rendered before this existed has no key. ``adopt`` (``render --adopt-sound``, an explicit choice) takes its
stems as they are, once they fit this plan exactly (the length to the frame; every line at the start the plan gives
it) and its own run's journal still holds ``placed`` and ``loud``; the adoption is journaled.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
from pathlib import Path

SOUND_CACHE = "sound.json"
SOUND_CACHE_V = 1
AUDIO_EXT = (".wav", ".flac", ".mp3", ".m4a", ".aiff", ".aif", ".ogg", ".opus")
PLAN_SOUND_KEYS = ("lines", "cues", "speakers", "narrator_voice", "silences", "sound_contract", "silences_declared",
                   "archival_lows", "phone_check_waiver", "score_waivers", "read_kinds", "human_timing", "human_session",
                   "narrator_eq", "narrator_eq_declared", "reader_eq", "reader_eq_declared", "reader_eq_table",
                   "reader_voices", "title_audio", "frames", "fps_rate", "duration_s")
SHOT_SOUND_KEYS = ("id", "kind", "f0", "f1", "asset", "in_s", "out_s", "sound", "fade_out_s", "fade_in_s",
                   "transition_in", "dur_s")


def _code() -> str:
    from studio.engine import bed, render as R, resolvestems, score, stereo
    parts = [inspect.getsource(m) for m in (bed, resolvestems, score, stereo)]
    for fn in ("build_mix", "loudnorm", "segment_audio", "sound_lints", "score_lints", "stereo_lints", "stems_post_gain",
               "reel_audio", "voice_lines"):
        f = getattr(R, fn, None)
        if f is not None:
            parts.append(inspect.getsource(f))
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def _on_d(p) -> bool:
    return str(p).replace("/", "\\")[:2].upper() == "D:"


def _files(roots: list) -> list[tuple[str, int, int]]:
    """Every audio file under ``roots`` (path, size, mtime). Never a link (a junction or symlink can point at the
    failing D: drive, which is never read: founder 2026-12-05), never an empty root (Path("") is the working folder),
    never a root on D:."""
    out = []
    for root in roots:
        if not root or not str(root).strip() or _on_d(root) or not Path(root).is_dir():
            continue
        for dp, dirs, fs in os.walk(root, followlinks=False):
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(dp, d))
                       and not _is_junction(os.path.join(dp, d))]
            for f in fs:
                if not f.lower().endswith(AUDIO_EXT):
                    continue
                p = os.path.join(dp, f)
                try:
                    st = os.lstat(p)                  # the link itself, never its target
                except OSError:
                    continue
                if os.path.islink(p):
                    out.append((Path(p).as_posix().lower(), -1, 0))
                    continue
                out.append((Path(p).as_posix().lower(), st.st_size, int(st.st_mtime)))
    return sorted(out)


def _is_junction(p: str) -> bool:
    try:
        return bool(getattr(os.path, "isjunction", lambda _: False)(p))
    except OSError:
        return True


def plan_audio(plan: dict, film: Path) -> list[tuple[str, int, int]]:
    """Every audio file the plan's sound fields name (a take, a cue, a title's sound), wherever it lives: resolved
    against the film folder, never followed onto D: or through a link."""
    names: set[str] = set()

    def walk(o):
        if isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v)
        elif isinstance(o, (str, Path)) and str(o).lower().endswith(AUDIO_EXT):
            names.add(str(o))
    walk({k: plan.get(k) for k in PLAN_SOUND_KEYS})
    walk([{k: v for k, v in s.items() if k in ("_item", "_video", "sound", "asset")} for s in plan["shots"]])
    out = []
    for n in sorted(names):
        p = Path(n)
        if not p.is_absolute():
            p = Path(film) / p
        if _on_d(p) or os.path.islink(p):
            out.append((p.as_posix().lower(), -1, 0))
            continue
        try:
            st = os.lstat(p)
            out.append((p.as_posix().lower(), st.st_size, int(st.st_mtime)))
        except OSError:
            out.append((p.as_posix().lower(), -2, 0))
    return out


def sound_key(plan: dict, film: Path) -> str:
    rec = {"v": SOUND_CACHE_V, "plan": {k: plan.get(k) for k in PLAN_SOUND_KEYS},
           "shots": [{k: s.get(k) for k in SHOT_SOUND_KEYS} for s in plan["shots"]],
           "files": _files([film, os.environ.get("DOCUMENT_TAKES_CACHE")]), "named": plan_audio(plan, film),
           "code": _code()}
    return hashlib.sha256(json.dumps(rec, sort_keys=True, default=str).encode()).hexdigest()


def _plain(o):
    try:
        import numpy as np
        if isinstance(o, np.generic):
            return o.item()
        if isinstance(o, np.ndarray):
            return o.tolist()
    except Exception:                                    # noqa: BLE001
        pass
    if isinstance(o, Path):
        return o.as_posix()
    return str(o)


def save(run_dir: Path, plan: dict, film: Path, placed: dict, loud: dict, run: str, *, key: str | None = None) -> Path:
    p = Path(run_dir) / "stems" / SOUND_CACHE
    doc = {"v": SOUND_CACHE_V, "key": key or sound_key(plan, film), "run": run, "placed": placed, "loud": loud,
           "stems_sha256": _sha(Path(run_dir) / "stems" / "stems.json")}
    p.write_text(json.dumps(doc, indent=1, default=_plain), encoding="utf-8")
    return p


def _sha(p: Path) -> str | None:
    """stems.json's own hash, without the muted reels (reels.write adds them after the layers; they are never mixed)."""
    if not p.is_file():
        return None
    sj = json.loads(p.read_text(encoding="utf-8"))
    sj.pop("reels", None)
    sj.pop("reels_note", None)
    sj["files"] = {k: v for k, v in (sj.get("files") or {}).items() if not k.startswith("reels/")}
    return hashlib.sha256(json.dumps(sj, sort_keys=True).encode()).hexdigest()


def reuse(run_dir: Path, plan: dict, film: Path, *, key: str | None = None) -> tuple[dict | None, str]:
    """(cache, why): the cache when this run's sound key and the stems on disk are the ones saved, else None."""
    p = Path(run_dir) / "stems" / SOUND_CACHE
    if not p.is_file():
        return None, "no sound cache beside the stems"
    doc = json.loads(p.read_text(encoding="utf-8"))
    if doc.get("v") != SOUND_CACHE_V:
        return None, "sound cache of another version"
    if doc.get("stems_sha256") != _sha(Path(run_dir) / "stems" / "stems.json"):
        return None, "stems.json changed since the sound cache was written"
    key = key or sound_key(plan, film)
    if doc.get("key") != key:
        return None, "the sound's inputs changed"
    sj = json.loads((Path(run_dir) / "stems" / "stems.json").read_text(encoding="utf-8"))
    missing = [f for f in (sj.get("files") or {}) if not (Path(run_dir) / "stems" / f).is_file()]
    if missing:
        return None, f"{len(missing)} stem files missing"
    return doc, "the sound's inputs are unchanged"


def adopt(run_dir: Path, plan: dict, film: Path, journal_dir: Path, *, key: str | None = None) -> tuple[dict | None, str]:
    """A route with stems but no sound cache: take them when they fit this plan exactly and their own run's journal
    holds ``placed`` and ``loud``; the cache is then written (with this plan's key). (doc, why)."""
    from studio.engine import render as R
    sj_path = Path(run_dir) / "stems" / "stems.json"
    if not sj_path.is_file():
        return None, "no stems to adopt"
    sj = json.loads(sj_path.read_text(encoding="utf-8"))
    sr, fps = int(sj["sample_rate"]), R.fps_of(plan)
    if abs(int(sj["length_samples"]) / sr * fps - plan["frames"]) >= 1:
        return None, f"the stems are {int(sj['length_samples']) / sr:.3f} s; the plan is {plan['frames'] / fps:.3f} s"
    t_stems = sj_path.stat().st_mtime
    newer = [f for f, _, m in _files([film, os.environ.get("DOCUMENT_TAKES_CACHE")]) + plan_audio(plan, film)
             if m > t_stems + 1]
    if newer:
        return None, f"{len(newer)} audio files are newer than the stems (first {newer[0]}): the sound may have changed"
    jp = Path(journal_dir) / f"{sj.get('run')}.jsonl"
    placed = loud = None
    if jp.is_file():
        for line in jp.read_text(encoding="utf-8").splitlines():
            e = json.loads(line)
            if e.get("kind") == "unit" and e.get("lens") == "unit.done":
                if e.get("unit") == "mix" and "placed" in e:
                    placed = e["placed"]
                if e.get("unit") == "loudness" and "loudness" in e:
                    loud = e["loudness"]
    if placed is None or loud is None:
        return None, f"the stems' run journal ({jp.name}) does not hold placed and loudness"
    want = {ln["id"]: float(ln["start_s"]) for ln in plan["lines"]
            if "start_s" in ln and ln.get("kind") in R.VOICE_KINDS and ln.get("text")}
    off = [(x["id"], x.get("at_s"), want.get(x["id"])) for x in placed.get("lines") or []
           if x.get("id") in want and abs(float(x.get("at_s", -1e9)) - want[x["id"]]) > 0.5 / fps]
    gone = sorted(set(want) - {x.get("id") for x in placed.get("lines") or []})
    if off or gone:
        return None, f"the lines do not sit where this plan puts them ({off[:3]}; not placed {gone[:3]})"
    save(run_dir, plan, film, placed, loud, f"adopted:{sj.get('run')}", key=key)
    return json.loads((Path(run_dir) / "stems" / SOUND_CACHE).read_text(encoding="utf-8")), \
        f"adopted the stems of run {sj.get('run')} (length and every line's start match this plan)"
