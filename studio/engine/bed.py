"""GRAMMAR A60, the bed contract (founder rulings 2026-12-07, Agentique doctrine/decisions/2026-12-07-voices-camera-sound.md;
Fable's Plan 3, "Music and sound").

A29 set the score's levels in ceilings only, and the films read as thin: Real World's beds sat 11 dB under their own
ceiling, 62% of its gaps had no music at all, and A29(5) forbade a transition louder than the bed it leads into. A60
sets floors beside the ceilings, as windows, measured on the music as the mix plays it (the mid, after this module's
automation, before the programme's loudness pass, which is one gain):

1. the bed under speech: -39 LUFS short-term (19 dB under the -20 LUFS dialogue), window +-2 (``bed-under-speech``;
   founder 2026-12-08, "the bed might be a little too loud when narration or any other voice acting is going on":
   -35 until then, and every level below moved down 4 dB with it, so the music still rises in the gaps);
2. in a gap of 1.2 s or more the bed rises, on an eased curve over about 1.5 s, to about -32 LUFS (window +-2)
   (``gap-lift``, and ``gap-rise`` on the automation curve itself; ``bed-hold``: it holds through speech);
3. a transition, sting or outro peaks at -31 to -28, at most 4 dB over the gap bed beside it (``transition-door``),
   and all of a film's transitions sit within +-1.5 dB of their median (``transition-consistency``): A29(5) inverted;
4. music present (short-term >= -45 LUFS) in >= 85% of voiced and >= 80% of unvoiced time, per chapter
   (``coverage-floor``; declared silences and a source's own sound are not counted);
5. silence only where the screenplay declares it with a reason (``declared-silence-only``; ``silence-declared`` at
   plan time); 8.4's quota of three silences is repealed, and 8.2's silences (a record-is-silent card, an account of
   violence marked ``violence: true``) are declared automatically with ``why: rule 8.2``;
6. music never ends by a cut: from its last 100 ms within 6 dB of its closing level to its first at -60 dBFS or under
   takes at least 1.5 s, the composed ending and the hall's tail together (``silence-tail``);
7. room tone in a declared silence, after the tail, stays at -72 dBFS or under (``room-tone``);
8. an archival voice is heard alone (founder 2026-12-08, "some places deserve silence"): wherever a real recorded voice
   speaks (a line with ``archival_audio`` and its clip), the score is out. ``archival_silences`` declares it, with its
   why, and the automation opens a door out before it (the music falls at DOOR_OUT_DB_PER_S, so the tail is a
   slow fall of 1.5 s or more, done by the voice's first word) and back in after it (the rise, RISE_S, in whatever
   follows); room tone only between. A line's ``archival_bed`` says which (founder 2026-12-08, Real World: "silence
   under film speakers only"): ``"silence"`` (the default: a person speaking, a film clip, a speech, testimony) or
   ``"low"`` (operational radio and chatter: a very low bed, -45 LUFS short-term, holds the tension, with the same
   doors; ``bed-under-archival``); ``archival-bed`` lints that every archival line resolves to one of the two.

The mechanism (Fable's R-S9, "floors met by performance"): ``gap_map`` reads the film's voice, sources, declared
silences, transitions and featured music into level classes (the music director's cue sheet, ``cue_sheet``);
``automate`` measures the score in each class and writes one level-automation curve, which replaces the 9 dB duck
under A60: steady under speech, rising in the gaps, a door at each transition. It lifts a span at most 6 dB
(``LIFT_MAX_DB``); a span short by more is reported for re-performance (A58 ``--dynamics``), never gained further.

Pure functions (numpy in, numbers out); ``render.build_mix`` calls them, ``render.score_lints`` journals ``checks``
(blocking on a final render, warnings under --draft, --audio-only and --until). ``python -m studio.engine.bed gapmap
<film dir>`` writes the gap map and the cue sheet the music director composes to.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

from . import score as SC

CONTRACT = "A60"
RATE = SC.RATE
HOP_S = SC.HOP_S                    # the analysis grid: 100 ms windows
ST_S = 3.0                          # short-term loudness: 3 s (BS.1770)
DIALOGUE_LUFS = SC.DIALOGUE_LUFS    # -20, unchanged
BED_SPEECH_LUFS = -39.0             # 1: the bed under speech, 19 dB under the dialogue (founder 2026-12-08; was -35)
BED_SPEECH_WINDOW_DB = 2.0          # ... within +-2
SPEECH_JUDGED_MIN_S = 4.0           # ... judged on every speaking span of 4 s or more (shorter spans are bridged)
BED_GAP_LUFS = -32.0                # 2: the bed in a gap (moved down 4 dB with the bed under speech; was -28)
BED_GAP_WINDOW_DB = 2.0             # ... within +-2
GAP_MIN_S = 1.2                     # 2: a gap of 1.2 s or more rises; a shorter one holds (A29(8)'s duck hold, fixed)
RISE_S = 1.5                        # 2: the rise, eased in dB, from the voice's end
RISE_TOL_S = 0.3                    # gap-rise: the rise completes within 1.5 s +- this
PREROLL_S = 1.0                     # A37: the fall into speech, eased in dB, ending on the onset
DOOR_S = 1.0                        # any other boundary (gap to transition, transition to gap)
SLOPE_MAX_DB = SC.DUCK_ATTACK_MAX_DB  # A37: no fall steeper than 2 dB in 100 ms (duck-slope)
PLATEAU_MIN_S = 0.4                 # gap-lift judges a gap's plateau of at least 400 ms (one momentary window)
TRANSITION_RANGE_LUFS = (-31.0, -28.0)   # 3: a transition's short-term peak (down 4 dB with the beds; was -27..-24)
TRANSITION_TARGET_LUFS = -30.0      # ... where the automation puts it (inside the range, 2 dB over the gap bed)
TRANSITION_OVER_GAP_MAX_DB = 4.0    # 3: at most this over the gap bed on either side
TRANSITION_SPREAD_DB = 1.5          # 3: every transition within this of the film's median
NEIGHBOUR_S = 10.0                  # 3: the gap bed beside a transition is looked for within 10 s
COVERAGE_VOICED = 0.85              # 4
COVERAGE_UNVOICED = 0.80            # 4
PRESENT_LUFS = -49.0                # 4: music is present at -49 LUFS short-term or over (10 dB under the bed under
                                    # speech; moved down 4 dB with it, 2026-12-08; was -45)
SILENCE_MAX_S = 1.5                 # 5: a stretch with no voice, no music and no source sound over this is declared
SILENT_DBFS = -60.0                 # 5, 6: music at or under -60 dBFS (100 ms RMS, mid) is not sounding
TAIL_FROM_DBFS = -45.0              # 6: music whose closing level is under this has nothing to ring out
TAIL_DROP_DB = 6.0                  # 6: the tail is timed from the last 100 ms within 6 dB of the closing level
TAIL_LOOK_S = 3.0                   # ... the closing level: the loudest 1 s of the last 3 s before the music is gone
TAIL_MIN_S = 1.5                    # 6: ... to the first at or under SILENT_DBFS, at least 1.5 s
ROOM_TONE_MAX_DBFS = -72.0          # 7: A58's room tone, in a declared silence after the tail
LIFT_MAX_DB = 6.0                   # R-S9: the automation lifts at most this; beyond it the span is re-performed
CUT_MAX_DB = 40.0                   # the automation never cuts more than this (a louder span is returned)
ABSENT_LUFS = -70.0                 # a window under this is no music (BS.1770's absolute gate)
HOLD_TOL_DB = 1.0                   # bed-hold: the curve moves at most 1 dB inside one speaking span
AUTO_WHY = "rule 8.2"               # 8.2's silences, declared by the engine
ARCHIVAL_WHY = ("an archival voice is heard alone: the score is out under a real recorded voice (founder ruling "
                "2026-12-08, \"some places deserve silence\"; A60 8)")
DOOR_OUT_DB_PER_S = 7.0             # 8: the music falls into an archival silence at this rate (eased in, linear in dB):
                                    # slow enough that the tail (6 dB under the closing level to -60 dBFS) takes 1.5 s
                                    # or more from a bed as loud as -36 dBFS (was 10: The Next Village's tails, 0.8-1.4 s)
DOOR_OUT_DEPTH_DB = 42.0            # ... at least this far under its level, done by the voice's first word; then nothing
DOOR_RATE_MIN, DOOR_RATE_MAX = 4.0, 12.0   # the door's rate is set per door from the music's level (bed.automate)
LOW_EDGE_IN_S = 2.0                 # 8: the fall from the bed under speech into a radio "low" bed (pre-roll, longer for
LOW_EDGE_OUT_S = RISE_S + 0.3       # ... a deep fall) and the rise out of it: edges, not judged as the bed beside them
ARCHIVAL_MERGE_S = DOOR_OUT_DEPTH_DB / DOOR_OUT_DB_PER_S + RISE_S + GAP_MIN_S   # two archival voices closer than
                                    # this are one silence: the music has no time to come back between them
ARCHIVAL_BEDS = ("silence", "low")  # 8: an archival line's bed (founder 2026-12-08): the score out, or a very low bed
ARCHIVAL_LOW_LUFS = -45.0           # 8: "low": the bed under operational radio and chatter, short-term
ARCHIVAL_LOW_WINDOW_DB = 2.0        # ... within +-2 (bed-under-archival)
ARCHIVAL_LOW_MERGE_S = PREROLL_S + RISE_S + GAP_MIN_S   # two "low" spans closer than this are one
CLASSES = ("gap", "transition", "featured", "source", "speech", "low", "silence")   # painted in order: later wins
RULES = ("bed-under-speech", "bed-under-archival", "gap-lift", "gap-rise", "bed-hold", "transition-door", "transition-consistency",
         "coverage-floor", "declared-silence-only", "silence-tail", "room-tone")


# --------------------------------------------------------------------------
# Grids: the music on the 100 ms grid, K-weighted (loudness) and plain (dBFS)
# --------------------------------------------------------------------------

def grids(y: np.ndarray, block_s: float = 87.0) -> dict:
    """``y`` (the music's mid, from 0) on the 100 ms grid: ``kp`` its K-weighted mean square per window (LUFS is
    -0.691 + 10 log10 kp) and ``rms_db`` its plain RMS in dBFS. Filtered in blocks with 0.5 s of context either
    side, so a whole film never makes one FFT of its own length (as score.take_grids)."""
    hop = int(round(HOP_S * RATE))
    y = np.asarray(y, np.float32)
    nwin = int(math.ceil(len(y) / hop)) if len(y) else 0
    kp = np.zeros(nwin, np.float64)
    blk = int(round(block_s / HOP_S)) * hop
    ctx = RATE // 2
    for a in range(0, len(y), blk):
        lo, hi = max(0, a - ctx), min(len(y), a + blk + ctx)
        z = SC._filtered(y[lo:hi], SC.k_mag)[a - lo: a - lo + blk]
        w = SC._windows(z, hop)
        i = a // hop
        m = min(len(w), nwin - i)
        kp[i: i + m] = np.mean(w * w, axis=1)[:m]
    w = SC._windows(y, hop)
    rms_db = SC._db(np.mean(w * w, axis=1))[:nwin] if nwin else np.zeros(0)
    return {"kp": kp, "rms_db": np.asarray(rms_db, np.float64)}


def lufs(p) -> np.ndarray:
    return -0.691 + SC._db(p)


def short_term(kp: np.ndarray) -> np.ndarray:
    """Short-term loudness (3 s, centred) at every 100 ms window, in LUFS; at the ends the mean is over the windows
    there are."""
    k = int(round(ST_S / HOP_S))
    p = np.asarray(kp, np.float64)
    if not len(p):
        return np.zeros(0)
    num = np.convolve(p, np.ones(k), mode="same")
    den = np.convolve(np.ones(len(p)), np.ones(k), mode="same")
    return lufs(num / den)


def _i(t: float) -> int:
    return int(round(t / HOP_S))


def level(kp: np.ndarray, a: float, b: float) -> float | None:
    """A span's level, as every A60 window is judged: the median short-term loudness of the windows whose whole 3 s
    lies inside [a, b] and holds music (over ABSENT_LUFS) when the span is 3 s or more; else the power mean of its
    100 ms windows that hold music. None when no music sounds in it."""
    i0, i1 = max(0, _i(a)), min(len(kp), _i(b))
    if i1 <= i0:
        return None
    k = int(round(ST_S / HOP_S))
    p = np.asarray(kp[i0:i1], np.float64)
    if len(p) >= k:
        st = lufs(np.convolve(p, np.ones(k) / k, mode="valid"))
        st = st[st > ABSENT_LUFS]
        return round(float(np.median(st)), 2) if len(st) else None
    live = p[lufs(p) > ABSENT_LUFS]
    return round(float(lufs(live.mean())), 2) if len(live) else None


def peak(kp: np.ndarray, a: float, b: float) -> float | None:
    """A transition's level: its short-term (3 s) maximum when it is 3 s or more, else its power mean."""
    i0, i1 = max(0, _i(a)), min(len(kp), _i(b))
    if i1 <= i0:
        return None
    k = int(round(ST_S / HOP_S))
    p = np.asarray(kp[i0:i1], np.float64)
    v = lufs(np.convolve(p, np.ones(k) / k, mode="valid")).max() if len(p) >= k else lufs(p.mean())
    return round(float(v), 2) if v > ABSENT_LUFS else None


