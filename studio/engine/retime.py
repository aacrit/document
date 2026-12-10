"""Free trims (founder ruling 2026-12-10: "Yes, allow free trims"): the founder's timing edits in Resolve, carried
back into the film.

loom's ``deliver`` writes ``edits.json`` with the edited timeline's items (``timeline``): every V1 picture item (its
plate file, record in and duration, source in) and every audio item (its file, record in). From the route's
layers.json and stems.json this module:

1. builds the **time map**: each shot still on V1 maps its old record frames ``[f0 + s0 - plate_in, + n)`` to the new
   ``[r0, r0 + n)`` (a trim or a move; never a speed change). Shots must keep their order, V1 has no gap (a gap is
   black: a black shot says why) and no overlap, and a plate is only shown inside its own frames (the handles);
2. **re-times the screenplay** (``retime_play``): every shot's start and length (a clip's in and out points move with
   a head or tail trim), every line at the record in of its own clip on the timeline (a line the founder moved goes
   where it now plays; a deleted line leaves the film), and every other timed thing (text, lower thirds, cues,
   moments, declared silences, subtitle cues) through the map, a subtitle cue with its line exactly;
3. **re-cuts a whole-score take** (``splice_take``): the take's WAV and its spans and rests manifests cut at the same
   points, every join an equal-power crossfade of SPLICE_XFADE_S, so the beds follow the picture;
4. writes ``<route>/screenplay.fitted.json`` (the fitted screenplay every later step reads: ``render --use-fitted``,
   ``finish``, ``--sources-only``) and ``<route>/retime.json`` (the map, for finish's picture check against the old
   plates).

The founder's edits never bypass a truth lint: the re-run route (``render --no-master --stems --use-fitted``) plans
the re-timed film as a final, so voice over black, archival sync, as_of and the marks are judged again.
"""
from __future__ import annotations

import copy
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

SPLICE_XFADE_S = 0.05


class RetimeRefused(ValueError):
    pass


def _need(ok: bool, msg: str) -> None:
    if not ok:
        raise RetimeRefused(msg)


@dataclass(frozen=True)
class Seg:
    """Old record frames [old, old + n) now play at [new, new + n); ``shot`` owns them."""
    shot: str
    old: int
    new: int
    n: int


def _norm(p: str) -> str:
    return Path(str(p).replace("\\", "/")).name.lower()


def time_map(layers: dict, v1: list[dict]) -> list[Seg]:
    """The edited V1 (items {file, record_in, duration, source_in}, frames from the timeline's start) against the
    layers' plates: one Seg a shot still shown, in order."""
    plates = {_norm(p["file"]): p for p in layers["plates"]}
    order = [p["shot"] for p in layers["plates"]]
    segs: list[Seg] = []
    for it in sorted(v1, key=lambda x: int(x["record_in"])):
        pl = plates.get(_norm(it["file"]))
        _need(pl is not None, f"V1 item {it['file']} is not one of the route's plates (replace a picture in the "
                              "screenplay, never on V1)")
        s0, n, r0 = int(it["source_in"]), int(it["duration"]), int(it["record_in"])
        _need(n > 0, f"V1 item {it['file']} is empty")
        _need(0 <= s0 and s0 + n <= int(pl["frames"]), f"shot {pl['shot']}: plate frames {s0} to {s0 + n} run past "
                                                       f"its {pl['frames']} (only its handles can be trimmed into)")
        segs.append(Seg(pl["shot"], int(pl["record_in"]) + s0 - int(pl["plate_in"]), r0, n))
    _need(bool(segs), "V1 is empty")
    _need(segs[0].new == 0, f"V1 starts at frame {segs[0].new}: the film's first frame must be a shot's")
    for a, b in zip(segs, segs[1:]):
        _need(order.index(a.shot) < order.index(b.shot), f"shot {b.shot} now plays before {a.shot}: reordering shots "
                                                          "is a screenplay change, not a trim")
        _need(b.new == a.new + a.n, f"V1 has a {'gap' if b.new > a.new + a.n else 'overlap'} at frame {a.new + a.n} "
                                    f"(between {a.shot} and {b.shot}): a gap is black, so cut it out or add a black shot")
    return segs


def is_identity(segs: list[Seg], layers: dict) -> bool:
    runs = [(r["plate"], r["record_in"], r["record_out"]) for r in layers["timeline"]["runs"]]
    return [(s.shot, s.new, s.new + s.n) for s in segs] == runs and all(s.old == s.new for s in segs)


