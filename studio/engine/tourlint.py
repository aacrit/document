"""Cinematography ticket #4: the tour lint module (GRAMMAR A49, BRAND-KIT
14d). Pure functions over a still's tour path (``cam["tour"]``, the ``tl``
dict ``studio/engine/tour.py`` builds) and its end-pose composition
(``cam["subject"]``), plus the per-film groupings (scale variety, direction
monotony) the founder-approved spec's section 4 lists as guidance.

Every check here is GUIDANCE (warn and reviewer item: pacing and framing
choice are the founder's to judge, A39, ``pacing-is-guidance``), with the one
exception the spec states: ``subject_under_text`` BLOCKS when a ``must_show``
region is still covered by an active text zone once the engine has had its
chance to steer clear of it (``tour.end_pose``'s own ``avoid``), or when the
camera is a written path (never steered, A43's rule). ``render.build_plan``
calls these functions directly (``render.a49_tour_lints``) at plan time, so
the block is live on every render, not only in the standalone CLI below
(``check_film``, a read-only, in-memory report for a film not yet rendered).

Reuse, not reimplementation (house rule): ``end_pose_composition`` reads
``tour.compose_verdict``'s own numbers (A47, ticket #2) and only adds the
borderline flag; ``lead_room_check`` reads the same verdict's ``lead_room``
and ``lead_ok``; ``phone_legibility_report`` calls ``motion.phone_legibility``
(ticket #8) rather than a second threshold; ``subject_under_text`` projects
through ``tour.project_box``/``tour.box_overlap_share``, the same geometry
``end_pose``'s steering uses. The pan and zoom speed checks are new, tighter
guides beside (not instead of) the existing outer-ceiling warnings already
in ``render.tour_lints`` (``tour-speed``, a third of the frame a second and
15% a second): ``render.a49_tour_lints`` only warns ``pan-speed-px`` and
``zoom-speed`` once ``tour-speed`` has already passed, so nothing double-warns.

The end-pose composition's borderline logic (``_BORDERLINE_BIN``,
``_borderline``) is ported from Ratio's rulebook, ``PROPORTION_BIN`` and
``borderlineIn`` (ratio/web/src/engine/rules.ts:36-51, 148-154, 250): a
measurement is binned before any rule reads it, and a value within half a
bin of a band edge is reported "borderline", never silently flipped to the
other side of the edge. The band edges here are ``motion.CINE``'s own
``golden_band`` (0.30, 0.44) and its mirror (0.56, 0.70), the same numbers
A47's ``compose_verdict`` already classifies against.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Sequence

from studio.engine import motion as M
from studio.engine import tour as T

SEVEN_SECOND_RULE_S = 7.0          # doctrine 8: a point crosses the frame no faster than this
ZOOM_CRUISE_GUIDE = 0.05           # 5%/s cruise (today's 15%/s stays the outer tour-speed ceiling)
SETTLE_MIN_S = M.CINE["settle_s"]          # 1.0 s
SETTLE_READ_MIN_S = M.CINE["settle_read_s"]  # 1.5 s for text, a face or a person
MIN_MOVE_AFTER_CUT_S = 0.5
DIRECTION_MONOTONY_MAX_RUN = 4
# `motion.CINE` is the single source for these (cinematography ticket #4; ticket #3's sheets.py reads the
# same keys, moved there out of its own module): under_text_share (the warn overlap), under_text_block_share
# (what "covered" means for a must_show region, also `tour.end_pose`'s own steering threshold), whole_share
# and detail_share (doctrine 2.2's scale bands).
SUBJECT_UNDER_TEXT_WARN_SHARE = M.CINE["under_text_share"]
SUBJECT_UNDER_TEXT_BLOCK_SHARE = M.CINE["under_text_block_share"]
SCALE_VARIETY_MIN_STILLS = 5
DOMINANT_VECTOR_MIN_FRAC = 0.02             # below this share of the window, a move reads as noise
# Ratio rules.ts:37 PROPORTION_BIN = 0.02; borderlineIn's tolerance is half of it
_BORDERLINE_BIN = 0.02


# --------------------------------------------------------------------------
# pan-speed-px, zoom-speed: the 7-second rule, derived from the plan's fps
# --------------------------------------------------------------------------


def frame_windows(tl: dict, fps: float) -> list[tuple[float, tuple]]:
    """The tour's picture-pixel windows at every rendered frame (``T.window``
    sampled through ``T.samples(tl, hz=fps)``): the same per-frame sampling
    ``render.tour_lints`` uses for ``tour-fills`` and ``tour-speed``."""
    size, aspect = tl["size"], tl["aspect"]
    return [(t, T.window(size, aspect, f["z"], f["x"], f["y"])) for t, f in T.samples(tl, hz=fps)]


def pan_speed_px(tl: dict, fps: float, *, W: int = 1920, H: int = 1080) -> dict:
    """``pan-speed-px`` (guidance, GRAMMAR A49, doctrine 8): the 7-second
    rule, "a point takes at least 7 s to cross the frame", measured on
    rendered frames at the plan's own fps. The guide is the output frame's
    span divided by ``SEVEN_SECOND_RULE_S * fps`` on each axis (about 11.4
    and 6.4 px/frame at 24p, 9.1 and 5.1 at 29.97): since every TOUR frame
    fills the output (``tour-fills``), a window-centre travel of a share
    ``f`` of the window's own width in one frame is a screen travel of
    ``f * W`` px on that frame. Returns {ok, max_h_px, max_v_px, guide_h_px,
    guide_v_px, at_h_s, at_v_s}."""
    guide_h = W / (SEVEN_SECOND_RULE_S * fps)
    guide_v = H / (SEVEN_SECOND_RULE_S * fps)
    wins = frame_windows(tl, fps)
    max_h = max_v = 0.0
    at_h = at_v = 0.0
    for (ta, a), (tb, b) in zip(wins, wins[1:]):
        if T.across_cut(ta, tb, tl.get("cuts")):
            continue                                    # A54: a hard cut inside the shot is no pan
        ww, wh = a[2] - a[0], a[3] - a[1]
        dh = abs((b[0] + b[2]) - (a[0] + a[2])) / 2.0 / ww * W if ww > 0 else 0.0
        dv = abs((b[1] + b[3]) - (a[1] + a[3])) / 2.0 / wh * H if wh > 0 else 0.0
        if dh > max_h:
            max_h, at_h = dh, tb
        if dv > max_v:
            max_v, at_v = dv, tb
    ok = max_h <= guide_h + 1e-6 and max_v <= guide_v + 1e-6
    return {"ok": ok, "max_h_px": round(max_h, 3), "max_v_px": round(max_v, 3),
            "guide_h_px": round(guide_h, 3), "guide_v_px": round(guide_v, 3),
            "at_h_s": round(at_h, 3), "at_v_s": round(at_v, 3), "fps": fps}


def zoom_speed_cruise(tl: dict, fps: float, *, guide: float = ZOOM_CRUISE_GUIDE) -> dict:
    """``zoom-speed`` (guidance, GRAMMAR A49): a cruise of 5%/s or less
    (today's 15%/s stays the outer ``tour-speed`` ceiling in
    ``render.tour_lints``). Peak scale-change rate between consecutive
    rendered frames, as ``tour.speed_report`` measures it, against the
    tighter guide."""
    wins = frame_windows(tl, fps)
    peak = 0.0
    at = 0.0
    for (ta, a), (tb, b) in zip(wins, wins[1:]):
        dt = tb - ta
        if dt <= T.EPS or T.across_cut(ta, tb, tl.get("cuts")):
            continue
        vz = abs(math.log((a[2] - a[0]) / max(b[2] - b[0], T.EPS))) / dt
        if vz > peak:
            peak, at = vz, tb
    pct = math.exp(peak) - 1.0
    return {"ok": pct <= guide + 1e-6, "zoom_per_s": round(pct, 4), "guide": guide, "at_s": round(at, 3)}


# --------------------------------------------------------------------------
# settle-before-move, min-move-after-cut
# --------------------------------------------------------------------------


def settle_before_move(tl: dict, *, kinds: dict | None = None) -> list[dict]:
    """``settle-before-move``, now "slow to a creep" (guidance, A47 principle
    5, A54): before the next leg leaves a stop, the camera has slowed to a
    creep (a creep or a short hold, never a dead stop, A54) for at least
    1.0 s (1.5 s for text, a face or a person, ``tour.settle_for``'s own
    numbers). ``kinds`` maps a hold segment's
    start time (``round(t0, 3)``) to the stop's picture-class kind
    (``"face"``, ``"person"``, ``"text"``, ...), when the caller knows it;
    unmapped stops get the plain 1.0 s floor. Only a "move" segment's own
    settle (the run of "hold"/"creep" segments immediately before it) is
    checked: the still's very first stop settles into the shot's own start,
    and the last stop settles into the cut, which A47's own ``settle_s``
    already enforces. Returns violations [{t, settle_s, required_s, kind}]."""
    kinds = kinds or {}
    segs = tl["segments"]
    out = []
    for i, g in enumerate(segs):
        if g["kind"] != "move":
            continue
        settle_s, j = 0.0, i - 1
        while j >= 0 and segs[j]["kind"] in ("hold", "creep"):
            settle_s += segs[j]["t1"] - segs[j]["t0"]
            j -= 1
        if j < 0 and i == 0:
            continue  # nothing precedes the shot's own first stop
        kind = kinds.get(round(segs[j + 1]["t0"], 3)) if j + 1 <= i - 1 else None
        required = SETTLE_READ_MIN_S if kind in T.READ_KINDS else SETTLE_MIN_S
        if settle_s < required - 1e-6:
            out.append({"t": round(g["t0"], 3), "settle_s": round(settle_s, 3), "required_s": required,
                        "kind": kind})
    return out


def min_move_after_cut(tl: dict, *, min_s: float = MIN_MOVE_AFTER_CUT_S, continues_across_cut: bool = False,
                       hz: float = 24.0) -> dict:
    """``min-move-after-cut``, now "never from rest" (guidance, A54, founder
    2026-10-18: entering mid-move replaced A49's opening settle). The still
    leaves its cut frame already moving: its first segment is not a dead
    hold and enters at a speed above zero (``v0``, ``motion.enter_moving``),
    so the framing one master frame in (``1 / hz``) differs from the cut
    frame's. Waived when the move continues one already running across the
    cut (a ``match: prev`` shot or a dissolve, the caller's own knowledge).
    ``min_s`` is kept for the evidence (A49's old floor), never applied."""
    segs = tl["segments"]
    g0 = segs[0] if segs else None
    if tl.get("rest"):
        # A59 (R-C4): A54(c) is repealed; a still may open at rest (a HOLD is a shot)
        return {"ok": True, "from_rest": bool(g0 is None or g0["kind"] == "hold"), "rule": "rest is a shot (A59)",
                "min_s": min_s}
    if g0 is None or continues_across_cut:
        return {"ok": True, "from_rest": False, "rule": "never from rest", "min_s": min_s}
    a, b = T.at(tl, 0.0), T.at(tl, min(1.0 / hz, float(tl.get("dur") or 1.0 / hz)))
    moving = any(abs(a[k] - b[k]) > 1e-9 for k in ("x", "y", "z"))
    still_seg = g0["kind"] == "hold" or all(abs(g0["a"][k] - g0["b"][k]) <= 1e-12 for k in ("x", "y", "z"))
    from_rest = not moving or still_seg or (g0.get("v0", 0.0) <= 0.0 and g0["t1"] > g0["t0"])
    # A59 (R-C4, founder 2026-12-07): A54(c) "never from rest" is repealed; a still opening at rest is a shot, so
    # this is reported, never warned
    return {"ok": True, "from_rest": from_rest, "first": g0["kind"], "v0": round(g0.get("v0", 0.0), 6),
            "rule": "rest is a shot (A59; A54(c) repealed)", "min_s": min_s}


def degenerate_stops(tl: dict) -> dict:
    """``degenerate-stops`` (guidance, A49 refined): two consecutive stops closer than the settle minimum
    (1.0 s) whose windows are near-equal (centres within 0.5% of the frame, depths within 1%:
    ``tour.degenerate_pairs``), on any path. The engine merges its own (``tour.merge_degenerate``) where every
    truth guarantee holds, so a pair here is a written ``camera`` path's, or one the merge had to keep."""
    pairs = T.degenerate_pairs(tl["stops"], tl["size"], tl["aspect"])
    return {"ok": not pairs, "pairs": pairs, "gap_s": T.DEGENERATE_GAP_S, "centre": T.DEGENERATE_CENTRE,
            "z": T.DEGENERATE_Z}


# --------------------------------------------------------------------------
# end-pose-composition (Ratio's band table and borderline logic), lead-room
# --------------------------------------------------------------------------


def _composition_band_edges() -> tuple[float, float, float, float]:
    lo, hi = M.CINE["golden_band"]
    return (lo, hi, 1.0 - hi, 1.0 - lo)


def _borderline(v: float, *, bin_size: float = _BORDERLINE_BIN) -> bool:
    """Ratio ``borderlineIn`` (rules.ts:152-154): within half a bin of a band
    edge. ``golden_band``'s own edges (0.30, 0.44, 0.56, 0.70) are Ratio's
    ``PROPORTION_BANDS`` edges exactly (golden covers 0.30-0.44, halves
    0.44-0.56, golden-long 0.56-0.70)."""
    half = bin_size / 2.0
    return any(abs(v - e) < half for e in _composition_band_edges())


def end_pose_composition(verdict: dict) -> dict:
    """``end-pose-composition`` (guidance, A47 principle 6, GRAMMAR A49):
    reuses ``tour.compose_verdict``'s own numbers unchanged (``verdict`` is
    that dict, or ``cam["subject"]["last"]``/``["stop"]``, A47 already
    computes one per stop) and adds a borderline flag per axis that has
    room: a subject centre (``subject_x``/``subject_y``) within half a bin
    (0.01) of a band edge is reported borderline, never flipped to another
    verdict (Ratio's law 2). Returns ``verdict`` plus ``borderline`` and
    ``borderline_axes``."""
    axes = []
    for axis, room_key, val_key in (("x", "room_x", "subject_x"), ("y", "room_y", "subject_y")):
        if verdict.get(room_key) and val_key in verdict and _borderline(verdict[val_key]):
            axes.append(axis)
    return dict(verdict, borderline=bool(axes), borderline_axes=axes)


def lead_room_check(verdict: dict) -> dict:
    """``lead-room`` (guidance, A47 principle 6): room ahead on the facing
    axis at least the room behind. Surfaces ``compose_verdict``'s own
    ``lead_room``/``room_behind``/``lead_ok`` (computed only when the
    subject faces left or right) as a named lint, rather than a second
    measurement."""
    if "lead_ok" not in verdict:
        return {"ok": True, "applies": False}
    behind = verdict.get("room_behind")
    ratio = (verdict["lead_room"] / behind) if behind else None
    return {"ok": bool(verdict["lead_ok"]), "applies": True, "lead_room": verdict.get("lead_room"),
            "room_behind": behind, "ratio": ratio}


# --------------------------------------------------------------------------
# subject-under-text: BLOCK only for a covered must_show region
# --------------------------------------------------------------------------


LIVE_TEXT_ZONES = ("LT", "SUB")


def is_live_text(span: dict) -> bool:
    """A51: a text span that is live text over the picture (a lower third
    or a subtitle cue), not the always-on class glyph."""
    return str(span.get("zone") or "").upper() in LIVE_TEXT_ZONES


def subject_under_text(wins: Sequence[tuple], subject_box: tuple, size, *, text_spans: Sequence[dict],
                        is_face: bool = False, must_show: bool = False,
                        warn_share: float = SUBJECT_UNDER_TEXT_WARN_SHARE,
                        block_share: float = SUBJECT_UNDER_TEXT_BLOCK_SHARE) -> dict:
    """``subject-under-text`` (section 4): overlap of a subject or
    ``must_show`` box (picture fractions) with the LT, subtitle, overlay or
    mark zone while that zone is on screen (``text_spans``:
    ``[{"zone", "id", "box" (frame fractions), "t0", "t1"}]``; ``id`` names
    the lower third or the subtitle cue this span came from, for the
    report). GUIDANCE at ``warn_share`` (10% overlap); BLOCK only when
    ``must_show`` is true and the overlap reaches ``block_share``
    (effectively covered: a burned caption or a must-show region a viewer
    cannot read, A0's truth guard, not a pacing choice).

    ``is_face`` (A51, section 4's "faces never"; under A49 a face was not
    checked at all): a face is judged against the live text only, the
    lower thirds and subtitle cues (``LIVE_TEXT_ZONES``; the class glyph
    is not live text), and reads as under it at any overlap past
    ``CINE["face_under_text_share"]`` (0: never); a ``must_show`` face
    blocks at that same overlap."""
    if is_face:
        warn_share = block_share = M.CINE["face_under_text_share"] + 1e-6
        text_spans = [sp for sp in text_spans if is_live_text(sp)]
    worst, worst_at, worst_zone, worst_cue = 0.0, None, None, None
    for t, win in wins:
        active = [sp for sp in text_spans if sp["t0"] - 1e-9 <= t <= sp["t1"] + 1e-9]
        if not active:
            continue
        fb = T.project_box(size, win, subject_box)
        if fb is None:
            continue
        for sp in active:
            share = T.box_overlap_share(fb, sp["box"])
            if share > worst:
                worst, worst_at, worst_zone, worst_cue = share, t, sp.get("zone"), sp.get("id")
    block = must_show and worst >= block_share - 1e-9
    ok = worst < warn_share - 1e-9
    return {"ok": ok, "block": block, "max_overlap": round(worst, 4), "at_s": worst_at, "zone": worst_zone,
            "cue": worst_cue}


def face_under_text(wins: Sequence[tuple], faces: Sequence[dict], size, *, text_spans: Sequence[dict]) -> list[dict]:
    """A51 (``face-under-text``): every located face (``tour.face_boxes``)
    that some frame puts under a live lower third or subtitle cue while it
    is up, at any overlap (``subject_under_text`` with ``is_face``). Returns
    one row per such face: {name, src, must_show, max_overlap, at_s, zone,
    cue}; empty when every face is clear."""
    rows = []
    for f in faces:
        r = subject_under_text(wins, f["box"], size, text_spans=text_spans, is_face=True,
                               must_show=bool(f.get("must_show")))
        if not r["ok"]:
            rows.append({"name": f.get("name"), "src": f.get("src"), "must_show": bool(f.get("must_show")),
                         **{k: r[k] for k in ("max_overlap", "at_s", "zone", "cue")}})
    return rows


# --------------------------------------------------------------------------
# direction-monotony
# --------------------------------------------------------------------------


def dominant_vector(tl: dict, *, min_frac: float = DOMINANT_VECTOR_MIN_FRAC) -> str | None:
    """The still's net move direction (A47 principle 7: "direction is where
    the subject is"), from its first stop to its last, on whichever axis
    travelled more of the window; ``None`` for a hold, a creep-only pass, or
    a net move under ``min_frac`` of the window (noise, not a direction)."""
    size, aspect = tl["size"], tl["aspect"]
    stops = tl["stops"]
    if len(stops) < 2:
        return None
    a, b = stops[0], stops[-1]
    wa = T.window(size, aspect, a["z"], a["x"], a["y"])
    wb = T.window(size, aspect, b["z"], b["x"], b["y"])
    ww, wh = wa[2] - wa[0], wa[3] - wa[1]
    fx = ((wb[0] + wb[2]) - (wa[0] + wa[2])) / 2.0 / ww if ww > 0 else 0.0
    fy = ((wb[1] + wb[3]) - (wa[1] + wa[3])) / 2.0 / wh if wh > 0 else 0.0
    if max(abs(fx), abs(fy)) < min_frac:
        return None
    return ("right" if fx > 0 else "left") if abs(fx) >= abs(fy) else ("down" if fy > 0 else "up")


def direction_monotony(vectors: Sequence[str | None], *, max_run: int = DIRECTION_MONOTONY_MAX_RUN) -> list[dict]:
    """``direction-monotony`` (guidance, A47 principle 7): more than
    ``max_run`` consecutive stills (skipping the ``None`` of a hold) with the
    same dominant vector warns, so no meaning arrives by accident. Returns
    [{start, len, direction}] for each run over the limit."""
    out, i, n = [], 0, len(vectors)
    while i < n:
        v = vectors[i]
        j = i
        while j < n and vectors[j] == v:
            j += 1
        if v is not None and j - i > max_run:
            out.append({"start": i, "len": j - i, "direction": v})
        i = j
    return out


# --------------------------------------------------------------------------
# scale-variety, wide-before-detail (doctrine 2 and 3: window share derives scale)
# --------------------------------------------------------------------------


def scale_of_share(share: float) -> str:
    """Doctrine 2.2 (``motion.CINE["whole_share"]``/``["detail_share"]``):
    WHOLE shows 0.8 or more of the picture, FIELD 0.4 to 0.8, DETAIL 0.4 or
    less. Derived from the end pose's shown share (``compose_verdict``'s
    ``shown``), so an authored ``scale`` field (A43's schema) can be checked
    against this rather than trusted blind."""
    if share >= M.CINE["whole_share"] - 1e-9:
        return "whole"
    if share <= M.CINE["detail_share"] + 1e-9:
        return "detail"
    return "field"


def scale_variety(chapters: dict, *, min_stills: int = SCALE_VARIETY_MIN_STILLS) -> list[dict]:
    """``scale-variety`` (guidance, doctrine 2): every chapter of
    ``min_stills`` or more stills carries at least one WHOLE and one DETAIL.
    ``chapters`` maps a chapter id to its ordered list of still scales
    (``None`` where a still has no tour). Returns the chapters that miss
    either."""
    out = []
    for cid, scales in chapters.items():
        scales = [s for s in scales if s]
        if len(scales) < min_stills:
            continue
        has_whole, has_detail = "whole" in scales, "detail" in scales
        if not (has_whole and has_detail):
            out.append({"chapter": cid, "count": len(scales), "has_whole": has_whole, "has_detail": has_detail})
    return out


def wide_before_detail(scales: Sequence[str | None], *, declared_reveal: Sequence[bool] | None = None) -> list[dict]:
    """``wide-before-detail`` (guidance, doctrine 3): no DETAIL on a picture
    not already seen wider (WHOLE or FIELD) earlier in the same showing
    (``scales``, one picture's stills in viewing order), unless that still
    declares a reveal. Returns [{index}] for each violation."""
    declared_reveal = declared_reveal or [False] * len(scales)
    out, seen_wide = [], False
    for i, sc in enumerate(scales):
        if sc == "detail" and not seen_wide and not declared_reveal[i]:
            out.append({"index": i})
        if sc in ("whole", "field"):
            seen_wide = True
    return out


# --------------------------------------------------------------------------
# phone-legibility: reused, not reimplemented (ticket #8, motion.phone_legibility)
# --------------------------------------------------------------------------


def phone_legibility_report(width: int = 1920, height: int = 1080, *, extra: dict | None = None) -> dict:
    """``phone-legibility`` (guidance only; founder ruling, 2026-10-17: the
    primary target is 1080p, and phone legibility never drives framing or
    size). This module adds no new threshold: it calls
    ``motion.phone_legibility`` (ticket #8's 693 px landscape measure,
    already journaled by ``render.phone_legibility_lint``) so the CLI's
    per-run report can show it beside the tour lints."""
    rows = M.phone_legibility(width, height, extra=extra)
    small = [r for r in rows if not r["ok"]]
    return {"ok": not small, "rows": rows, "under": small, "phone_width_px": M.PHONE["width_px"],
            "min_px": M.PHONE["min_px"]}


# --------------------------------------------------------------------------
# Per-still and per-film wiring (the CLI)
# --------------------------------------------------------------------------


def continues_across_cut(cam: dict, s: dict) -> bool:
    """Whether this still's first move carries one already running across
    the cut (A49's ``min-move-after-cut`` exemption): its first stop says
    ``match: "prev"`` (A47), or the shot's own transition in is a dissolve.
    The single source ``render.a49_tour_lints`` and this module's
    ``check_film`` both read, so the CLI and the live plan never drift."""
    tl = cam.get("tour") or {}
    stops = tl.get("stops") or [{}]
    return stops[0].get("match") == "prev" or (s.get("transition_in") or {}).get("type") == "dissolve"


# --------------------------------------------------------------------------
# dissolve-rule (guidance, GRAMMAR A53, cinematography ticket #9): doctrine
# 2.9's "three joints" for the dissolve, "the same subject, same mark class,
# under one continuous reading, matched position"
# --------------------------------------------------------------------------

DISSOLVE_MATCH_TOL = M.CINE["dissolve_match_tol"]       # ~5% of the frame (doctrine 2.9)
DISSOLVE_BUDGET_S = M.CINE["dissolve_budget_s"]         # about one dissolve every this many seconds


def _dissolve_subject_name(item: dict, box) -> str | None:
    """A name for a still's subject, when the ledger names one: the ``roi``
    or ``people`` entry whose box is the subject's own box (``tour.
    resolve_subject``'s, by exact match, since that is where the box came
    from). None for a subject with no box (``whole``, a bare ``focus``) or
    one the ledger never named (the rulebook's own ``subject`` ROI is
    always named "subject", never a person)."""
    if box is None:
        return None
    for coll in (item.get("roi"), item.get("people")):
        if not isinstance(coll, list):
            continue
        for r in coll:
            if not isinstance(r, dict) or not r.get("name") or r.get("name") == "subject":
                continue
            rb = T.roi_box(r)
            if rb is not None and all(abs(a - b) <= 1e-6 for a, b in zip(rb, box)):
                return r["name"]
    return None


def _spans_join(lines: Sequence[dict], lo: float, hi: float) -> bool:
    """Whether one narration or testimony line (``render.tour_lines``'s own
    shape, ``{start, dur, ...}`` in film seconds, a take's measured length
    or an estimate) covers the whole overlap window ``[lo, hi]``: doctrine
    2.9's "one continuous reading" carrying the viewer across the join."""
    return any(float(ln["start"]) - 1e-6 <= lo and float(ln["start"]) + float(ln["dur"]) + 1e-6 >= hi
               for ln in lines or [])


def dissolve_join(prev: dict, s: dict, lines: Sequence[dict] | None = None) -> dict:
    """``dissolve-rule`` for one dissolve, ``s`` joined to the ``prev`` shot
    before it, against doctrine 2.9: the same mark class (also a BLOCK
    elsewhere, ``dissolve-same-class``, GRAMMAR 4.4; restated here since
    this check, and the standalone report ``check_film``, never depends on
    a full plan having already refused for it), the same picture class and
    named subject where the ledger names one, a narration line spanning the
    join, and the position match ``render.match_prev`` already tried,
    within ``DISSOLVE_MATCH_TOL`` of the frame. Returns ``{ok, reasons}``;
    never blocks (pacing and the story's own joints are the founder's to
    judge, A39)."""
    reasons: list[str] = []
    if prev.get("mark") != s.get("mark"):
        reasons.append(f"mark class differs: {prev.get('mark')} into {s.get('mark')}")
    pi, si = prev.get("_item") or {}, s.get("_item") or {}
    pcls, scls = pi.get("class"), si.get("class")
    if pcls and scls and pcls != scls:
        reasons.append(f"picture class differs: {pcls} into {scls}")
    psub, ssub = (prev.get("_cam") or {}).get("subject") or {}, (s.get("_cam") or {}).get("subject") or {}
    pname, sname = _dissolve_subject_name(pi, psub.get("box")), _dissolve_subject_name(si, ssub.get("box"))
    if pname is not None and sname is not None and pname != sname:
        reasons.append(f"subject differs: {pname!r} into {sname!r}")
    elif psub.get("kind") and ssub.get("kind") and psub["kind"] != ssub["kind"] and "whole" not in (
            psub["kind"], ssub["kind"]):
        reasons.append(f"subject kind differs: {psub['kind']} into {ssub['kind']}")
    lo, hi = float(s.get("start_s", 0.0)), float(prev.get("end_s", 0.0))
    if hi > lo and not _spans_join(lines or [], lo, hi):
        reasons.append("no narration line spans the join: not one continuous reading")
    err = ssub.get("match_error")
    if err is not None and err > DISSOLVE_MATCH_TOL + 1e-9:
        reasons.append(f"subject position differs by {err:.3f} of the frame, over {DISSOLVE_MATCH_TOL:g}")
    return {"ok": not reasons, "reasons": reasons}


def dissolve_budget(shots: Sequence[dict]) -> dict:
    """The film-level dissolve budget (doctrine 2.9, "about one per three
    minutes"): a warning only (pacing is guidance, A39). ``shots`` in film
    order, each with ``end_s`` and ``transition_in``."""
    n = sum(1 for s in shots if (s.get("transition_in") or {}).get("type") == "dissolve")
    total_s = float(shots[-1]["end_s"]) if shots else 0.0
    budget = math.ceil(total_s / DISSOLVE_BUDGET_S) if total_s > 0 else 0
    return {"ok": n <= budget, "count": n, "minutes": round(total_s / 60.0, 2), "budget": budget,
            "per_s": DISSOLVE_BUDGET_S}


def move_row(cam: dict) -> dict:
    """A54's per-still report: the move the chooser asked for and why, what was drawn (MOVE or CUT-IN, and a
    fallback's reason), the end window's and the deepest window's measured share of the picture, and the
    first and last stops."""
    tl = cam.get("tour") or {}
    size, aspect = tl.get("size"), tl.get("aspect")
    chosen = cam.get("move") or {}

    def share(z):
        fw, fh = T.fill_window(size, aspect)
        return round(fw * fh / (size[0] * size[1]) / (z * z), 3)

    stops = tl.get("stops") or []
    ci = cam.get("cut_in")
    return {"chosen": chosen.get("move"), "variant": chosen.get("variant"), "why": chosen.get("why"),
            "variety": chosen.get("variety"), "drawn": cam.get("macro"), "coverage": "CUT-IN" if ci else "MOVE",
            "cut_in": ci, "fell_back": cam.get("move_why"),
            "end_share": share(stops[-1]["z"]) if stops and size else None,
            "deep_share": share(tl["z_max"]) if size else None,
            "first": {k: round(stops[0][k], 3) for k in ("x", "y", "z")} if stops else None,
            "last": {k: round(stops[-1][k], 3) for k in ("x", "y", "z")} if stops else None}


def check_still(s: dict, cam: dict, size, *, fps: float, text_spans: Sequence[dict] | None = None,
                 must_show_boxes: Sequence[dict] | None = None, settle_kinds: dict | None = None,
                 continues_across_cut: bool = False, faces: Sequence[dict] | None = None) -> dict:
    """Every GUIDANCE tour lint, plus ``subject-under-text``'s one BLOCK
    case, for one TOUR still. Returns a per-still dict with ``warnings`` and
    ``blocks`` naming which lints fired. ``faces`` (A51, ``tour.face_boxes``):
    a face under live text is ``face-under-text``, a warning in this report
    (the live plan journals it as a reviewer item on an engine path, a
    warning on a written one, and blocks only a written path over a
    ``must_show`` face)."""
    out = {"id": s.get("id")}
    tl = cam.get("tour")
    if not tl:
        return out
    warnings: list[str] = []
    blocks: list[str] = []
    out.update(move_row(cam))

    out["pan"] = pan_speed_px(tl, fps)
    if not out["pan"]["ok"]:
        warnings.append("pan-speed-px")
    out["zoom"] = zoom_speed_cruise(tl, fps)
    if not out["zoom"]["ok"]:
        warnings.append("zoom-speed")
    out["settle"] = settle_before_move(tl, kinds=settle_kinds)
    if out["settle"]:
        warnings.append("settle-before-move")
    out["min_move"] = min_move_after_cut(tl, continues_across_cut=continues_across_cut)
    if not out["min_move"]["ok"]:
        warnings.append("min-move-after-cut")
    out["degenerate"] = degenerate_stops(tl)
    if not out["degenerate"]["ok"]:
        warnings.append("degenerate-stops")

    sub = cam.get("subject") or {}
    verdict = sub.get("last")
    share = None
    if verdict is not None:
        out["composition"] = end_pose_composition(verdict)
        if out["composition"]["borderline"]:
            warnings.append("end-pose-composition:borderline")
        out["lead_room"] = lead_room_check(verdict)
        if out["lead_room"]["applies"] and not out["lead_room"]["ok"]:
            warnings.append("lead-room")
        share = verdict.get("shown")
    out["scale"] = scale_of_share(share) if share is not None else None
    out["direction"] = dominant_vector(tl)

    box, is_face = sub.get("box"), sub.get("kind") == "face"
    spans = list(text_spans or [])
    if box is not None and spans:
        r = subject_under_text([(t, w) for t, w in frame_windows(tl, fps)], box, size, text_spans=spans,
                                is_face=is_face, must_show=False)
        out["subject_under_text"] = r
        if not r["ok"]:
            warnings.append("subject-under-text")
    if must_show_boxes and spans:
        rows = []
        for ms in must_show_boxes:
            r = subject_under_text([(t, w) for t, w in frame_windows(tl, fps)], ms["box"], size, text_spans=spans,
                                    is_face=ms.get("kind") == "face", must_show=True)
            r["name"] = ms.get("name")
            rows.append(r)
            if r["block"]:
                blocks.append(f"subject-under-text:{ms.get('name')}")
            elif not r["ok"]:
                warnings.append(f"subject-under-text:{ms.get('name')}")
        out["must_show_under_text"] = rows
    if faces and spans:
        rows = face_under_text([(t, w) for t, w in frame_windows(tl, fps)], faces, size, text_spans=spans)
        out["face_under_text"] = rows
        warnings += [f"face-under-text:{r['name']}" for r in rows]

    out["warnings"], out["blocks"] = warnings, blocks
    return out


def check_film(film: Path, *, W: int = 1920, H: int = 1080, skip_sound_lints: bool = False) -> dict:
    """The tour lints over a whole film's screenplay, planned in memory
    (``sheets.plan_stills``, ticket #3: ``write_overlays=False``, the clip
    caches redirected away from the film folder, so this read-only report
    writes nothing into it; ``--skip-sound-lints`` drops music cues in
    memory the same way the contact-sheet tool does, so this CLI runs before
    a score is settled). Groups stills by chapter (``s["_part"]``, the
    screenplay's own part id) for ``scale-variety`` and runs
    ``direction-monotony`` over the stills in viewing order. ``subject-under-text``
    is checked against the film's own lower thirds (``plan["lower_thirds"]``,
    already clipped the way A16 draws them) and subtitle cues
    (``play["subtitle_source"]``, read fresh since ``burn_subtitles`` is
    false here: a soft caption is still the viewer's own on-screen text over
    the SUB band) plus the always-on class glyph. This mirrors
    ``render.a49_tour_lints``, which runs the same check live in
    ``build_plan`` (this CLI is the standalone report; the live check is
    what actually blocks a render)."""
    import json as json_mod

    from PIL import Image

    from studio.engine import journal as J
    from studio.engine import sheets as SH

    journal = J.Journal(film=f"tourlint-{Path(film).name}")
    plan = SH.plan_stills(Path(film), journal, skip_sound_lints=skip_sound_lints)
    fps = float(plan["fps"])
    play_raw = json_mod.loads((Path(film) / "screenplay.json").read_text(encoding="utf-8"))

    zone_timeline = [{"t0": lt["start"], "t1": lt["end"], "zone": "LT", "box": M.ZONES["LT"], "id": lt.get("id")}
                     for lt in plan.get("lower_thirds", [])]
    for c in play_raw.get("subtitle_source") or []:
        if not isinstance(c, dict):
            continue
        try:
            a, b = float(c["start_s"]), float(c["end_s"])
        except (KeyError, TypeError, ValueError):
            continue
        if b > a:
            zone_timeline.append({"t0": a, "t1": b, "zone": "SUB", "box": M.ZONES["SUB"], "id": c.get("ref")})

    stills = [s for s in plan["shots"] if s["kind"] in ("archive_still", "drawn")
              and s.get("_item", {}).get("_path") and s.get("_cam", {}).get("tour")]
    per_still, chapters, vectors = [], {}, []
    for s in stills:
        cam = s["_cam"]
        with Image.open(s["_item"]["_path"]) as im:
            size = im.size
        shot_a, shot_b = float(s["start_s"]), float(s["start_s"]) + float(s["_dur"])
        text_spans = [{"zone": "glyph", "id": None, "box": M.MARK_GLYPH_ZONE, "t0": 0.0, "t1": float(s["_dur"])}]
        text_spans += [{"zone": z["zone"], "id": z["id"], "box": z["box"], "t0": max(0.0, z["t0"] - shot_a),
                        "t1": min(float(s["_dur"]), z["t1"] - shot_a)} for z in zone_timeline
                       if z["t0"] < shot_b and z["t1"] > shot_a]
        must_show = [{"name": r.get("name"), "box": T.roi_box(r), "kind": r.get("kind")}
                     for r in T.must_show_regions(s.get("_item") or {})]
        row = check_still(s, cam, size, fps=fps, text_spans=text_spans, must_show_boxes=must_show,
                          settle_kinds=cam.get("settle_kinds"), continues_across_cut=continues_across_cut(cam, s),
                          faces=T.face_boxes(s.get("_item") or {}))
        per_still.append(row)
        chapters.setdefault(s.get("_part"), []).append(row.get("scale"))
        vectors.append(row.get("direction"))

    return {"film": str(film), "fps": fps, "still_count": len(per_still), "stills": per_still,
            "scale_variety": scale_variety(chapters), "direction_monotony": direction_monotony(vectors),
            "phone_legibility": phone_legibility_report(W, H),
            "blocks": [b for row in per_still for b in row["blocks"]]}


def _text_detail(row: dict) -> str:
    """``LT``/``SUB`` and the cue's own id, for a ``subject-under-text``
    finding, named instead of the generic tag (the reviewer's own ask:
    "name the zone, and the cue")."""
    out = []
    sub = row.get("subject_under_text")
    if sub and sub.get("zone") not in (None, "glyph"):
        out.append(f"subject-under-text[{sub['zone']}{'/' + str(sub['cue']) if sub.get('cue') else ''} "
                   f"{sub['max_overlap']:.0%} @{sub['at_s']:.2f}s]")
    for ms in row.get("must_show_under_text") or []:
        if ms.get("zone") not in (None, "glyph") and (ms.get("block") or ms["max_overlap"] > 0):
            out.append(f"subject-under-text:{ms.get('name')}[{ms['zone']}{'/' + str(ms['cue']) if ms.get('cue') else ''} "
                       f"{ms['max_overlap']:.0%} @{ms['at_s']:.2f}s]")
    return " ".join(out)


def _print_report(report: dict) -> None:
    print(f"tourlint: {report['film']} ({report['still_count']} toured stills, fps {report['fps']:.3f})")
    for row in report["stills"]:
        tag = " ".join(w for w in (row.get("warnings") or []) if not w.startswith("subject-under-text"))
        detail = _text_detail(row)
        blk = " ".join(f"BLOCK:{b}" for b in row.get("blocks") or [])
        print(f"  {row['id']:>6}  scale={row.get('scale')!s:<7} dir={row.get('direction')!s:<6} "
             f"{tag} {detail} {blk}".rstrip())
        if row.get("drawn") is not None:
            print(f"          move={row.get('chosen')}/{row.get('variant')} drawn={row.get('drawn')} "
                  f"{row.get('coverage')} end={row.get('end_share')} deep={row.get('deep_share')} "
                  f"first={row.get('first')} last={row.get('last')} why={row.get('why')!r}"
                  + (f" variety={row['variety']!r}" if row.get("variety") else "")
                  + (f" cut_in={row['cut_in']['reason']!r}" if row.get("cut_in") else "")
                  + (f" fell_back={row['fell_back']!r}" if row.get("fell_back") else ""))
    if report["scale_variety"]:
        for row in report["scale_variety"]:
            print(f"  scale-variety: chapter {row['chapter']} ({row['count']} stills) "
                  f"whole={row['has_whole']} detail={row['has_detail']}")
    for row in report["direction_monotony"]:
        print(f"  direction-monotony: {row['len']} stills {row['direction']} from #{row['start']}")
    if not report["phone_legibility"]["ok"]:
        for r in report["phone_legibility"]["under"]:
            print(f"  phone-legibility: {r['element']} {r['px']:.1f}px < {report['phone_legibility']['min_px']}px")
    if report["blocks"]:
        print(f"BLOCK: {len(report['blocks'])} finding(s): {report['blocks']}")
    else:
        print("no BLOCK findings")


def main(argv: Sequence[str] | None = None) -> int:
    import argparse
    import json as json_mod

    ap = argparse.ArgumentParser(description="Cinematography ticket #4: tour lints, read-only, no render.")
    ap.add_argument("--check", required=True, type=Path, metavar="FILM_DIR", help="a film's folder")
    ap.add_argument("--json", type=Path, help="also write the full report as JSON")
    ap.add_argument("--skip-sound-lints", action="store_true",
                    help="drop the music cues in memory (never written), as the contact-sheet tool does, so this "
                         "runs before a score is settled")
    args = ap.parse_args(argv)

    report = check_film(args.check, skip_sound_lints=args.skip_sound_lints)
    _print_report(report)
    if args.json:
        args.json.write_text(json_mod.dumps(report, indent=2, default=str), encoding="utf-8")
    return 1 if report["blocks"] else 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