# --------------------------------------------------------------------------
# The gap map and the cue sheet
# --------------------------------------------------------------------------

def _merge(spans, hold_s: float) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for a, b in sorted((float(a), float(b)) for a, b in spans if b > a):
        if out and a - out[-1][1] < hold_s:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def gap_map(duration_s: float, speech, *, sources=(), silences=(), transitions=(), featured=(), chapters=(),
            hold_s: float = GAP_MIN_S, lows=()) -> list[dict]:
    """The film as level classes, in time order: every speaking span (``speech``: each line's first to last word;
    two closer than ``hold_s`` are one span, the bed holds between them), a source's own sound (``sources``: an
    archival clip's, the series titles'), a declared silence (``silences``: (start, end) or {start_s, end_s, why}),
    a transition, sting or outro (``transitions``) and a featured cue (``featured``: the motif, the brand pulse, a
    palette recording), and every other stretch a gap. Classes are painted in CLASSES order on the 100 ms grid, so a
    declared silence wins over speech (8.2: no music under an account of violence), speech over a source, a source
    over a door. Each segment: {start_s, end_s, cls, chapter, dur_s, why}."""
    n = max(1, int(math.ceil(duration_s / HOP_S - 1e-9)))
    lab = np.zeros(n, np.int8)
    why = {}
    door = np.zeros(n, bool)                           # A60 8: inside an archival silence (the music's doors open)

    def paint(spans, cls):
        c = CLASSES.index(cls)
        for s in spans:
            a, b = (float(s["start_s"]), float(s["end_s"])) if isinstance(s, dict) else (float(s[0]), float(s[1]))
            i0, i1 = max(0, _i(a)), min(n, _i(b))
            if i1 > i0:
                lab[i0:i1] = c
                if isinstance(s, dict) and s.get("why"):
                    why[(cls, i0)] = s["why"]
                if cls == "silence":
                    door[i0:i1] = bool(isinstance(s, dict) and s.get("door"))

    paint(transitions, "transition")
    paint(featured, "featured")
    paint(sources, "source")
    paint(_merge(speech, hold_s), "speech")
    paint(lows, "low")                                 # A60 8: an archival line whose bed is "low"
    paint(silences, "silence")
    edges = np.flatnonzero(np.diff(lab) | np.diff(door.astype(np.int8))) + 1
    starts = np.concatenate(([0], edges))
    ends = np.concatenate((edges, [n]))
    out = []
    for i0, i1 in zip(starts.tolist(), ends.tolist()):
        a, b = i0 * HOP_S, min(duration_s, i1 * HOP_S)
        cls = CLASSES[int(lab[i0])]
        ch = next((c["id"] for c in chapters if c["start_s"] - 1e-6 <= a < c["end_s"]), None)
        seg = {"start_s": round(a, 3), "end_s": round(b, 3), "dur_s": round(b - a, 3), "cls": cls,
               "chapter": ch, "why": why.get((cls, i0))}
        if cls == "silence" and door[i0]:
            seg["door"] = True                         # an archival voice alone: the automation mutes the music here
        out.append(seg)
    # a gap shorter than the hold between two speaking spans was merged above; one between other classes stays
    return out


TARGETS = {"speech": BED_SPEECH_LUFS, "gap": BED_GAP_LUFS, "source": BED_SPEECH_LUFS,
           "transition": TRANSITION_TARGET_LUFS, "low": ARCHIVAL_LOW_LUFS}


def cue_sheet(gmap: list[dict]) -> list[dict]:
    """The music director's cue sheet: every segment of the gap map with its level class and the window it is
    performed to (Fable's Plan 3: bed-speech, bed-gap, transition, featured with its why, silence with its why)."""
    names = {"speech": "bed-speech", "gap": "bed-gap", "transition": "transition", "featured": "featured",
             "source": "under-source", "silence": "silence", "low": "bed-archival-low"}
    out = []
    for s in gmap:
        row = {"start_s": s["start_s"], "end_s": s["end_s"], "class": names[s["cls"]], "chapter": s["chapter"]}
        if s["cls"] == "speech":
            row["window_lufs"] = [BED_SPEECH_LUFS - BED_SPEECH_WINDOW_DB, BED_SPEECH_LUFS + BED_SPEECH_WINDOW_DB]
        elif s["cls"] == "gap":
            row["window_lufs"] = ([BED_GAP_LUFS - BED_GAP_WINDOW_DB, BED_GAP_LUFS + BED_GAP_WINDOW_DB]
                                  if s["dur_s"] >= GAP_MIN_S else None)
        elif s["cls"] == "transition":
            row["window_lufs"] = list(TRANSITION_RANGE_LUFS)
            row["max_over_gap_db"] = TRANSITION_OVER_GAP_MAX_DB
        elif s["cls"] == "low":
            row["window_lufs"] = [ARCHIVAL_LOW_LUFS - ARCHIVAL_LOW_WINDOW_DB, ARCHIVAL_LOW_LUFS + ARCHIVAL_LOW_WINDOW_DB]
        elif s["cls"] == "source":
            row["window_lufs"] = None
            row["note"] = "a source's own sound: the bed holds at the speech level under it"
        else:
            row["window_lufs"] = None
            row["why"] = s.get("why")
        out.append(row)
    return out