def map_frame(segs: list[Seg], f: float, *, side: str = "in") -> float | None:
    """Old frame f on the new timeline; None when it was trimmed away. ``side``: for a point that was cut, ``in``
    gives the next surviving frame (a start), ``out`` the last surviving one's end (an end), ``none`` None."""
    for s in segs:
        if s.old <= f < s.old + s.n or (side == "out" and math.isclose(f, s.old + s.n)):
            return s.new + (f - s.old)
    if side == "none":
        return None
    if side == "in":
        nxt = [s for s in segs if s.old > f]
        return float(nxt[0].new) if nxt else None
    prev = [s for s in segs if s.old + s.n <= f]
    return float(prev[-1].new + prev[-1].n) if prev else None


def _sec(f: float, fps: float) -> float:
    return round(f / fps, 4)


def retime_play(play: dict, *, fps: float, segs: list[Seg], line_starts: dict[str, float],
                removed_lines: set[str] | None = None, clip_inout=None) -> tuple[dict, list[dict]]:
    """The screenplay as the edited timeline plays it, and what changed (one record a change). ``clip_inout(shot)``
    gives a clip's (in_s, out_s) when the screenplay leaves them to its ledger, as build_plan derives them."""
    play = copy.deepcopy(play)
    removed_lines = set(removed_lines or ())
    by = {s.shot: s for s in segs}
    log: list[dict] = []
    for part in play["parts"]:
        keep = []
        for sh in part.get("shots", []):
            if sh["id"] not in by:
                log.append({"what": "shot removed", "shot": sh["id"]})
                continue
            if sh["kind"] == "archive_video" and ("in_s" not in sh or "out_s" not in sh):
                _need(clip_inout is not None, f"clip {sh['id']} takes its in and out points from its ledger: "
                                              "retime needs the film's ledgers")
                sh["in_s"], sh["out_s"] = clip_inout(sh)
            # the screenplay's own start and end (a dissolve overlaps them with the next shot's run) through the map
            t0 = float(sh["start_s"]) * fps
            dur = (float(sh["out_s"]) - float(sh["in_s"])) if sh["kind"] == "archive_video" else float(sh["dur_s"])
            t1 = t0 + dur * fps
            a, b = map_frame(segs, t0, side="in"), map_frame(segs, t1, side="out")
            _need(a is not None and b is not None and b > a, f"shot {sh['id']} has nothing left on the timeline")
            first = next((max(float(x.old), t0) for x in segs if x.old + x.n > t0), t0)
            head = first - t0                           # frames trimmed from its head
            new = {"start_s": _sec(a, fps)}
            if sh["kind"] == "archive_video":
                new["in_s"] = round(float(sh["in_s"]) + head / fps, 4)
                new["out_s"] = round(new["in_s"] + (b - a) / fps, 4)
            else:
                new["dur_s"] = _sec(b - a, fps)
            changed = {k: (sh.get(k), v) for k, v in new.items() if sh.get(k) is None or abs(float(sh[k]) - v) > 1e-4}
            if changed:
                log.append({"what": "shot re-timed", "shot": sh["id"], "head_frames": head, **changed})
            sh.update(new)
            keep.append(sh)
        part["shots"] = keep
    moved: dict[str, float] = {}
    for part in play["parts"]:
        lines = []
        for ln in part.get("lines", []):
            if ln["id"] in removed_lines:
                log.append({"what": "line removed", "line": ln["id"]})
                continue
            old = float(ln["start_s"])
            if ln["id"] in line_starts:
                new = _sec(line_starts[ln["id"]], fps)
            else:
                f = map_frame(segs, old * fps, side="none")
                _need(f is not None, f"line {ln['id']} at {old:.3f} s sits in a trimmed span and is not on the timeline: "
                                     "move it or delete it")
                new = _sec(f, fps)
            moved[ln["id"]] = new - old
            if abs(new - old) > 1e-4:
                log.append({"what": "line moved", "line": ln["id"], "from_s": old, "to_s": new})
            ln["start_s"] = new
            if "end_s" in ln:
                ln["end_s"] = round(float(ln["end_s"]) + moved[ln["id"]], 4)
            lines.append(ln)
        part["lines"] = lines
    spans: list[tuple[str, dict]] = []
    for part in play["parts"]:
        spans += [("text", x) for x in part.get("text", [])] + [("cue", c) for c in part.get("cues", [])]
    spans += [("music", c) for c in play.get("music", []) if not c.get("take")]
    spans += [("moment", m) for m in play.get("moments", [])]
    dropped = []
    for kind, x in spans:
        if "start_s" not in x:
            continue
        a = map_frame(segs, float(x["start_s"]) * fps, side="in")
        b = map_frame(segs, float(x["end_s"]) * fps, side="out") if "end_s" in x else None
        if a is None or (b is not None and b <= a):
            dropped.append((kind, x))
            log.append({"what": f"{kind} removed (its whole span was trimmed)", "id": x.get("id")})
            continue
        x["start_s"] = _sec(a, fps)
        if b is not None:
            x["end_s"] = _sec(b, fps)
    if dropped:
        ids = {id(x) for _, x in dropped}
        for part in play["parts"]:
            for k in ("text", "cues"):
                if k in part:
                    part[k] = [x for x in part[k] if id(x) not in ids]
        play["music"] = [c for c in play.get("music", []) if id(c) not in ids]
        play["moments"] = [m for m in play.get("moments", []) if id(m) not in ids]
    subs = []
    for c in play.get("subtitle_source", []):
        if c.get("ref") in removed_lines:
            continue
        if c.get("ref") in moved:                       # a caption stays with its words, never stretched
            d = moved[c["ref"]]
            c["start_s"], c["end_s"] = round(float(c["start_s"]) + d, 4), round(float(c["end_s"]) + d, 4)
        else:
            a = map_frame(segs, float(c["start_s"]) * fps, side="in")
            b = map_frame(segs, float(c["end_s"]) * fps, side="out")
            if a is None or b is None or b <= a:
                continue
            c["start_s"], c["end_s"] = _sec(a, fps), _sec(b, fps)
        subs.append(c)
    if "subtitle_source" in play:
        play["subtitle_source"] = subs
    total = segs[-1].new + segs[-1].n
    if "runtime_target_s" in play:
        play["runtime_target_s"] = _sec(total, fps)
    for c in play.get("music", []):
        if c.get("take"):
            c["end_s"] = _sec(total, fps)
    return play, log