# --------------------------------------------------------------------------
# The automation (R-S9: floors met by performance where possible, by level automation otherwise)
# --------------------------------------------------------------------------

def _fall_len(delta_db: float, base: float) -> float:
    """A fall of ``delta_db`` on the sine in-out in dB steepest at pi/2 * delta / length: at least ``base``, and long
    enough to stay under SLOPE_MAX_DB per 100 ms."""
    return max(base, abs(delta_db) * math.pi / (20.0 * SLOPE_MAX_DB) * 1.15)   # clear of the grid's rounding


def automate(kp_raw: np.ndarray, gmap: list[dict], *, grid_s: float = SC.DUCK_GRID_S, rms_raw=None) -> dict:
    """The level automation for the music under A60, from the score as performed (``kp_raw``: its 100 ms
    K-weighted powers, before any gain). Each segment gets one gain: speech and a source's sound to the bed under
    speech, a gap to the gap bed, a transition's peak to TRANSITION_TARGET_LUFS, a featured cue its own level (0 dB),
    a declared silence the gain before it (no step). A lift is at most LIFT_MAX_DB; a span short by more is listed in
    ``reperform`` (A58 ``--dynamics``: performed louder in the room, never gained further). A segment with no music
    keeps its neighbour's gain. Between segments the gain moves on the sine in-out in dB: into speech on A37's
    pre-roll (1 s, or longer for a deep fall) ending on the onset; out of speech on the 1.5 s rise from the voice's
    end; at any other boundary over 1 s. Where two ramps meet (a short gap) the lower wins, so speech never has the
    louder bed. Returns {grid_s, gain_db (the curve on ``grid_s``), segments (each with raw_lufs, gain_db, need_db),
    reperform}."""
    segs = [dict(s) for s in gmap]
    for k, s in enumerate(segs):
        a, b = s["start_s"], s["end_s"]
        if s["cls"] == "transition":
            raw = peak(kp_raw, a, b)
        elif s["cls"] == "gap" and s["dur_s"] >= GAP_MIN_S:
            # the gap bed is set on its plateau, the span gap-lift judges (The Next Village, 2026-12-09: a 3.1 s gap
            # whose 0.6 s plateau sat 3 dB under the gap's mean was automated to the mean and judged on the plateau)
            pa, pb = _plateau(segs, k)
            raw = level(kp_raw, pa, pb) if pb - pa >= PLATEAU_MIN_S else None
            if raw is None:
                raw = level(kp_raw, a, b)
        elif s["cls"] in ("speech", "gap", "source", "low"):
            raw = level(kp_raw, a, b)
        else:
            raw = None
        s["raw_lufs"] = raw
        tgt = TARGETS.get(s["cls"])
        if s["cls"] == "featured":
            s["gain_db"], s["need_db"] = 0.0, 0.0
        elif tgt is None or raw is None:
            s["gain_db"], s["need_db"] = None, None
        else:
            need = tgt - raw
            s["need_db"] = round(need, 2)
            s["gain_db"] = round(float(min(LIFT_MAX_DB, max(-CUT_MAX_DB, need))), 2)
    # no music, or a declared silence: the neighbour's gain (the one before, else the one after, else unity)
    last = None
    for s in segs:
        if s["gain_db"] is None and s["cls"] != "featured":
            s["inherit"] = True
            s["gain_db"] = last
        if s["gain_db"] is not None:
            last = s["gain_db"]
    nxt = None
    for s in reversed(segs):
        if s["gain_db"] is None:
            s["gain_db"] = nxt
        nxt = s["gain_db"] if s["gain_db"] is not None else nxt
    for s in segs:
        if s["gain_db"] is None:
            s["gain_db"] = 0.0
    dur = segs[-1]["end_s"] if segs else 0.0
    n = int(math.ceil(dur / grid_s)) + 1
    t = np.arange(n) * grid_s
    base = np.zeros(n)
    for s in segs:
        base[(t >= s["start_s"] - 1e-9) & (t < s["end_s"] - 1e-9)] = s["gain_db"]
    if segs:
        base[t >= segs[-1]["end_s"] - 1e-9] = segs[-1]["gain_db"]
    def eased(gl, gr, a, ln, sel):
        u = np.clip((t[sel] - a) / ln, 0.0, 1.0)
        return gl + (gr - gl) * (0.5 - 0.5 * np.cos(np.pi * u))

    # pass 1, forward: the rise from the voice's end, a door, a rise into speech (before the voice, never on it)
    g = base.copy()
    for L, R in zip(segs, segs[1:]):
        bt = R["start_s"]
        k = min(n - 1, max(0, int(round(bt / grid_s)) - 1))
        gl, gr = float(g[k]), R["gain_db"]
        if abs(gr - gl) < 1e-6 or (R["cls"] in ("speech", "low") and gr < gl):
            continue                                   # a fall into speech (or a low bed) is pass 2's pre-roll
        if R["cls"] in ("speech", "low"):
            a, ln = bt - PREROLL_S, PREROLL_S
            sel = (t >= a - 1e-9) & (t < bt - 1e-9)
            # the rise starts from the curve where it begins, not from the bed just before the onset: a short gap
            # after a louder segment (a featured cue, a door) would otherwise step down at the pre-roll's start
            # (The Next Village, duck-slope attack 2.01 dB/100 ms at 469.0 s, 2026-12-09)
            ka = min(n - 1, max(0, int(round(a / grid_s))))
            gl = float(g[ka])
            if gr < gl:
                continue                               # from a louder curve this is a fall: pass 2's pre-roll
        else:
            ln = RISE_S if L["cls"] in ("speech", "low") else DOOR_S
            if gr < gl:
                ln = _fall_len(gr - gl, ln)
            a = bt
            sel = (t >= a - 1e-9) & (t < min(bt + ln, R["end_s"]) - 1e-9)
        g[sel] = eased(gl, gr, a, ln, sel)
    # pass 2: A37's pre-roll, eased in dB, at the speech level on the onset; the lower curve wins, so a short gap
    # rises and falls without a step
    for R in segs[1:]:
        if R["cls"] not in ("speech", "low"):
            continue
        bt = R["start_s"]
        k = min(n - 1, max(0, int(round(bt / grid_s)) - 1))
        gl, gr = float(g[k]), R["gain_db"]
        if gr >= gl - 1e-6:
            continue
        ln = _fall_len(gr - gl, PREROLL_S)
        a = bt - ln
        sel = (t >= a - 1e-9) & (t < bt - 1e-9)
        g[sel] = np.minimum(g[sel], eased(gl, gr, a, ln, sel))
    # pass 3, A60 8: an archival voice alone. The music falls out before it (linear in dB at DOOR_OUT_DB_PER_S, eased
    # in, DOOR_OUT_DEPTH_DB deep by the voice's first word: the tail is the fall itself), stays that far down through
    # it (room tone only), and comes back after it on the rise (RISE_S, eased) to what follows; the lower curve wins
    # (A60 6, the same door out, for any declared silence the score still sounds into: the music never ends by a
    # cut, whatever the performance left there; the music comes back by its own composition after such a silence)
    fall_s = DOOR_OUT_DEPTH_DB / DOOR_OUT_DB_PER_S
    doors = []
    for k, s in enumerate(segs):
        if s["cls"] != "silence":
            continue
        a, b = s["start_s"], s["end_s"]
        if not s.get("door"):
            i = _i(a)
            pre = np.asarray(kp_raw[max(0, i - 3): i], np.float64)
            kg = min(n - 1, max(0, int(round((a - 0.3) / grid_s))))
            if not len(pre) or float(lufs(pre.mean())) + float(g[kg]) <= SILENT_DBFS:
                continue                               # the music has already ended: nothing to open
        # the rate is set by the music's own level as it plays before the door (B, its loudest second of the 3 s
        # before the voice, after the automation): silence-tail times the tail from 6 dB under the closing level to
        # -60 dBFS within a 3 s look-back, so a fall from B to -60 in about 2.8 s, straight in dB, gives 1.5 s or more in A60's
        # range, whether the closing level is the bed itself (a fast fall) or a point on the fall (a slow one)
        def level_before(e: float) -> float:
            """The music's loudest second, as played (before this door), in the 3 s before ``e``."""
            j = _i(e)
            kg = np.interp(np.arange(max(0, j - 30), j) * HOP_S, t, g) if j > 0 else np.zeros(0)
            if rms_raw is not None:                    # in dBFS, as silence-tail judges it (grids' rms_db)
                pre = 10 ** ((np.asarray(rms_raw[max(0, j - 30): j], np.float64) + kg) / 10)
                to_db = SC._db
            else:                                      # K-weighted (LUFS), when only kp is given
                pre = np.asarray(kp_raw[max(0, j - 30): j], np.float64) * 10 ** (kg / 10)
                to_db = lufs
            sec = np.convolve(pre, np.ones(10) / 10, mode="valid") if len(pre) >= 10 else pre
            return float(to_db(sec.max())) if len(sec) and sec.max() > 0 else SILENT_DBFS

        # the level where the fall begins sets its rate (the gap before a voice may still be rising there), found
        # by two passes: the music's level before the silence, then before the fall that level implies
        B = level_before(a)
        for _ in range(2):
            rate = float(np.clip((B + 60.0) / 2.8, DOOR_RATE_MIN, DOOR_RATE_MAX))
            depth = float(max(DOOR_OUT_DEPTH_DB, B + 80.0))    # to -80 dBFS or under: room tone only inside
            B = min(level_before(a), level_before(a - depth / rate + 1.0))
        rate = float(np.clip((B + 60.0) / 2.8, DOOR_RATE_MIN, DOOR_RATE_MAX))   # from B to -60 in about 2.8 s:
                                                       # the closing level is the bed itself, the tail 1.7 s or more
        depth = float(max(DOOR_OUT_DEPTH_DB, B + 80.0))
        fs = depth / rate
        doors.append({"start_s": a, "end_s": b, "out_from_s": round(max(0.0, a - fs), 3),
                      "in_to_s": round(b + RISE_S, 3), "archival": bool(s.get("door")),
                      "level_dbfs": round(B, 1), "rate_db_per_s": round(rate, 2), "depth_db": round(depth, 1)})
        k0 = min(n - 1, max(0, int(round((a - fs) / grid_s))))
        g0 = float(g[k0])
        sel = (t >= a - fs - 1e-9) & (t < a - 1e-9)
        g[sel] = np.minimum(g[sel], g0 - rate * (t[sel] - (a - fs)))    # straight in dB
        low = g0 - depth                                # nothing of the music is heard
        g[(t >= a - 1e-9) & (t < b - 1e-9)] = low
        # after any door the gain comes back on the rise (the music may return by its own composition; the gain
        # must not jump 40 dB in one step: The Next Village's duck-slope release at 68.1 s, 2026-12-09)
        k1 = min(n - 1, int(round((b + RISE_S) / grid_s)))
        g1 = float(g[k1])
        sel = (t >= b - 1e-9) & (t < b + RISE_S - 1e-9)
        u = (t[sel] - b) / RISE_S
        g[sel] = np.minimum(g[sel], low + (g1 - low) * (0.5 - 0.5 * np.cos(np.pi * u)))
    rep = [{"start_s": s["start_s"], "end_s": s["end_s"], "cls": s["cls"], "chapter": s["chapter"],
            "raw_lufs": s["raw_lufs"], "short_db": round(s["need_db"] - LIFT_MAX_DB, 2)}
           for s in segs if s.get("need_db") is not None and s["need_db"] > LIFT_MAX_DB + 1e-9]
    return {"grid_s": grid_s, "gain_db": g.astype(np.float32), "segments": segs, "reperform": rep, "doors": doors}


def gain_at_rate(auto: dict, n: int, rate: int = RATE, chunk: int = 1 << 22) -> np.ndarray:
    """The automation as a linear gain per sample (``n`` samples), interpolated in dB from its grid in chunks."""
    g_db = np.asarray(auto["gain_db"], np.float64)
    grid = auto["grid_s"]
    tg = np.arange(len(g_db)) * grid
    out = np.empty(n, np.float32)
    for a in range(0, n, chunk):
        b = min(n, a + chunk)
        ts = np.arange(a, b, dtype=np.float64) / rate
        out[a:b] = (10 ** (np.interp(ts, tg, g_db) / 20)).astype(np.float32)
    return out


# --------------------------------------------------------------------------
# The lints, on the music as the mix plays it (after the automation)
# --------------------------------------------------------------------------

def _plateau(gmap: list[dict], k: int) -> tuple[float, float]:
    s = gmap[k]
    a, b = s["start_s"], s["end_s"]
    if k > 0 and (gmap[k - 1]["cls"] in ("speech", "low") or gmap[k - 1].get("door")):
        a += RISE_S
    elif k > 0:
        a += DOOR_S
    if k + 1 < len(gmap) and gmap[k + 1]["cls"] in ("speech", "low"):
        b -= PREROLL_S
    elif k + 1 < len(gmap) and gmap[k + 1].get("door"):
        b -= DOOR_OUT_DEPTH_DB / DOOR_OUT_DB_PER_S      # A60 8: the fall out before a voice alone is not the gap bed
    return a, b


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    m = np.concatenate(([0], np.asarray(mask, np.int8), [0]))
    d = np.diff(m)
    return list(zip(np.flatnonzero(d == 1).tolist(), np.flatnonzero(d == -1).tolist()))


def _mask(n: int, spans) -> np.ndarray:
    m = np.zeros(n, bool)
    for s in spans:
        a, b = (float(s["start_s"]), float(s["end_s"])) if isinstance(s, dict) else (float(s[0]), float(s[1]))
        m[max(0, _i(a)): max(0, min(n, _i(b)))] = True
    return m