def splice_take(wav: Path, segs: list[Seg], fps: float, out: Path, *, xfade_s: float = SPLICE_XFADE_S) -> dict:
    """The whole-score take cut as the picture was: each surviving old span in order (contiguous spans stay one piece),
    every join an equal-power crossfade of ``xfade_s`` centred on it, from the outgoing span carried on past its cut
    into the incoming span begun before its own. Returns {file, joins, samples}."""
    import soundfile as sf
    x, sr = sf.read(str(wav), dtype="float32", always_2d=True)
    h = int(round(xfade_s * sr / 2))
    merged: list[list[int]] = []
    for sg in segs:
        a, b = int(round(sg.old / fps * sr)), int(round((sg.old + sg.n) / fps * sr))
        if merged and a == merged[-1][1]:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    total = int(round((segs[-1].new + segs[-1].n) / fps * sr))
    y = np.zeros((total, x.shape[1]), np.float32)

    def take(a: int, b: int) -> np.ndarray:             # x[a:b], silent outside the take
        z = np.zeros((b - a, x.shape[1]), np.float32)
        lo, hi = max(a, 0), min(b, len(x))
        if hi > lo:
            z[lo - a:hi - a] = x[lo:hi]
        return z

    pos, joins = 0, []
    for k, (a, b) in enumerate(merged):
        n = min(b - a, total - pos)
        y[pos:pos + n] = take(a, a + n)
        if k and h:
            pa, pb = merged[k - 1]
            w = np.linspace(0.0, math.pi / 2, 2 * h, dtype=np.float32)[:, None]
            lo = max(0, pos - h)
            m = min(pos + h, total) - lo
            out_ = take(pb - (pos - lo), pb - (pos - lo) + m)
            in_ = take(a - (pos - lo), a - (pos - lo) + m)
            ww = w[(h - (pos - lo)):(h - (pos - lo)) + m]
            y[lo:lo + m] = out_ * np.cos(ww) + in_ * np.sin(ww)
            joins.append({"at_s": round(pos / sr, 4), "old_s": round(a / sr, 4), "from_old_s": round(pb / sr, 4)})
        pos += n
    out.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out), y, sr, subtype="FLOAT")
    return {"file": str(out), "joins": joins, "samples": total}


def _map_times(obj, segs: list[Seg], fps: float):
    """Every *_s time in a take's spans or rests manifest through the map (starts forward, ends back)."""
    if isinstance(obj, list):
        return [o for o in (_map_times(v, segs, fps) for v in obj) if o is not None]
    if not isinstance(obj, dict):
        return obj
    out = {}
    for k, v in obj.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool) and k.endswith("_s") and k not in ("dur_s",):
            side = "out" if k.startswith("end") or k.endswith("end_s") else "in"
            f = map_frame(segs, float(v) * fps, side=side)
            if f is None:
                return None
            out[k] = _sec(f, fps)
        else:
            out[k] = _map_times(v, segs, fps)
    if "start_s" in out and "end_s" in out and out["end_s"] <= out["start_s"]:
        return None
    return out


def retime_take(cue: dict, segs: list[Seg], fps: float, out_dir: Path) -> dict:
    """The take cue's WAV spliced and its spans and rests manifests mapped, into ``out_dir``; the cue pointed at them."""
    cue = dict(cue)
    sp = splice_take(Path(cue["wav"]), segs, fps, out_dir / "score.whole.wav")
    cue["wav"] = Path(sp["file"]).as_posix()
    for k in ("spans", "rests"):
        if cue.get(k) and Path(cue[k]).is_file():
            doc = json.loads(Path(cue[k]).read_text(encoding="utf-8"))
            p = out_dir / Path(cue[k]).name
            p.write_text(json.dumps(_map_times(doc, segs, fps), indent=1), encoding="utf-8")
            cue[k] = p.as_posix()
    cue["retimed"] = {"joins": sp["joins"], "xfade_s": SPLICE_XFADE_S, "from": "the founder's trims in Resolve"}
    return cue


def items_by_kind(edits: dict, layers: dict, stems: dict) -> tuple[list[dict], dict[str, tuple[int, int]], set[str]]:
    """V1 items, each line's new record in (from its own file on an audio track), and the lines no longer placed."""
    tl = edits.get("timeline") or {}
    v1 = [it for it in tl.get("video") or [] if int(it.get("track", 1)) == 1]
    by_file = {_norm(ln["file"]): ln["id"] for ln in stems.get("lines") or []}
    starts: dict[str, tuple[int, int]] = {}
    for it in tl.get("audio") or []:
        lid = by_file.get(_norm(it["file"]))
        if lid is None:
            continue
        _need(lid not in starts, f"line {lid} is placed twice on the timeline")
        # the line's file starts on a grid boundary before its sound: the sound starts that many samples later
        rec = next(ln for ln in stems["lines"] if ln["id"] == lid)
        off = (int(rec["content_start_sample"]) - int(rec["start_sample"])) if "content_start_sample" in rec else 0
        starts[lid] = (int(it["record_in"]), off)
    removed = {ln["id"] for ln in stems.get("lines") or []} - set(starts)
    return v1, starts, removed


def retime(film: Path, route: Path, edits: dict) -> dict:
    """The whole step: map, screenplay, take; writes screenplay.fitted.json and retime.json in ``route``."""
    film, route = Path(film), Path(route)
    layers = json.loads((route / "layers" / "layers.json").read_text(encoding="utf-8"))
    stems = json.loads((route / "stems" / "stems.json").read_text(encoding="utf-8"))
    fps = float(layers["fps"])
    sr = int(stems["sample_rate"])
    v1, starts_raw, removed = items_by_kind(edits, layers, stems)
    segs = time_map(layers, v1)
    line_starts = {}
    for lid, (frames, off) in starts_raw.items():       # in frames: the item's record in plus its sound's offset
        line_starts[lid] = frames + off / sr * fps
    src = route / "screenplay.fitted.json"
    play = json.loads((src if src.is_file() else film / "screenplay.json").read_text(encoding="utf-8"))
    assets = None

    def clip_inout(sh):                                 # as build_plan (and fit_voices) derive them
        nonlocal assets
        from studio.engine import render as R
        if assets is None:
            assets = R.load_ledgers(film, play)
        item = assets.get(sh.get("asset"), {})
        in_s = float(sh.get("in_s", item.get("in_s", 0.0)))
        return in_s, float(sh.get("out_s", item.get("out_s", in_s + float(sh.get("dur_s", 0.0)))))

    new, log = retime_play(play, fps=fps, segs=segs, line_starts=line_starts, removed_lines=removed,
                           clip_inout=clip_inout)
    for k, c in enumerate(new.get("music", [])):
        if c.get("take") and c.get("wav"):
            new["music"][k] = retime_take(c, segs, fps, route / "retime")
            log.append({"what": "take re-cut", "id": c["id"], "joins": len(new["music"][k]["retimed"]["joins"])})
    if src.is_file():
        src.replace(route / "screenplay.fitted.pre-retime.json")
    src.write_text(json.dumps(new, indent=2, ensure_ascii=False), encoding="utf-8")
    rec = {"v": 1, "fps": fps, "segments": [s.__dict__ for s in segs], "layers_run": layers.get("run"),
           "stems_run": stems.get("run"), "changes": log, "lines_removed": sorted(removed),
           "frames": segs[-1].new + segs[-1].n}
    (route / "retime.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
    return rec


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m studio.engine.retime", description=__doc__.split("\n\n")[0])
    ap.add_argument("film", type=Path)
    ap.add_argument("--route", type=Path, required=True)
    ap.add_argument("--edits", type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        rec = retime(a.film, a.route, json.loads(a.edits.read_text(encoding="utf-8")))
    except RetimeRefused as e:
        print(f"retime: refused: {e}", file=sys.stderr)
        return 2
    print(f"retime: {len(rec['changes'])} changes, {rec['frames']} frames -> {a.route / 'screenplay.fitted.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