def checks(music: dict, gmap: list[dict], *, auto: dict | None = None, silences=(), sources=(), voice100=None,
           chapters=(), room: dict | None = None) -> list[dict]:
    """Every A60 lint, as {rule, ok, unit, evidence}. ``music`` is ``grids`` of the music's mid as the mix plays it
    (after the automation); ``gmap`` the gap map it was automated on; ``auto`` the automation (gap-rise and bed-hold
    read its curve; the fixes name the needed lift); ``silences`` every declared silence (the screenplay's and 8.2's,
    {start_s, end_s, why}); ``sources`` a source's own sound; ``voice100`` voice activity on the 100 ms grid (the
    speech spans are voice too); ``chapters`` [{id, start_s, end_s}]; ``room`` ``grids`` of music plus ambience (the
    room-tone lint; the music alone when None)."""
    kp, rms = music["kp"], music["rms_db"]
    n = len(kp)
    st = short_term(kp)
    out = []
    reperform = {(r["start_s"], r["cls"]): r for r in (auto or {}).get("reperform", [])}

    def fix_for(s, lvl, lo, hi):
        if lvl is None:
            return "no music sounds here: score it, or declare the silence with its why"
        if lvl < lo:
            r = reperform.get((s["start_s"], s["cls"]))
            short = (lo + hi) / 2 - lvl
            return ((f"{r['short_db']:+.1f} dB past the automation's {LIFT_MAX_DB:g} dB lift: re-perform it louder in the "
                     "room (A58 --dynamics), never gain it") if r else
                    f"{short:.1f} dB under the window: the automation lifts up to {LIFT_MAX_DB:g} dB; perform it louder")
        if lvl > hi:
            return "over the window: return it to the music director (a span is never gained down past its class)"
        return None

    # A60 8: the doors around an archival silence (the fall out before it, the rise after it) are not the bed: the
    # speech beside them is judged outside them
    fall_s = DOOR_OUT_DEPTH_DB / DOOR_OUT_DB_PER_S
    door_win = ([(d["out_from_s"], d["in_to_s"]) for d in (auto or {}).get("doors", [])] if auto is not None and
                "doors" in auto else [(s["start_s"] - fall_s, s["end_s"] + RISE_S) for s in gmap if s.get("door")])
    # A60 8 "low": the automation's fall into a radio bed (A37's pre-roll, ending on its onset) and its rise after it
    # are edges, not the bed: the speech beside them is judged outside them, like a door's
    for k, s_ in enumerate(gmap):
        if s_["cls"] != "low":
            continue
        if k > 0 and gmap[k - 1]["cls"] == "speech":
            door_win.append((s_["start_s"] - LOW_EDGE_IN_S, s_["start_s"]))
        if k + 1 < len(gmap) and gmap[k + 1]["cls"] == "speech":
            # the bed rises back to speech level on A37's pre-roll, ending on the next voice's onset (inside the
            # radio's last second), or, after a breath, on the rise
            door_win.append((s_["end_s"] - PREROLL_S - 0.1, s_["end_s"] + LOW_EDGE_OUT_S))

    def outside_doors(a: float, b: float) -> tuple[float, float]:
        for d0, d1 in door_win:
            if d0 < b and d1 > a:
                if d0 <= a:
                    a = max(a, d1)
                else:
                    b = min(b, d0)
        return a, b

    # 1. the bed under speech
    for s in gmap:
        if s["cls"] != "speech" or s["dur_s"] < SPEECH_JUDGED_MIN_S:
            continue
        ja, jb = outside_doors(s["start_s"], s["end_s"])
        if jb - ja < SPEECH_JUDGED_MIN_S:
            continue                                   # all but a moment of it is the door into or out of a voice alone
        lvl = level(kp, ja, jb)
        if lvl is None:
            continue                                   # unscored speech: coverage-floor judges it
        lo, hi = BED_SPEECH_LUFS - BED_SPEECH_WINDOW_DB, BED_SPEECH_LUFS + BED_SPEECH_WINDOW_DB
        ok = lo - 1e-9 <= lvl <= hi + 1e-9
        out.append({"rule": "bed-under-speech", "ok": ok, "unit": f"speech@{s['start_s']:.1f}", "evidence": {
            "start_s": s["start_s"], "end_s": s["end_s"], "chapter": s["chapter"], "level_lufs": lvl,
            "window_lufs": [lo, hi], "under_dialogue_db": round(DIALOGUE_LUFS - lvl, 2),
            "measure": "median short-term (3 s) loudness of the music's mid as played", "fix": fix_for(s, lvl, lo, hi)}})
    # 1b. A60 8: the low bed under an archival line marked "low" (operational radio and chatter)
    for s in gmap:
        if s["cls"] != "low" or s["dur_s"] < SPEECH_JUDGED_MIN_S:
            continue
        lvl = level(kp, s["start_s"], s["end_s"])
        lo, hi = ARCHIVAL_LOW_LUFS - ARCHIVAL_LOW_WINDOW_DB, ARCHIVAL_LOW_LUFS + ARCHIVAL_LOW_WINDOW_DB
        ok = lvl is not None and lo - 1e-9 <= lvl <= hi + 1e-9
        out.append({"rule": "bed-under-archival", "ok": ok, "unit": f"low@{s['start_s']:.1f}", "evidence": {
            "start_s": s["start_s"], "end_s": s["end_s"], "chapter": s["chapter"], "level_lufs": lvl,
            "window_lufs": [lo, hi], "measure": "median short-term (3 s) loudness of the music's mid as played",
            "fix": None if ok else ("a very low bed holds under the radio: score it" if lvl is None else
                                    fix_for(s, lvl, lo, hi))}})
    # 2. the gap bed, its rise, and the hold under speech
    for k, s in enumerate(gmap):
        if s["cls"] != "gap" or s["dur_s"] < GAP_MIN_S:
            continue
        a, b = outside_doors(*_plateau(gmap, k))       # a door's fall or rise is not the gap bed
        if b - a < PLATEAU_MIN_S:
            continue                                   # too short to reach the window: the rise is judged on the curve
        lvl = level(kp, a, b)
        if lvl is None:
            continue                                   # an unscored gap: coverage-floor and declared-silence-only
        lo, hi = BED_GAP_LUFS - BED_GAP_WINDOW_DB, BED_GAP_LUFS + BED_GAP_WINDOW_DB
        ok = lo - 1e-9 <= lvl <= hi + 1e-9
        out.append({"rule": "gap-lift", "ok": ok, "unit": f"gap@{s['start_s']:.1f}", "evidence": {
            "start_s": s["start_s"], "end_s": s["end_s"], "plateau_s": [round(a, 2), round(b, 2)],
            "chapter": s["chapter"], "level_lufs": lvl, "window_lufs": [lo, hi],
            "under_dialogue_db": round(DIALOGUE_LUFS - lvl, 2), "fix": fix_for(s, lvl, lo, hi)}})
    if auto is not None:
        g, grid = np.asarray(auto["gain_db"], np.float64), auto["grid_s"]
        bad_rise, bad_hold, judged = [], [], 0
        for k, s in enumerate(gmap):
            if s["cls"] in ("speech", "low"):
                ha, hb = outside_doors(s["start_s"], s["end_s"])
                i0, i1 = int(round(ha / grid)), int(round(hb / grid))
                if i1 > i0 + 1:
                    spread = float(g[i0:i1].max() - g[i0:i1].min())
                    if spread > HOLD_TOL_DB + 1e-6:
                        bad_hold.append({"start_s": s["start_s"], "end_s": s["end_s"], "spread_db": round(spread, 2)})
            if s["cls"] == "gap" and k > 0 and gmap[k - 1]["cls"] in ("speech", "low"):
                pa, pb = _plateau(gmap, k)
                if pb < s["start_s"] + RISE_S + RISE_TOL_S:
                    continue                           # too short for the whole rise before the fall into speech
                if any(d0 < s["start_s"] + RISE_S + RISE_TOL_S and d1 > s["start_s"] for d0, d1 in door_win):
                    continue                           # a door out begins inside the rise: the door is the curve here
                i0 = int(round(s["start_s"] / grid))
                seg = g[i0: int(round(min(s["start_s"] + RISE_S + 2 * RISE_TOL_S, pb) / grid)) + 1]
                rise = seg[-1] - seg[0] if len(seg) else 0.0
                if rise <= 1.0:
                    continue                           # no rise to time: the gap's level is gap-lift's
                judged += 1
                hit = np.flatnonzero(seg >= seg[-1] - 0.1 * rise)
                took = float(hit[0] * grid) if len(hit) else None
                p10 = np.flatnonzero(seg >= seg[0] + 0.1 * rise)
                start = float(p10[0] * grid) if len(p10) else 0.0
                if took is None or took > RISE_S + RISE_TOL_S or (took - start) < 0.5 * RISE_S:
                    bad_rise.append({"start_s": s["start_s"], "rise_db": round(float(rise), 2),
                                     "took_s": None if took is None else round(took, 2)})
        out.append({"rule": "gap-rise", "ok": not bad_rise, "unit": "music", "evidence": {
            "judged": judged, "bad": bad_rise[:30], "count": len(bad_rise), "rise_s": RISE_S, "tol_s": RISE_TOL_S,
            "fix": None if not bad_rise else "the bed rises over about 1.5 s from the voice's end, eased, not a jump"}})
        out.append({"rule": "bed-hold", "ok": not bad_hold, "unit": "music", "evidence": {
            "bad": bad_hold[:30], "count": len(bad_hold), "tol_db": HOLD_TOL_DB,
            "fix": None if not bad_hold else "the bed holds still under speech: one level per speaking span"}})
    # 3. the doors
    doors = []
    for k, s in enumerate(gmap):
        if s["cls"] != "transition":
            continue
        pk = peak(kp, s["start_s"], s["end_s"])
        if pk is None:
            continue
        beside = []
        for j in range(len(gmap)):
            o = gmap[j]
            if o["cls"] == "gap" and o["dur_s"] >= GAP_MIN_S and (
                    abs(o["end_s"] - s["start_s"]) <= NEIGHBOUR_S or abs(o["start_s"] - s["end_s"]) <= NEIGHBOUR_S):
                a, b = _plateau(gmap, j)
                if b - a >= PLATEAU_MIN_S:
                    lv = level(kp, a, b)
                    if lv is not None:
                        beside.append(lv)
        ref = max(beside) if beside else BED_GAP_LUFS
        lo, hi = TRANSITION_RANGE_LUFS
        ok = lo - 1e-9 <= pk <= hi + 1e-9 and pk <= ref + TRANSITION_OVER_GAP_MAX_DB + 1e-9
        doors.append(pk)
        out.append({"rule": "transition-door", "ok": ok, "unit": f"transition@{s['start_s']:.1f}", "evidence": {
            "start_s": s["start_s"], "end_s": s["end_s"], "chapter": s["chapter"], "peak_lufs": pk,
            "range_lufs": [lo, hi], "gap_bed_lufs": ref, "gap_bed_from": "measured beside it" if beside else
            "the gap bed's target (no gap bed within 10 s)", "over_gap_db": round(pk - ref, 2),
            "max_over_gap_db": TRANSITION_OVER_GAP_MAX_DB,
            "fix": None if ok else ("perform the door louder (a transition stands above its beds)" if pk < lo else
                                    "the door is louder than its range or than 4 dB over its gap bed: return it")}})
    if doors:
        med = float(np.median(doors))
        off = [round(d - med, 2) for d in doors]
        ok = all(abs(x) <= TRANSITION_SPREAD_DB + 1e-9 for x in off)
        out.append({"rule": "transition-consistency", "ok": ok, "unit": "music", "evidence": {
            "median_lufs": round(med, 2), "offsets_db": off, "max_db": TRANSITION_SPREAD_DB,
            "fix": None if ok else "every transition within 1.5 dB of the film's median: the doors are consistent"}})
    # 4. coverage per chapter
    voice = np.zeros(n, bool)
    if voice100 is not None:
        v = np.asarray(voice100, bool)[:n]
        voice[: len(v)] = v
    speech_mask = np.zeros(n, bool)
    for s in gmap:
        if s["cls"] == "speech":
            speech_mask[_i(s["start_s"]): _i(s["end_s"])] = True
    voice |= speech_mask
    excl = (_mask(n, silences) | _mask(n, sources) | _mask(n, door_win)
            | _mask(n, [(s["start_s"], s["end_s"]) for s in gmap if s["cls"] == "low"]))   # 8: a low bed is declared
    present = st >= PRESENT_LUFS
    for ch in chapters:
        m = np.zeros(n, bool)
        m[max(0, _i(ch["start_s"])): max(0, min(n, _i(ch["end_s"])))] = True
        m &= ~excl
        for kind, sel, floor in (("voiced", m & voice, COVERAGE_VOICED), ("unvoiced", m & ~voice, COVERAGE_UNVOICED)):
            tot = int(sel.sum())
            if tot == 0:
                continue
            share = float((sel & present).sum()) / tot
            ok = share >= floor - 1e-9
            out.append({"rule": "coverage-floor", "ok": ok, "unit": f"{ch['id']}:{kind}", "evidence": {
                "chapter": ch["id"], "of": kind, "seconds": round(tot * HOP_S, 1), "share": round(share, 3),
                "min_share": floor, "present_lufs": PRESENT_LUFS, "measure": "short-term (3 s) of the music's mid",
                "fix": None if ok else "carry the bed through it, or declare the silence with its why"}})
    # 5. silence only by declaration
    quiet = (rms <= SILENT_DBFS) & ~voice & ~_mask(n, sources)
    holes = [{"start_s": round(a * HOP_S, 2), "end_s": round(b * HOP_S, 2), "dur_s": round((b - a) * HOP_S, 2)}
             for a, b in _runs(quiet & ~_mask(n, silences) & ~_mask(n, door_win))   # A60 8: its doors are declared too
             if (b - a) * HOP_S > SILENCE_MAX_S + 1e-9]
    out.append({"rule": "declared-silence-only", "ok": not holes, "unit": "music", "evidence": {
        "holes": holes[:30], "count": len(holes), "max_s": SILENCE_MAX_S, "silent_dbfs": SILENT_DBFS,
        "declared": len(list(silences)),
        "fix": None if not holes else "score it, or declare it in the screenplay: silence: intended with its why"}})
    # 6. the tail: from the last 100 ms within 6 dB of the closing level to the first at -60 dBFS or under, >= 1.5 s
    auto_doors = [d for d in (auto or {}).get("doors", []) if d.get("rate_db_per_s")]
    cuts = []
    gone = rms <= SILENT_DBFS
    k3 = int(round(TAIL_LOOK_S / HOP_S))
    for j in np.flatnonzero(gone[1:] & ~gone[:-1]).tolist():
        j += 1                                         # the music is gone from window j
        i0 = j
        while i0 > max(0, j - k3) and not gone[i0 - 1]:
            i0 -= 1                                    # the sounding stretch before it, at most 3 s back
        if j - i0 < 2:
            continue
        p = 10 ** (rms[i0:j] / 10)
        lv = SC._db(np.convolve(p, np.ones(min(10, len(p))) / min(10, len(p)), mode="same"))
        closing = float(lv.max())                      # its closing level: the loudest 1 s of its last 3 s
        if closing < TAIL_FROM_DBFS:
            continue                                   # quiet music: nothing rings out
        i = i0 + int(np.flatnonzero(rms[i0:j] >= closing - TAIL_DROP_DB)[-1])
        tail = (j - i) * HOP_S
        door = next((d for d in auto_doors if d["out_from_s"] - 0.5 <= j * HOP_S <= d["start_s"] + 0.5), None)
        if door is not None:
            # A60 8: the automation's door made this ending; its tail is read off the curve, which is exact (the
            # music's own note-to-note swing, a few dB in 100 ms, makes the measured ending shorter than it is):
            # from 6 dB under the measured closing level to -60 dBFS at the door's rate
            tail = (closing + 60.0 - TAIL_DROP_DB) / door["rate_db_per_s"]    # from 6 dB under the closing level
        if tail < TAIL_MIN_S - 1e-9:
            cuts.append({"at_s": round(i * HOP_S, 2), "tail_s": round(tail, 2), "closing_dbfs": round(closing, 1),
                         "door": door is not None})
    out.append({"rule": "silence-tail", "ok": not cuts, "unit": "music", "evidence": {
        "cuts": cuts[:30], "count": len(cuts), "from": f"the last 100 ms within {TAIL_DROP_DB:g} dB of the closing level",
        "to_dbfs": SILENT_DBFS, "min_s": TAIL_MIN_S,
        "fix": None if not cuts else "let the hall ring out: compose the ending to decay over 1.5 s or more"}})
    # 7. room tone in a declared silence, after the tail
    rr = (room or music)["rms_db"]
    loud_room = []
    for s in silences:
        a, b = (float(s["start_s"]), float(s["end_s"])) if isinstance(s, dict) else (float(s[0]), float(s[1]))
        i0, i1 = max(0, _i(a)), min(len(rr), _i(b))
        k = i0
        while k < i1 and rms[min(k, n - 1)] > SILENT_DBFS:
            k += 1                                     # the tail, still ringing
        k = max(k, min(i1, i0 + _i(TAIL_MIN_S)))
        if i1 - k < 10:
            continue                                   # under 1 s left after the tail
        p = 10 ** (rr[k:i1] / 10)
        lv = SC._db(np.convolve(p, np.ones(10) / 10, mode="valid"))
        med = round(float(np.median(lv)), 2)
        if med > ROOM_TONE_MAX_DBFS + 1e-9:
            loud_room.append({"start_s": round(a, 2), "end_s": round(b, 2), "room_dbfs": med,
                              "why": s.get("why") if isinstance(s, dict) else None})
    out.append({"rule": "room-tone", "ok": not loud_room, "unit": "music", "evidence": {
        "loud": loud_room[:30], "count": len(loud_room), "max_dbfs": ROOM_TONE_MAX_DBFS,
        "measure": "median 1 s RMS of music and ambience in each declared silence, after the tail",
        "fix": None if not loud_room else "silence is quieter than the bed: the room tone at -72 dBFS or under"}})
    return out


# --------------------------------------------------------------------------
# Declarations (A60 5): the screenplay's, with their why, and 8.2's, written by the engine
# --------------------------------------------------------------------------

def declaration_problems(play: dict) -> list[dict]:
    """``silence-declared``: every ``silence: intended`` (a shot, a part, a cue, a moment) carries a non-empty
    ``why`` and, where it states its own times, ends after it starts. Returns [{unit, problem}]."""
    out = []

    def judge(x, unit, timed):
        if x.get("silence") != "intended":
            return
        if not str(x.get("why") or "").strip():
            out.append({"unit": unit, "problem": "a declared silence states its why"})
        if timed and x.get("start_s") is not None and x.get("end_s") is not None:
            if float(x["end_s"]) <= float(x["start_s"]):
                out.append({"unit": unit, "problem": f"it ends ({x['end_s']}) before it starts ({x['start_s']})"})

    for part in play.get("parts", []):
        judge(part, part.get("id"), False)
        for s in part.get("shots", []):
            judge(s, s.get("id"), False)
        for c in part.get("cues", []):
            judge(c, c.get("id"), True)
    for c in play.get("music", []) or []:
        judge(c, c.get("id"), True)
    for m in play.get("moments", []) or []:
        judge(m, m.get("id"), True)
    return out


def auto_silences(shots: list[dict], moments, fps: float, *, card_kind=None) -> list[dict]:
    """8.2's silences, declared by the engine (A60 5): every record-is-silent card (``card_kind(shot) == "silent"``)
    and every shot or moment ({start_s, end_s}) marked ``violence: true`` (an account of violence: no music under
    it)."""
    out = []
    for s in shots:
        kind = card_kind(s) if card_kind and s.get("kind") == "card" else None
        if kind == "silent" or s.get("violence") is True:
            out.append({"start_s": round(s["f0"] / fps, 3), "end_s": round(s["f1"] / fps, 3), "why": AUTO_WHY,
                        "unit": s["id"], "auto": True})
    for m in moments or []:
        if m.get("violence") is True and m.get("start_s") is not None and m.get("end_s") is not None:
            out.append({"start_s": float(m["start_s"]), "end_s": float(m["end_s"]), "why": AUTO_WHY,
                        "unit": m.get("id"), "auto": True})
    return out


def archival_bed(ln: dict) -> str | None:
    """An archival line's bed under A60 8: ``archival_bed`` ("silence" or "low"); "silence" when it is not given (a
    person speaking: a film clip, a speech, testimony). None for a value outside ARCHIVAL_BEDS (``archival-bed``)."""
    v = ln.get("archival_bed", "silence")
    return v if v in ARCHIVAL_BEDS else None


def archival_lines(play: dict) -> list[dict]:
    """Every line that plays a real recorded voice from its source (``archival_audio`` and a clip)."""
    return [ln for part in play.get("parts", []) or [] for ln in part.get("lines", []) or []
            if isinstance(ln, dict) and ln.get("archival_audio") and ln.get("clip")]


def archival_bed_problems(play: dict) -> list[dict]:
    """``archival-bed``: every archival line resolves to one of ARCHIVAL_BEDS."""
    return [{"unit": ln.get("id"), "archival_bed": ln.get("archival_bed"),
             "problem": f"archival_bed is one of {list(ARCHIVAL_BEDS)} (or absent: silence)"}
            for ln in archival_lines(play) if archival_bed(ln) is None]


def _archival_spans(play: dict, kind: str, merge_s: float) -> list[list]:
    spans = []
    for ln in archival_lines(play):
        if archival_bed(ln) != kind or ln.get("start_s") is None or ln.get("in_s") is None or ln.get("out_s") is None:
            continue
        a = float(ln["start_s"])
        b = a + float(ln["out_s"]) - float(ln["in_s"])
        if b > a:
            spans.append([a, b, [str(ln.get("id"))]])
    spans.sort(key=lambda x: x[0])
    merged: list[list] = []
    for a, b, ids in spans:
        if merged and a - merged[-1][1] < merge_s:
            merged[-1][1] = max(merged[-1][1], b)
            merged[-1][2] += ids
        else:
            merged.append([a, b, list(ids)])
    return merged


def archival_silences(play: dict, *, declared=()) -> list[dict]:
    """A60 8 (founder 2026-12-08): an archival voice is heard alone. Every archival line whose bed is "silence" (the
    default) gets a declared silence over the span its clip plays (``start_s`` to ``start_s + out_s - in_s``), with
    ARCHIVAL_WHY and ``door: True`` (the automation's door out before it and back in after it); two closer than
    ARCHIVAL_MERGE_S are one silence, since the music would have no time to come back between them. A span already
    inside a declared silence (``declared``) is left to it."""
    out = []
    for a, b, ids in _archival_spans(play, "silence", ARCHIVAL_MERGE_S):
        if any(float(d["start_s"]) <= a + 1e-6 and float(d["end_s"]) >= b - 1e-6 for d in declared):
            continue
        out.append({"start_s": round(a, 3), "end_s": round(b, 3), "why": ARCHIVAL_WHY, "unit": "+".join(ids),
                    "auto": True, "door": True})
    return out


def archival_lows(play: dict) -> list[dict]:
    """A60 8 (founder 2026-12-08, Real World): every archival line whose bed is "low" (operational radio and chatter)
    holds a very low bed, ARCHIVAL_LOW_LUFS, painted over its clip's span (two closer than ARCHIVAL_LOW_MERGE_S are
    one); the automation enters it on the pre-roll and leaves it on the rise, like speech."""
    return [{"start_s": round(a, 3), "end_s": round(b, 3), "unit": "+".join(ids)}
            for a, b, ids in _archival_spans(play, "low", ARCHIVAL_LOW_MERGE_S)]


# --------------------------------------------------------------------------
# A60 (4) the dialogue carve (CoS 2026-12-07, after The Next Village's remix failed the phone-check: the -35 bed
# masked the words on a small speaker in 1,416 of 2,349 windows). A sidechain dynamic EQ on the music and ambience
# buses, linked across L and R, active only under speech: the intelligibility band (about 700 Hz to 5 kHz, shaped to the
# voice's own spectrum) is cut by just enough for the phone-check, at most CARVE_MAX_DB; the lows and highs are
# untouched, so the bed keeps its body and presence. bed-under-speech is judged on the broadband bed before the carve.
# --------------------------------------------------------------------------

CARVE_LO_HZ = 700.0                 # the band's lower edge (founder 2026-12-07, "arrange around the voice"): 24 dB
                                    # an octave under it, so 700 Hz to 1 kHz is in and the body under 500 Hz is kept
CARVE_HI_HZ = 5000.0                # its upper edge, 24 dB an octave over it (the highs keep their air)
CARVE_MAX_DB = 9.0                  # the deepest cut, where the shape is 1
CARVE_STEP_DB = 0.25                # the depth is searched on this grid
CARVE_SAFETY_DB = 0.5               # aimed this far over the phone-check's 15 dB
CARVE_ATTACK_S = 0.03               # keyed from the voice: in over 30 ms before a line's first word,
CARVE_RELEASE_S = 0.25              # ... out over 250 ms after its last
CARVE_GRID_S = 0.01
CARVE_FLOOR_W = 0.5                 # the band is cut at least half as deep (linear depth) as at the voice's strongest


def carve_shape(voice: np.ndarray, spans, *, max_s: float = 120.0) -> dict:
    """The carve's shape: the band (CARVE_LO_HZ to CARVE_HI_HZ, fourth-order edges) weighted by the voice's own
    long-term spectrum over its spoken spans (at most ``max_s`` of it, smoothed over a third of an octave), so the
    cut is deepest where the words are: w(f) = band(f) x (CARVE_FLOOR_W + (1 - CARVE_FLOOR_W) x S(f) / max S in the
    band). Returns {f, w, peak_hz, measured_s}."""
    nfft, hop = 8192, 4096
    f = np.fft.rfftfreq(nfft, 1.0 / RATE)
    win = np.hanning(nfft)
    acc = np.zeros(len(f))
    frames, budget = 0, int(max_s * RATE)
    for a, b in spans or []:
        i0, i1 = max(0, int(a * RATE)), min(len(voice), int(b * RATE))
        for s in range(i0, i1 - nfft + 1, hop):
            if budget <= 0:
                break
            acc += np.abs(np.fft.rfft(voice[s: s + nfft] * win)) ** 2
            frames += 1
            budget -= hop
    band = SC.butter_mag(f, CARVE_LO_HZ, 4, "high") * SC.butter_mag(f, CARVE_HI_HZ, 4, "low")
    if frames == 0 or acc.max() <= 0:
        return {"f": f, "w": band, "peak_hz": None, "measured_s": 0.0}
    k = np.maximum(1, (f * (2 ** (1 / 6) - 2 ** (-1 / 6)) / (RATE / nfft)).astype(int))   # a third of an octave
    c = np.concatenate(([0.0], np.cumsum(acc)))
    idx = np.arange(len(f))
    lo, hi = np.maximum(0, idx - k // 2), np.minimum(len(f), idx + k // 2 + 1)
    sm = (c[hi] - c[lo]) / (hi - lo)
    inb = (f >= CARVE_LO_HZ) & (f <= CARVE_HI_HZ)
    rel = sm / max(float(sm[inb].max()), 1e-30)
    w = band * (CARVE_FLOOR_W + (1 - CARVE_FLOOR_W) * np.clip(rel, 0.0, 1.0))
    return {"f": f, "w": w, "peak_hz": round(float(f[inb][np.argmax(sm[inb])]), 1),
            "measured_s": round(frames * hop / RATE, 1)}


CARVE_PRESENCE_HZ = (1000.0, 4000.0)    # the presence band (CoS 2026-12-07): the strings' harmonics that mask the words
CARVE_PRESENCE_RAMP_HZ = (150.0, 300.0)  # its edges ramp in over 1.0 to 1.15 kHz and out over 3.7 to 4.0 kHz, so it is 0
                                         # at 1 kHz and under (700 Hz to 1 kHz stays at CARVE_MAX_DB) and at 4 kHz and over
CARVE_PRESENCE_MAX_DB = 15.0             # the presence band may go this deep under speech, past the band's CARVE_MAX_DB


def presence_window(f) -> np.ndarray:
    """The presence band's weight, 0 to 1: 0 at CARVE_PRESENCE_HZ[0] and under, rising linearly over
    CARVE_PRESENCE_RAMP_HZ[0], 1 through the band, falling to 0 over CARVE_PRESENCE_RAMP_HZ[1] to CARVE_PRESENCE_HZ[1]."""
    f = np.asarray(f, np.float64)
    lo, hi = CARVE_PRESENCE_HZ
    up = np.clip((f - lo) / CARVE_PRESENCE_RAMP_HZ[0], 0.0, 1.0)
    down = np.clip((hi - f) / CARVE_PRESENCE_RAMP_HZ[1], 0.0, 1.0)
    return up * down


def _wmag(shape, part: str = "all"):
    """The carve's filter: the whole shape (``all``), its presence part (``presence``: shape x presence_window) or the
    rest (``rest``: shape x (1 - presence_window)); presence + rest = all, exactly."""
    F, W = shape["f"], shape["w"]
    if part == "all":
        return lambda f: np.interp(f, F, W, left=0.0, right=0.0)
    if part == "presence":
        return lambda f: np.interp(f, F, W, left=0.0, right=0.0) * presence_window(f)
    return lambda f: np.interp(f, F, W, left=0.0, right=0.0) * (1.0 - presence_window(f))


def carve_ladder() -> list[tuple[float, float]]:
    """The depths searched, shallowest first: the whole band together from 0 to CARVE_MAX_DB in CARVE_STEP_DB steps,
    then the presence band alone on to CARVE_PRESENCE_MAX_DB with the rest held at CARVE_MAX_DB. Each is (rest dB,
    presence dB), as cuts (0 or less)."""
    steps = [(-d, -d) for d in np.arange(0.0, CARVE_MAX_DB + 1e-9, CARVE_STEP_DB)]
    steps += [(-CARVE_MAX_DB, -d) for d in np.arange(CARVE_MAX_DB + CARVE_STEP_DB, CARVE_PRESENCE_MAX_DB + 1e-9,
                                                     CARVE_STEP_DB)]
    return [(float(a), float(b)) for a, b in steps]


def carve_depths(voice: np.ndarray, bg: np.ndarray, spans, shape: dict) -> list[dict]:
    """The carve's depth for each spoken line (``spans``: each line's first to last word), as the phone-check judges
    it (score.phone_check's windows and speech gate; ``bg`` the music and ambience as heard): the first step of
    carve_ladder that brings every speech window of the line to the phone-check's margin plus CARVE_SAFETY_DB. So the
    whole band is cut together up to CARVE_MAX_DB, and only then the presence band alone deeper, to
    CARVE_PRESENCE_MAX_DB. A line that meets the margin uncut gets 0; one that needs more than the ladder's last step
    gets it (``capped``: the music director thins the score there). One depth per line, so the bed holds still while
    a line is spoken. Returns [{start_s, end_s, gain_db (the rest of the band), presence_db, min_margin_before_db,
    min_margin_after_db, windows, capped}]."""
    lo, hi = SC.VOICE_BAND_HZ
    win, hop = int(SC.PHONE_WINDOW_S * RATE), int(SC.PHONE_WINDOW_HOP_S * RATE)
    wr, wp = _wmag(shape, "rest"), _wmag(shape, "presence")
    ladder = carve_ladder()
    c1 = np.array([1.0 - 10 ** (a / 20) for a, _ in ladder])
    c2 = np.array([1.0 - 10 ** (b / 20) for _, b in ladder])
    need = SC.PHONE_VOICE_MARGIN_DB + CARVE_SAFETY_DB

    def pb(f):
        return SC.phone_mag(f) * ((f >= lo) & (f <= hi))

    def mean_of(x, y, starts):
        return np.array([np.mean(x[s: s + win] * y[s: s + win]) for s in starts])

    out = []
    for a, b in spans or []:
        i0, i1 = max(0, int(round(a * RATE))), min(len(voice), int(round(b * RATE)))
        if i1 - i0 < RATE // 10:
            continue
        p0, p1 = max(0, i0 - RATE // 4), min(len(voice), i1 + RATE // 4)
        cut = slice(i0 - p0, i1 - p0)
        v = SC._filtered(voice[p0:p1], pb)[cut].astype(np.float64)
        A = SC._filtered(bg[p0:p1], pb)[cut].astype(np.float64)
        R1 = SC._filtered(bg[p0:p1], lambda f: pb(f) * wr(f))[cut].astype(np.float64)
        R2 = SC._filtered(bg[p0:p1], lambda f: pb(f) * wp(f))[cut].astype(np.float64)
        starts = list(range(0, max(1, len(v) - win + 1), hop)) if len(v) >= win else [0]
        pv = mean_of(v, v, starts)
        if not len(pv) or pv.max() <= 0:
            continue
        sp = pv >= np.mean(pv) * 10 ** (-SC.PHONE_SPEECH_DB / 10)
        aa, a1, a2 = mean_of(A, A, starts)[sp], mean_of(A, R1, starts)[sp], mean_of(A, R2, starts)[sp]
        r11, r22, r12 = mean_of(R1, R1, starts)[sp], mean_of(R2, R2, starts)[sp], mean_of(R1, R2, starts)[sp]
        C1, C2 = c1[:, None], c2[:, None]
        P = (aa[None, :] + C1 ** 2 * r11[None, :] + C2 ** 2 * r22[None, :] - 2 * C1 * a1[None, :]
             - 2 * C2 * a2[None, :] + 2 * C1 * C2 * r12[None, :])
        P = np.maximum(P, 1e-30)
        mins = np.min(np.minimum(10 * np.log10(np.maximum(pv[sp], 1e-30)[None, :] / P), 99.0), axis=1)
        okk = np.flatnonzero(mins >= need - 1e-9)
        k = int(okk[0]) if len(okk) else len(ladder) - 1
        out.append({"start_s": round(float(a), 3), "end_s": round(float(b), 3), "gain_db": ladder[k][0] + 0.0,
                    "presence_db": ladder[k][1] + 0.0, "min_margin_before_db": round(float(mins[0]), 1),
                    "min_margin_after_db": round(float(mins[k]), 1), "windows": int(sp.sum()), "capped": not len(okk)})
    return out


def carve_curve(depths: list[dict], duration_s: float, *, grid_s: float = CARVE_GRID_S,
                key: str = "gain_db") -> np.ndarray:
    """The carve's depth over time (dB; 0 is no cut) on ``grid_s``, of ``key`` (``gain_db``, the band, or
    ``presence_db``, the presence band): each line's depth from its first word to its last, eased in over
    CARVE_ATTACK_S before it and out over CARVE_RELEASE_S after (sine in-out); where two lines' ramps meet, the
    deeper cut wins."""
    n = int(math.ceil(duration_s / grid_s)) + 1
    t = np.arange(n) * grid_s
    g = np.zeros(n)
    for d in depths:
        depth = d.get(key, d["gain_db"])
        if depth >= 0:
            continue
        a, b = d["start_s"], d["end_s"]
        u = np.zeros(n)
        u[(t >= a) & (t <= b)] = 1.0
        pre = (t >= a - CARVE_ATTACK_S) & (t < a)
        u[pre] = 0.5 - 0.5 * np.cos(np.pi * (t[pre] - (a - CARVE_ATTACK_S)) / CARVE_ATTACK_S)
        post = (t > b) & (t <= b + CARVE_RELEASE_S)
        u[post] = 0.5 + 0.5 * np.cos(np.pi * (t[post] - b) / CARVE_RELEASE_S)
        g = np.minimum(g, depth * u)
    return g.astype(np.float32)


def apply_carve(x: np.ndarray, curve: np.ndarray, shape: dict, *, presence: np.ndarray | None = None,
                grid_s: float = CARVE_GRID_S, block_s: float = 87.0) -> np.ndarray:
    """``x`` with the carve: x - c1(t) W_rest(x) - c2(t) W_presence(x), the shape's two zero-phase parts, with
    c = 1 - 10^(depth/20) from ``curve`` (the band) and ``presence`` (the presence band; the band's curve when
    None, which is the one-depth carve exactly, since the parts sum to the shape). At depth 0 the signal is untouched
    sample for sample. Filtered in blocks with 0.5 s of context; a block with no cut is copied. The same curves on a
    bus's mid and side link it across L and R."""
    x = np.asarray(x, np.float32)
    out = x.copy()
    presence = curve if presence is None else presence
    if not len(x) or not (np.any(np.asarray(curve) < -1e-6) or np.any(np.asarray(presence) < -1e-6)):
        return out
    wr, wp = _wmag(shape, "rest"), _wmag(shape, "presence")
    tg = np.arange(len(curve)) * grid_s
    tp = np.arange(len(presence)) * grid_s
    blk, ctx = int(block_s * RATE), RATE // 2
    for a in range(0, len(x), blk):
        b = min(len(x), a + blk)
        ts = np.arange(a, b, dtype=np.float64) / RATE
        c1 = 1.0 - 10 ** (np.interp(ts, tg, curve, right=0.0) / 20)
        c2 = 1.0 - 10 ** (np.interp(ts, tp, presence, right=0.0) / 20)
        if not (np.any(c1 > 1e-6) or np.any(c2 > 1e-6)):
            continue
        lo, hi = max(0, a - ctx), min(len(x), b + ctx)
        y1 = SC._filtered(x[lo:hi], wr)[a - lo: b - lo]
        y2 = SC._filtered(x[lo:hi], wp)[a - lo: b - lo]
        out[a:b] = (x[a:b] - c1 * y1 - c2 * y2).astype(np.float32)
    return out


def carve(voice: np.ndarray, bg: np.ndarray, spans, duration_s: float) -> dict:
    """The dialogue carve for a mix: its shape (from ``voice``), each line's depths against ``bg`` (the music as
    automated plus the ambience, as heard) and the two curves, ``curve`` (the band) and ``presence``. Apply it with
    apply_carve(x, cv["curve"], cv["shape"], presence=cv["presence"]) to the music and the ambience, mid and side."""
    shape = carve_shape(voice, spans)
    depths = carve_depths(voice, bg, spans, shape)
    return {"shape": shape, "depths": depths, "curve": carve_curve(depths, duration_s),
            "presence": carve_curve(depths, duration_s, key="presence_db")}


def carve_record(cv: dict) -> dict:
    """What the journal keeps of a carve: its settings, its summary and every line's depths."""
    d = cv["depths"]
    return {"band_hz": [CARVE_LO_HZ, CARVE_HI_HZ], "max_db": CARVE_MAX_DB,
            "presence_hz": list(CARVE_PRESENCE_HZ), "presence_max_db": CARVE_PRESENCE_MAX_DB,
            "attack_s": CARVE_ATTACK_S, "release_s": CARVE_RELEASE_S, "voice_peak_hz": cv["shape"]["peak_hz"],
            "measured_s": cv["shape"]["measured_s"], "lines": len(d),
            "carved": sum(1 for x in d if x["presence_db"] < 0),
            "past_band_cap": sum(1 for x in d if x["presence_db"] < -CARVE_MAX_DB),
            "capped": sum(1 for x in d if x["capped"]),
            "deepest_db": min([x["presence_db"] for x in d] + [0.0]), "spans": d}


# --------------------------------------------------------------------------
# The command line
# --------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m studio.engine.bed", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gapmap", help="write the film's gap map and cue sheet (A60) from its plan: no mix, no frames")
    g.add_argument("film", type=Path)
    g.add_argument("--out", type=Path, default=None, help="where to write gapmap.json (default <film>/out/a60)")
    a = ap.parse_args(argv)
    from . import render as R
    from .journal import Journal
    W, H = R.frame_size(720)
    j = Journal(film=a.film.name)
    try:
        plan = R.build_plan(a.film, W=W, H=H, burn_subtitles=False, journal=j, draft=True, check=True)
    except R.Refused as e:
        print(f"bed: refused: {e}", file=sys.stderr)
        return 2
    play = json.loads((a.film / "screenplay.json").read_text(encoding="utf-8"))
    spans = [(v["start"], v["start"] + v["dur"]) for v in R.voice_lines(play, a.film)]   # whole takes, not word spans
    gm = R.a60_gap_map(plan, spans)
    out = a.out or (a.film / "out" / "a60")
    out.mkdir(parents=True, exist_ok=True)
    doc = {"contract": CONTRACT, "film": plan["slug"], "duration_s": round(plan["duration_s"], 3), "gap_map": gm,
           "cue_sheet": cue_sheet(gm),
           "summary": {c: round(sum(s["dur_s"] for s in gm if s["cls"] == c), 1) for c in CLASSES}}
    (out / "gapmap.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
    print(f"bed: {len(gm)} segments -> {out / 'gapmap.json'}; " + ", ".join(f"{k} {v} s" for k, v in doc["summary"].items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
