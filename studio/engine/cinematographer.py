"""A59: the content-aware rostrum cinematographer (founder rulings 2026-12-07; Fable's Plan 2).

    python -m studio.engine.cinematographer plan <film dir> [--json <report>]     the shot list, no render
    python -m studio.engine.cinematographer migrate <film dir> [--write]          retire FILL (R-C8)

For every still the screenplay leaves to the engine (no authored ``camera`` path, no authored ``move``, no
preset other than HOLD, not a fill exception), the planner reads the picture's regions (``studio.engine.regions``:
faces, text, saliency, objects; the ledger's people and regions, A43/A45) against the words spoken over it
(word-timed) and writes one shot in Ken Burns's vocabulary:

- **size**: WIDE (z <= 1.1 of the fill), MEDIUM (1.3 to 1.8), CLOSE (>= 2.0 on a face or an object; a face never
  past its cap, A43/A54(d), so a face's "close" reads MEDIUM), INSERT (on text).
- **HOLD** is a shot (R-C4: A54(c) "never from rest" is repealed). It is the default whenever the sentence
  names nothing in the picture: the camera rests on the composition's own centre (its people, else its salient
  core), and a portrait-shaped picture rests at the end that holds its face.
- **ONE move with a named motive** otherwise, arriving on the word (R-C1, R-C5): ESTABLISH (a place named: the
  wide arrives on it), ARRIVE (a person, an object or text named: the push lands on the word), REVEAL (the
  picture must be seen end to end, or a portrait tilts to its face), FOLLOW (a second region named later, the
  camera carried on to it in the same direction), LEAVE (the chapter's last still pulls back off its subject
  into the cut). Two legs at most (R-C3); a third only from an authored ``camera``. No double-back (R-C2): a
  path whose direction turns by more than 120 degrees fails. A move starts and ends eased, from rest to rest.
- **The writer's override** is ``subject_at`` ({at, line?, region?}), needed only for an ambiguous still: two or
  more faces and a name in the line that the ledger does not bind (R-C9: the camera then holds WIDE and
  ``cine-ask-writer`` names the shot).

Pure: no I/O but ``main``. ``render.build_plan`` calls ``plan_film`` once, before any camera is drawn;
``render.still_camera`` draws each plan's stops (``macro`` CINE) on the rostrum curve with ``rest`` holds, and
``grammar_lints`` judges the drawn path. Every truth guard of A7/A41/A43 still runs on the drawn path; the planner
itself only ever proposes paths that show every located person and, when someone is unlocated, the whole picture.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from studio.engine import motion as M
from studio.engine import tour as T

PLAN_VERSION = "1"
SIZES = ("WIDE", "MEDIUM", "CLOSE", "INSERT")
MOTIVES = ("ESTABLISH", "ARRIVE", "REVEAL", "FOLLOW", "LEAVE")
SHOTS = ("HOLD", "MOVE")
WIDE_MAX = 1.1                    # R-C6
MEDIUM_BAND = (1.3, 1.8)
CLOSE_MIN = 2.0
WIDE_MIN_S = 3.0                  # R-C6 duration floors (guidance)
CLOSE_MIN_S = 2.0
ARRIVE_TOL_S = 0.3                # R-C5: an arrival lands within this of the word's onset
ARRIVE_LEAD_S = 0.25              # the planner lands this far before the onset (inside the tolerance)
DOUBLE_BACK_DEG = 120.0           # R-C2
LEG_MIN_PAN = 0.15                # a leg whose pan is under this share of the frame is not a pan (a push recentring)
MAX_ENGINE_LEGS = 2               # R-C3
MOVE_MIN_S = 1.5                  # a move shorter than this is not a move: the shot holds on its end instead
OPEN_HOLD_MIN_S = 1.0             # a still opens on a hold at least this long before a move, when there is time
LEAVE_MIN_S = 4.0                 # LEAVE needs this long after the arrival has settled
PAN_CRUISE_PER_S = 1.0 / 7.0      # A49's 7-second rule: the cruise the planner prefers
ZOOM_CRUISE_PER_S = 0.05          # A49's zoom cruise
SALIENT_MIN = 0.15                # a saliency concentration under this has no core to rest on
ASK_WRITER_FACES = 2              # R-C9

TEXT_WORDS = frozenset(("sign", "signs", "headline", "headlines", "letter", "letters", "page", "pages", "telegram",
                        "telegrams", "newspaper", "newspapers", "poster", "posters", "banner", "banners", "notice",
                        "notices", "caption", "words", "wrote", "written", "writes", "reads", "read", "printed",
                        "typed", "handwritten", "headline's", "memo", "cable", "dispatch", "order", "orders",
                        "report", "log", "entry", "list"))
# a COCO class (MediaPipe's EfficientDet) and the words that name it in a sentence
OBJECT_WORDS = {
    "airplane": ("airplane", "aeroplane", "plane", "planes", "aircraft", "airliner", "jet", "jets", "flight"),
    "boat": ("boat", "boats", "ship", "ships", "vessel", "ferry", "ferries", "tug", "barge"),
    "car": ("car", "cars", "automobile", "vehicle", "vehicles", "taxi", "cab"),
    "truck": ("truck", "trucks", "lorry", "lorries", "engine", "engines"),
    "bus": ("bus", "buses"), "train": ("train", "trains", "locomotive", "carriage", "carriages"),
    "bicycle": ("bicycle", "bicycles", "bike", "bikes", "cycle"), "motorcycle": ("motorcycle", "motorbike"),
    "horse": ("horse", "horses", "pony"), "cow": ("cow", "cows", "cattle", "bullock", "bullocks", "ox", "oxen"),
    "dog": ("dog", "dogs"), "sheep": ("sheep", "flock"), "elephant": ("elephant", "elephants"),
    "bird": ("bird", "birds"), "umbrella": ("umbrella", "umbrellas"), "chair": ("chair", "chairs"),
    "bench": ("bench", "benches"), "clock": ("clock", "clocks"), "book": ("book", "books"),
    "tv": ("television", "tv", "screen", "screens"), "laptop": ("laptop", "computer"),
    "traffic light": ("signal", "signals"), "flag": ("flag", "flags"),
}
STOP = frozenset(("the", "a", "an", "of", "and", "or", "in", "on", "at", "to", "from", "with", "by", "for", "its",
                  "his", "her", "their", "this", "that", "these", "those", "is", "was", "were", "are", "be", "it"))


# --------------------------------------------------------------------------
# Words
# --------------------------------------------------------------------------


def _n(w: str) -> str:
    return T.norm_word(w)


def _stem(w: str) -> str:
    w = _n(w)
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def label_words(label) -> set[str]:
    """The content words of a label ("smoke plume" -> smoke, plume), stemmed."""
    return {_stem(t) for t in str(label or "").split() if _n(t) and _n(t) not in STOP and len(_n(t)) >= 3}


# --------------------------------------------------------------------------
# Regions: the ledger's and the measured, as one list
# --------------------------------------------------------------------------


def _box_of(d: dict):
    return T.roi_box(d)


def _inside(a, b, share: float = 0.6) -> bool:
    return T._inside_share(a, b) >= share


def regions(item: dict, measured: dict | None, *, people=None, vl=None) -> list[dict]:
    """Every region the camera may look at: {kind, box, name, words, src, score?}. Ledger people and regions
    (A43: a human's wins; the A45 rulebook's are already merged into the item) first, then the measured faces,
    objects, text (A59, ``regions``), the A45 VL labels, then the saliency core. A measured face inside a ledger
    person is the same person (kept once, the ledger's name on it)."""
    out: list[dict] = []
    for p in T.person_regions(item):
        e = p.get("entry") or {}
        name = p.get("name")
        words = set()
        if isinstance(name, str) and not T.GENERIC_NAME.match(name):
            words |= {_n(t) for t in name.split() if _n(t) and _n(t) not in STOP}
        for c in T.cue_of(e) if e.get("cue") is not None else []:
            words |= {_n(t) for t in str(c).split() if _n(t) and _n(t) not in STOP}
        out.append({"kind": p["kind"] if p["kind"] in T.PERSON_KINDS else "person", "box": p["box"], "name": name,
                    "words": words, "src": f"ledger:{p['src']}", "entry": e})
    for r in T.effective_regions(item)["roi"]:
        if T.is_person_region(r) or _box_of(r) is None:
            continue
        words = set()
        for c in T.cue_of(r):
            if isinstance(c, str) and not T.GENERIC_NAME.match(c):
                words |= label_words(c)
        words |= label_words(r.get("label"))
        out.append({"kind": r.get("kind") or "object", "box": _box_of(r), "name": r.get("name"), "words": words,
                    "src": "ledger:roi", "must_show": bool(r.get("must_show"))})
    m = measured or {}
    persons = [q for q in out if q["kind"] in T.PERSON_KINDS]
    for k, f in enumerate(m.get("faces") or []):
        b = _box_of(f)
        if b is None or any(_inside(b, q["box"]) for q in persons):
            continue
        out.append({"kind": "face", "box": b, "name": f"face-{k + 1}", "words": set(), "src": "yunet",
                    "score": f.get("score")})
    for k, o in enumerate(m.get("objects") or []):
        b = _box_of(o)
        if b is None:
            continue
        words = set(OBJECT_WORDS.get(o.get("label"), ())) | label_words(o.get("label"))
        out.append({"kind": "object", "box": b, "name": f"object-{k + 1}", "label": o.get("label"),
                    "words": {_stem(w) for w in words}, "src": "mediapipe", "score": o.get("score")})
    for k, g in enumerate(vl or []):
        b = _box_of(g)
        if b is None:
            continue
        out.append({"kind": g.get("kind") or "object", "box": b, "name": f"vl-{k + 1}", "label": g.get("label"),
                    "words": label_words(g.get("label")), "src": "vl"})
    texts = [_box_of(t) for t in m.get("text") or [] if _box_of(t) is not None]
    if texts:
        blk = merge_text(texts)
        for k, b in enumerate(blk):
            out.append({"kind": "text", "box": b, "name": f"text-{k + 1}", "words": set(TEXT_WORDS), "src": "ppocr"})
    sal = m.get("saliency")
    if isinstance(sal, dict) and _box_of(sal) is not None and float(sal.get("concentration") or 0) >= SALIENT_MIN:
        out.append({"kind": "salient", "box": _box_of(sal), "name": "salient", "words": set(), "src": "saliency",
                    "score": sal.get("concentration")})
    return out


def merge_text(boxes: list[tuple]) -> list[tuple]:
    """Text lines into blocks: boxes whose gaps are under one line height merge, largest block first."""
    bs = [list(b) for b in boxes]
    changed = True
    while changed:
        changed = False
        for i in range(len(bs)):
            for j in range(i + 1, len(bs)):
                a, b = bs[i], bs[j]
                lh = max(a[3] - a[1], b[3] - b[1])
                if (a[0] - lh <= b[2] and b[0] - lh <= a[2] and a[1] - lh <= b[3] and b[1] - lh <= a[3]):
                    bs[i] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                    del bs[j]
                    changed = True
                    break
            if changed:
                break
    bs.sort(key=lambda b: -T._area(b))
    return [tuple(b) for b in bs]


# --------------------------------------------------------------------------
# Which region the sentence names, and when
# --------------------------------------------------------------------------


def named(regs: list[dict], words: list[dict], item: dict, t0: float, dur: float, shot: dict) -> dict:
    """What the narration over the shot names in the picture: {cues: [{t, word, region}], ask_writer, why}.
    ``subject_at`` (the writer's override) wins. A person is named only as A43 binds a name: a ledger person's
    own name or cue, or the one located face or person when the item's text names someone; two or more faces
    and a name the ledger does not bind ask the writer (R-C9)."""
    inshot = [w for w in words if t0 - 1e-6 <= w["t"] < t0 + dur]
    sa = shot.get("subject_at")
    if sa is not None:
        at_, line, reg = (sa.get("at"), sa.get("line"), sa.get("region")) if isinstance(sa, dict) else (sa, None, None)
        sp = T.anchor_span(at_, words, line=line, t0=t0)
        if sp is not None and t0 - 1e-6 <= sp["t"] <= t0 + dur:
            target = None
            if reg is not None:
                target = next((g for g in regs if g.get("name") == reg), None)
            if target is None:
                cue = {_stem(w["w"]) for w in sp["words"]} | {_n(w["w"]) for w in sp["words"]}
                target = next((g for g in regs if g["words"] & cue), None)
            if target is None:
                target = next((g for g in regs if g.get("name") == "subject"), None)
            if target is None:
                faces = [g for g in regs if g["kind"] in T.PERSON_KINDS]
                target = max(faces, key=lambda g: T._area(g["box"])) if faces else None
            if target is None:
                target = next((g for g in regs if g["kind"] == "salient"), None)
            if target is not None:
                return {"cues": [{"t": sp["t"] - t0, "word": " ".join(w["w"] for w in sp["words"]), "region": target,
                                  "measured": sp["measured"], "by": "subject_at"}], "ask_writer": False,
                        "why": "the writer's subject_at"}
    persons = [g for g in regs if g["kind"] in T.PERSON_KINDS]
    located = T.located_persons([{"box": g["box"]} for g in persons])
    cues, ask = [], False
    used = set()
    for i, w in enumerate(inshot):
        n, st = _n(w["w"]), _stem(w["w"])
        if not n or n in STOP:
            continue
        hit = next((g for g in regs if g["kind"] not in ("salient",) and g["kind"] not in T.PERSON_KINDS
                    and (n in g["words"] or st in g["words"])), None)
        if hit is None:
            hit = next((g for g in persons if g["words"] and (n in g["words"] or st in g["words"])), None)
        if hit is None and w["w"][:1].isupper() and persons and T.names_a_person([w["w"]], item,
                                                                                 [{"entry": g.get("entry") or {},
                                                                                   **g} for g in persons]):
            if located == 1:
                hit = max(persons, key=lambda g: T._area(g["box"]))
            elif located >= ASK_WRITER_FACES:
                ask = True
        if hit is not None and id(hit) not in used:
            used.add(id(hit))
            cues.append({"t": w["t"] - t0, "word": w["w"], "region": hit, "measured": bool(w.get("m")),
                         "by": "words"})
    return {"cues": cues, "ask_writer": ask and not cues,
            "why": "regions x words" if cues else ("a name the ledger does not bind, among several faces" if ask
                                                   else "the sentence names nothing in the picture")}


# --------------------------------------------------------------------------
# Poses, legs, timing
# --------------------------------------------------------------------------


def size_of(z: float, kind: str | None) -> str:
    """R-C6's sizes by the end's depth; a gentle push short of MEDIUM's band (z under 1.3) is still a WIDE."""
    if kind == "text":
        return "INSERT"
    if z < MEDIUM_BAND[0] - 1e-9:
        return "WIDE"
    if z >= CLOSE_MIN - 1e-9:
        return "CLOSE"
    return "MEDIUM"


def leg_time(a: dict, b: dict, size, aspect: float) -> float:
    """The leg at A49's cruise guides (a point crosses the frame in 7 s; zoom 5% a second), ramps included."""
    pan, zl = T._leg_dist(a, b, size, aspect)
    need = max(pan / PAN_CRUISE_PER_S, zl / math.log(1.0 + ZOOM_CRUISE_PER_S))
    return 0.0 if need <= 1e-9 else need / 0.7


def interp(a: dict, b: dict, f: float) -> dict:
    return {"z": a["z"] * (b["z"] / a["z"]) ** f, "x": a["x"] + (b["x"] - a["x"]) * f,
            "y": a["y"] + (b["y"] - a["y"]) * f}


def fit_depth(start: dict, pose_at, zl: float, avail: float, size, aspect: float) -> dict:
    """The deepest framing of the subject (``pose_at(z)``, z from 1 to ``zl``) that a leg from ``start`` reaches in
    ``avail`` seconds at the outer speed guides (``tour.leg_min_s``). Bisection; ``pose_at(1)`` when nothing
    deeper fits."""
    full = pose_at(zl)
    if T.leg_min_s(start, full, size, aspect) <= avail + 1e-9:
        return full
    lo, hi = 1.0, max(1.0, zl)
    for _ in range(40):
        mid = math.sqrt(lo * hi)
        if T.leg_min_s(start, pose_at(mid), size, aspect) <= avail:
            lo = mid
        else:
            hi = mid
    return pose_at(lo)


def pan_vector(a: dict, b: dict, size, aspect: float) -> tuple[float, float]:
    """A leg's pan in frame shares (x, y) at its tighter window, as the speed lints read it."""
    wa = T.window(size, aspect, a["z"], a["x"], a["y"])
    wb = T.window(size, aspect, b["z"], b["x"], b["y"])
    ww, wh = min(wa[2] - wa[0], wb[2] - wb[0]), min(wa[3] - wa[1], wb[3] - wb[1])
    return ((wb[0] + wb[2] - wa[0] - wa[2]) / 2.0 / ww, (wb[1] + wb[3] - wa[1] - wa[3]) / 2.0 / wh)


def turn_deg(u, v) -> float | None:
    nu, nv = math.hypot(*u), math.hypot(*v)
    if nu < LEG_MIN_PAN or nv < LEG_MIN_PAN:
        return None
    c = max(-1.0, min(1.0, (u[0] * v[0] + u[1] * v[1]) / (nu * nv)))
    return math.degrees(math.acos(c))


def target_pose(g: dict, size, aspect: float, zlim: float, *, record: bool, avoid=None) -> dict:
    if g["kind"] == "text":
        return T.end_pose({"box": g["box"], "kind": "text"}, size, aspect, zlim, record=True, avoid=avoid)
    return T.end_pose({"box": g["box"], "kind": g["kind"]}, size, aspect, zlim, record=record, avoid=avoid)


def place_pose(boxes: list[tuple], size, aspect: float, fallback: dict) -> dict:
    """The fill window (z 1) placed to hold ``boxes`` (their union's centre), else ``fallback``."""
    if not boxes:
        return dict(fallback)
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
    return T.settle({"z": 1.0, "x": (x0 + x1) / 2.0, "y": (y0 + y1) / 2.0}, size, aspect)


def sweep_ends(size, aspect: float, within=None) -> tuple[dict, dict] | None:
    """The two extreme fill windows along the picture's long axis (the whole picture between them). ``within`` (a
    box: the picture without its caption bands, ``content_box``) stops each end at the box's edge instead, so a
    sweep never runs onto a caption; ignored when the sweep would then shrink to nothing."""
    ax = T.long_axis(size, aspect)
    if ax is None:
        return None
    a = T.settle({"z": 1.0, "x": 0.0 if ax == "x" else 0.5, "y": 0.0 if ax == "y" else 0.5}, size, aspect)
    b = T.settle({"z": 1.0, "x": 1.0 if ax == "x" else 0.5, "y": 1.0 if ax == "y" else 0.5}, size, aspect)
    if within is not None:
        fw, fh = T.fill_window(size, aspect)
        half = (fw / float(size[0]) if ax == "x" else fh / float(size[1])) / 2.0
        lo, hi = (within[0], within[2]) if ax == "x" else (within[1], within[3])
        a2, b2 = max(a[ax], lo + half), min(b[ax], hi - half)
        if b2 - a2 > 1e-3:
            a, b = dict(a, **{ax: a2}), dict(b, **{ax: b2})
    return a, b


def _stop(p: dict, t: float, tag: str) -> dict:
    return {"t": round(max(0.0, t), 6), "z": p["z"], "x": p["x"], "y": p["y"], "rest": True, "from": f"cine:{tag}"}


def check_people(stops: list[dict], dur: float, size, aspect: float, zmax: float, people: dict,
                 must=()) -> dict:
    """A7 over the planned path (A41): every located person seen, the whole picture when someone is unlocated,
    and (A47) every ``must_show`` region seen at some point."""
    tl = T.build(stops, dur, size, aspect, zmax)
    wins = T.windows_of(tl)
    r = T.people_check(wins, people, size)
    unseen = [k for k, b in enumerate(must) if not T.seen(wins, b, size)]
    return dict(r, ok=r["ok"] and not unseen, must_unseen=unseen)


# --------------------------------------------------------------------------
# The shot
# --------------------------------------------------------------------------


def reveal_stops(size, aspect: float, dur: float, aim=None, within=None) -> list[dict] | None:
    """REVEAL: one monotone sweep at the fill from one end of the picture's long axis to the other, ending at the
    end that holds ``aim`` (a box: the face, the subject), held at both ends. None for a picture of the frame's own
    shape (its fill is the whole picture)."""
    ends = sweep_ends(size, aspect, within)
    if ends is None:
        return None
    a, b = ends
    if aim is not None:
        c = ((aim[0] + aim[2]) / 2.0, (aim[1] + aim[3]) / 2.0)
        if math.hypot(c[0] - a["x"], c[1] - a["y"]) < math.hypot(c[0] - b["x"], c[1] - b["y"]):
            a, b = b, a
    lt = min(max(leg_time(a, b, size, aspect), MOVE_MIN_S), max(MOVE_MIN_S, dur - 2 * OPEN_HOLD_MIN_S))
    s0 = max(0.0, min(OPEN_HOLD_MIN_S, (dur - lt) / 2.0))
    s1 = min(dur, s0 + lt)
    return [_stop(a, 0.0, "REVEAL"), _stop(a, s0, "REVEAL"), _stop(b, s1, "REVEAL")]


PUSH_MIN_Z = 1.1                  # a push shallower than this is no arrival (it reads as drift); a small scan's
                                  # softness cap (z 1.15 on a 740 px still) still allows a gentle push
EDGE_PEAK = 0.03                  # a saliency peak this close to the border is the transform's edge artefact
SWEEP_SHARE = 0.45                # the sweep's share of the time after the opening rest, when both legs must squeeze


def reveal_arrive_stops(size, aspect: float, dur: float, aim, zl: float, *, record: bool, kind: str = "face",
                        cue_t: float | None = None, lead: float = 0.25, within=None) -> tuple[list[dict] | None, str]:
    """A59 (Burns: pan across the picture "and come to a rest on the player the narrator is discussing"): REVEAL,
    one sweep at the fill end to end (so the whole picture is seen, A7), then ARRIVE, a push onto ``aim`` (a face,
    text or the subject), landing on the word that names it (``cue_t``, shot seconds) when there is time, else
    settled before the cut. The push goes as deep as ``zl`` allows, or as the shot's time allows (never under
    PUSH_MIN_Z); a tight shot drops the opening rest and settles 1.0 s. Never a double-back: the sweep ends at the
    end nearer ``aim`` and the push may not turn back across the picture. Returns (stops, why) or (None, why not)."""
    ends = sweep_ends(size, aspect, within)
    if ends is None or aim is None:
        return None, "no sweep or no subject"
    a, b = ends
    c = ((aim[0] + aim[2]) / 2.0, (aim[1] + aim[3]) / 2.0)
    if math.hypot(c[0] - a["x"], c[1] - a["y"]) < math.hypot(c[0] - b["x"], c[1] - b["y"]):
        a, b = b, a
    v1 = pan_vector(a, b, size, aspect)

    def end_at(zlim: float):
        q = T.end_pose({"box": aim, "kind": kind}, size, aspect, zlim, record=record)
        e = {k: q[k] for k in ("z", "x", "y")}
        if e["z"] < PUSH_MIN_Z:
            return None
        tv = turn_deg(v1, pan_vector(b, e, size, aspect))
        if tv is None or tv <= DOUBLE_BACK_DEG:
            return e
        # anchored: the push keeps the window on the sweep's own end, holding the subject whole
        x0, y0, x1, y1 = aim
        fw, fh = T.fill_window(size, aspect)
        for z in (e["z"], (e["z"] + 1.0) / 2.0 + 0.15, PUSH_MIN_Z):
            ww, wh = fw / z / size[0], fh / z / size[1]
            cx = min(max(b["x"], x1 - ww / 2.0), x0 + ww / 2.0)
            cy = min(max(b["y"], y1 - wh / 2.0), y0 + wh / 2.0)
            cand = T.settle({"z": z, "x": cx, "y": cy}, size, aspect)
            t2 = turn_deg(v1, pan_vector(b, cand, size, aspect))
            if cand["z"] >= PUSH_MIN_Z - 1e-9 and (t2 is None or t2 <= DOUBLE_BACK_DEG):
                return {k: cand[k] for k in ("z", "x", "y")}
        return False

    end = end_at(zl)
    if end is None:
        return None, f"nothing to push to inside the softness or face cap (z {zl:.2f})"
    if end is False:
        return None, "the push would turn back across the picture"
    sweep_min = max(MOVE_MIN_S, T.leg_min_s(a, b, size, aspect))

    def push_min(e):
        return max(MOVE_MIN_S, T.leg_min_s(b, e, size, aspect))

    settle, open_s = M.CINE["settle_read_s"], min(OPEN_HOLD_MIN_S, 0.12 * dur)
    if dur - open_s - settle < sweep_min + push_min(end) + 0.5:
        settle, open_s = M.CINE["settle_s"], 0.0          # tight: from the cut, settling 1.0 s
    avail = dur - open_s - settle
    if avail < sweep_min + push_min(end) + 0.5:
        lo, hi, best = PUSH_MIN_Z, end["z"], None          # a shallower push that fits the time
        for _ in range(24):
            mid = math.sqrt(lo * hi)
            e = end_at(mid)
            if e and avail >= sweep_min + push_min(e) + 0.5:
                best, lo = e, mid
            else:
                hi = mid
        if best is None:
            return None, f"no time for both legs ({dur:.1f} s)"
        end = best
    sweep = min(max(sweep_min, leg_time(a, b, size, aspect)), max(sweep_min, SWEEP_SHARE * avail))
    pm = push_min(end)
    land = None
    if cue_t is not None:
        # named: the sweep gives way so the push lands on the word, or as soon after it as the legs allow
        want = cue_t - lead
        sweep = max(sweep_min, min(sweep, want - open_s - 0.5 - pm))
        land = min(dur - 0.5, max(want, open_s + sweep + 0.5 + pm))
    t1 = open_s + sweep
    if land is None:
        push = min(max(pm, leg_time(b, end, size, aspect)), avail - sweep - 0.5)
        land = min(dur - settle, t1 + 0.5 + push)
    s1 = max(t1 + 0.5, land - max(pm, min(leg_time(b, end, size, aspect), land - t1 - 0.5)))
    stops = ([_stop(a, 0.0, "REVEAL")] + ([_stop(a, open_s, "REVEAL")] if open_s > 0 else [])
             + [_stop(b, t1, "REVEAL"), _stop(b, s1, "ARRIVE"), _stop(end, land, "ARRIVE")])
    if cue_t is None:
        return stops, "before the cut"
    return stops, ("on the word" if abs(land - (cue_t - lead)) < 1e-6 else "as soon after the word as the legs allow")


def detail_peaks(measured: dict | None, within=None) -> list[dict]:
    """The saliency peaks worth coming to rest on: strong (v >= 0.5 of the map's own peak), off the border (the
    spectral residual rings at a picture's edge), and inside ``within`` (a box) when given."""
    out = []
    for pk in ((measured or {}).get("saliency") or {}).get("peaks") or []:
        x, y = float(pk.get("x", 0.0)), float(pk.get("y", 0.0))
        if float(pk.get("v") or 0.0) < 0.5 or min(x, y, 1.0 - x, 1.0 - y) < EDGE_PEAK:
            continue
        if within is not None and not (within[0] <= x <= within[2] and within[1] <= y <= within[3]):
            continue
        out.append(pk)
    return out


def detail_box(pk: dict, h: float = 0.12) -> tuple:
    return (max(0.0, pk["x"] - h), max(0.0, pk["y"] - h), min(1.0, pk["x"] + h), min(1.0, pk["y"] + h))


# Text-smart camera (founder 2026-12-11: "Where there is text in the image it should be text smart. But eg. sitalas
# picture with caption only focuses on caption?"). A printed caption band is never what the camera rests on, pushes
# to or pans across unless the words over the shot name text; the rest and the push frame the picture's content.
CAPTION_MIN_W = 0.5               # a text block at least this share of the picture's width ...
CAPTION_EDGE = 0.35               # ... whose centre lies in the outer share of the height (top or bottom) ...
CAPTION_MAX_H = 0.45              # ... and no taller than this share (taller is a page: the text is the picture)
CAPTION_IN_REST = 0.10            # a rest showing more than this share of caption is moved off it
CAPTION_FREE = ("document", "map")   # their text is the picture; a map's titles and labels are the map
CAPTION_THIN = 0.12               # a "place" (pages are ledgered as places too) has a caption only as a thin edge band
CAPTION_RIM = 0.15                # ... within this share of its top or bottom edge
LEGIBLE_LINE_PX = 22              # a named text's median line (its OCR box) at least this tall on a 1080-line frame
PAN_CONTENT_SHOWN = 0.85          # a rest showing less of the content's width than this pans across it instead


def caption_bands(item: dict, measured: dict | None) -> list[tuple]:
    """The picture's printed caption bands: merged text blocks (``merge_text``) that run across at least half its
    width, sit at its top or bottom edge, and are not a page. Only a picture has a caption: a document's or a page's
    text is its picture, and a map's titles and labels are part of the map (``CAPTION_FREE``); a ``place`` (a page is
    often ledgered as one) has one only as a thin band at its very edge (``CAPTION_THIN``, ``CAPTION_RIM``). A ledger person or
    ``subject`` region inside a block keeps it (then it is the subject, not a caption)."""
    if item.get("class") in CAPTION_FREE:
        return []
    texts = [_box_of(t) for t in (measured or {}).get("text") or [] if _box_of(t) is not None]
    if not texts:
        return []
    keep = [T.roi_box(r) for r in (item.get("roi") or []) if isinstance(r, dict) and r.get("name") == "subject"
            and T.roi_box(r) is not None] + [q["box"] for q in T.person_regions(item)]
    out = []
    for b in merge_text(texts):
        cy = (b[1] + b[3]) / 2.0
        if b[2] - b[0] < CAPTION_MIN_W or b[3] - b[1] > CAPTION_MAX_H:
            continue
        if CAPTION_EDGE < cy < 1.0 - CAPTION_EDGE:
            continue
        if item.get("class") == "place" and (b[3] - b[1] > CAPTION_THIN or CAPTION_RIM < b[1] and b[3] < 1.0 - CAPTION_RIM):
            continue
        if any(_inside(k, b, 0.5) for k in keep):
            continue
        out.append(b)
    return out


def content_box(bands: list[tuple]) -> tuple:
    """The picture without its caption bands (each cut off the edge it sits at, with a line's margin)."""
    x0, y0, x1, y1 = 0.0, 0.0, 1.0, 1.0
    for b in bands:
        m = 0.01
        if (b[1] + b[3]) / 2.0 > 0.5:
            y1 = min(y1, max(y0 + 0.1, b[1] - m))
        else:
            y0 = max(y0, min(y1 - 0.1, b[3] + m))
    return x0, y0, x1, y1


def caption_share(pose: dict, bands: list[tuple], size, aspect: float) -> float:
    """The share of the frame a caption band fills at ``pose``."""
    if not bands:
        return 0.0
    w = T.window(size, aspect, pose["z"], pose["x"], pose["y"])
    iw, ih = float(size[0]), float(size[1])
    wb = (w[0] / iw, w[1] / ih, w[2] / iw, w[3] / ih)
    area = max(1e-12, (wb[2] - wb[0]) * (wb[3] - wb[1]))
    tot = 0.0
    for b in bands:
        tot += max(0.0, min(b[2], wb[2]) - max(b[0], wb[0])) * max(0.0, min(b[3], wb[3]) - max(b[1], wb[1]))
    return tot / area


def content_poses(box: tuple, size, aspect: float, zl: float, near: dict | None) -> tuple[dict, dict | None]:
    """The rest that frames the content (``content_box``) and keeps its caption out: as shallow as that allows
    (never past ``zl``), centred on the content, flush with it on the caption's side when the cap leaves some of
    the caption in. Returns (rest, pan_to): ``pan_to`` is the far end of a pan across the content in reading
    direction (left to right) when the rest shows less than PAN_CONTENT_SHOWN of the content's width, else None;
    the rest is then the pan's left end."""
    iw, ih = float(size[0]), float(size[1])
    fw, fh = T.fill_window(size, aspect)
    cw, ch = box[2] - box[0], box[3] - box[1]
    z = max(1.0, (fh / ih) / max(ch, 1e-6))
    z = min(z, max(1.0, zl))
    wh, ww = (fh / ih) / z, (fw / iw) / z
    y = (box[1] + box[3]) / 2.0
    if wh > ch:                                # the cap leaves caption in: keep the frame flush with the content
        y = box[1] + wh / 2.0 if box[1] > 0.0 else box[3] - wh / 2.0
    x = near["x"] if near else 0.5
    rest = T.settle({"z": z, "x": x, "y": y}, size, aspect)
    rest = {k: rest[k] for k in ("z", "x", "y")}
    if ww >= PAN_CONTENT_SHOWN * cw - 1e-9:
        return rest, None
    a = T.settle({"z": z, "x": box[0] + ww / 2.0, "y": y}, size, aspect)
    b = T.settle({"z": z, "x": box[2] - ww / 2.0, "y": y}, size, aspect)
    return {k: a[k] for k in ("z", "x", "y")}, {k: b[k] for k in ("z", "x", "y")}


def text_smart(tl: dict, target: dict | None, named_text: bool, bands: list[tuple], measured: dict | None,
               size, aspect: float) -> dict:
    """What the text-smart lints read off a planned path: the caption's share of the end frame (when the words name
    no text), and for a named text its median line's height on a 1080-line frame and the last leg's sideways travel
    when the text runs wider than the end frame (reading direction: left to right)."""
    end = tl["stops"][-1]
    out = {"caption_bands": [[round(v, 4) for v in b] for b in bands], "named_text": named_text,
           "caption_share_end": round(caption_share(end, bands, size, aspect), 4) if bands else 0.0}
    if target is not None and target.get("kind") == "text":
        b = tuple(target["box"])
        w = T.window(size, aspect, end["z"], end["x"], end["y"])
        lines = [_box_of(t) for t in (measured or {}).get("text") or [] if _box_of(t) is not None]
        hs = sorted((q[3] - q[1]) * float(size[1]) for q in lines if _inside(q, b, 0.6))
        if hs:
            out["line_px_1080"] = round(hs[len(hs) // 2] * 1080.0 / max(w[3] - w[1], 1e-9), 1)
        if (w[2] - w[0]) / float(size[0]) < (b[2] - b[0]) - 1e-3:
            st = tl["stops"]
            out["reading_dx"] = round(st[-1]["x"] - st[-2]["x"], 4) if len(st) >= 2 else 0.0
    return out


def _without_captions(measured: dict | None, bands: list[tuple]) -> dict | None:
    """``measured`` with its saliency kept off the caption bands: peaks inside a band dropped, the salient core cut
    to the content (so neither the rest nor a push is drawn to the caption). The text itself is kept: a sentence
    that names it can still go there."""
    if not bands or not measured:
        return measured
    m = dict(measured)
    sal = dict(m.get("saliency") or {})
    if sal:
        sal["peaks"] = [pk for pk in sal.get("peaks") or []
                        if not any(b[0] <= float(pk.get("x", 0)) <= b[2] and b[1] <= float(pk.get("y", 0)) <= b[3]
                                   for b in bands)]
        bx = _box_of(sal)
        if bx is not None:
            c = content_box(bands)
            y0, y1 = max(bx[1], c[1]), min(bx[3], c[3])
            if y1 > y0:
                sal.update(y=y0, h=y1 - y0)
        m["saliency"] = sal
    return m


def face_aim(measured: dict | None, target_box=None):
    """The measured face the camera ends on: the best one inside ``target_box`` when given, else the best."""
    fs = [f for f in (measured or {}).get("faces") or [] if _box_of(f) is not None]
    if target_box is not None:
        inside = [f for f in fs if _inside(_box_of(f), target_box, 0.6)]
        fs = inside or fs
    return _box_of(max(fs, key=lambda f: f.get("score") or 0.0)) if fs else None


def plan_shot(shot: dict, item: dict, measured: dict | None, words: list[dict], *, size, dur: float, t0: float,
              zmax: float, face_cap: float, aspect: float = T.FRAME_ASPECT, people=None, vl=None,
              last_in_chapter: bool = False, avoid=None) -> dict:
    """One still's shot: {size, shot, motive, legs, cue, target, stops, why, ask_writer, regions, truth}. ``zmax`` is
    the softness cap (picture z), ``face_cap`` the deepest a frame holding a face may go (A43/A54(d)). Times are
    shot seconds; ``words`` are ``tour.shot_words`` (absolute times, ``t0`` the shot's start).

    Truth first (A7 over the path, A41, A47): whatever the shot, the planned path shows every located person (a
    HOLD whose frame holds them all does) and, when someone is not located, the whole picture. A plan that would
    not is re-planned here, never refused: the rest at the fill when that frame holds everyone, else one REVEAL
    sweep end to end toward the face (a person taller than the fill window is tilted over, A59's motivated tilt);
    the plan's ``truth`` note says why, and the planner journals it."""
    p = _plan_shot(shot, item, measured, words, size=size, dur=dur, t0=t0, zmax=zmax, face_cap=face_cap,
                   aspect=aspect, people=people, vl=vl, last_in_chapter=last_in_chapter, avoid=avoid)
    p = _guard(p, shot, item, measured, size=size, dur=dur, zmax=zmax, aspect=aspect, avoid=avoid)
    no_zoom = shot.get("no_zoom") is True or item.get("no_zoom") is True
    p["exempt"] = None
    if p.get("motives") == ["REVEAL"] and (no_zoom or zmax < PUSH_MIN_Z):
        p["exempt"] = ("no_zoom: a pan at one scale, never a push (A47)" if no_zoom else
                       f"the softness cap (z {zmax:.2f}) leaves no room to push (A41)")
    return p


def _guard(p: dict, shot: dict, item: dict, measured, *, size, dur: float, zmax: float, aspect: float,
           avoid=None) -> dict:
    """``plan_shot``'s truth guard (A7)."""
    folk = T.people_of(item, kind=shot.get("kind", "archive_still"))
    must = [T.roi_box(r) for r in T.must_show_regions(item) if T.roi_box(r) is not None]
    chk = check_people(p["stops"], dur, size, aspect, zmax, folk, must)
    p["truth"] = None
    if chk["ok"]:
        return p
    was = p["shot"] + (" (" + "+".join(p["motives"]) + ")" if p.get("motives") else "")
    lacks = [f"misses {', '.join(chk['missed'])}"] if chk["missed"] else []
    if chk["unlocated"] and not chk["whole_shown"]:
        lacks.append(f"never shows the whole picture, which {chk['unlocated']} person(s) no detector located need")
    if chk["must_unseen"]:
        lacks.append("misses a must_show region")
    target_box = tuple(p["target"]["box"]) if p.get("target") else None
    aim = face_aim(measured, target_box) or target_box or (folk["boxes"][0]["box"] if folk["boxes"] else None)
    rest = T.whole_pose(size, aspect, T.is_record(item), avoid=avoid)
    rest = {k: rest[k] for k in ("z", "x", "y")}
    if aim is not None:                       # the rest at the fill, as near the face as the frame allows
        rest = T.settle({"z": 1.0, "x": (aim[0] + aim[2]) / 2.0, "y": (aim[1] + aim[3]) / 2.0}, size, aspect)
    for stops, kind in (([_stop(rest, 0.0, "HOLD")], "HOLD"), (reveal_stops(size, aspect, dur, aim), "REVEAL")):
        if stops is None or not check_people(stops, dur, size, aspect, zmax, folk, must)["ok"]:
            continue
        tl = T.build(stops, dur, size, aspect, zmax)
        how = ("the rest at the fill, whose frame holds everyone" if kind == "HOLD"
               else "one sweep end to end at the fill, toward the face")
        p.update(shot="HOLD" if kind == "HOLD" else "MOVE", stops=stops,
                 motives=[] if kind == "HOLD" else ["REVEAL"], motive=None if kind == "HOLD" else "REVEAL",
                 legs=0 if kind == "HOLD" else 1, size=size_of(tl["stops"][-1]["z"], None),
                 why=f"{p['why']}; re-planned (A7): as planned ({was}) it {'; '.join(lacks)}, so {how}",
                 truth={"was": was, "lacks": lacks, "now": kind})
        return p
    p["truth"] = {"was": was, "lacks": lacks, "now": None}
    return p


def _plan_shot(shot: dict, item: dict, measured: dict | None, words: list[dict], *, size, dur: float, t0: float,
               zmax: float, face_cap: float, aspect: float = T.FRAME_ASPECT, people=None, vl=None,
               last_in_chapter: bool = False, avoid=None) -> dict:
    """``plan_shot``'s own choice, before its truth guard."""
    record = T.is_record(item)
    no_zoom = shot.get("no_zoom") is True or item.get("no_zoom") is True
    bands = caption_bands(item, measured)
    measured = _without_captions(measured, bands)
    regs = regions(item, measured, people=people, vl=vl)
    nm = named(regs, words, item, t0, dur, shot)
    folk = T.people_of(item, kind=shot.get("kind", "archive_still"))
    person_boxes = [p["box"] for p in folk["boxes"]]
    must = [T.roi_box(r) for r in T.must_show_regions(item) if T.roi_box(r) is not None]
    faces = [g["box"] for g in regs if g["kind"] in T.PERSON_KINDS]
    sal = next((g for g in regs if g["kind"] == "salient"), None)
    base = T.whole_pose(size, aspect, record, avoid=avoid)
    base = {k: base[k] for k in ("z", "x", "y")}
    focus = shot.get("focus")
    if person_boxes or faces or must:
        hold = place_pose((person_boxes or faces) + must, size, aspect, base)
    elif isinstance(focus, (list, tuple)) and len(focus) == 2:
        hold = T.settle({"z": 1.0, "x": float(focus[0]), "y": float(focus[1])}, size, aspect)
    elif sal is not None and not record:
        hold = place_pose([sal["box"]], size, aspect, base)
    else:
        hold = base
    if avoid and T.avoid_overlap(size, T.window(size, aspect, hold["z"], hold["x"], hold["y"]), avoid) >= \
            M.CINE["under_text_share"] - 1e-9:
        hold = base                           # A49: the rest steers clear of live text (whole_pose searched it)
    pan_to = None
    if bands and not no_zoom and caption_share(hold, bands, size, aspect) > CAPTION_IN_REST:
        zc = min(zmax, face_cap) if (person_boxes or faces) else zmax
        hold, pan_to = content_poses(content_box(bands), size, aspect, zc, hold)
    cbox = content_box(bands) if bands else None
    ends = sweep_ends(size, aspect)
    out = {"version": PLAN_VERSION, "regions": [{k: (list(v) if k == "box" else v) for k, v in g.items()
                                                  if k in ("kind", "name", "box", "src", "label")} for g in regs],
           "named": [{"t": round(c["t"], 3), "word": c["word"], "region": c["region"].get("name"),
                      "kind": c["region"]["kind"], "by": c["by"]} for c in nm["cues"]],
           "ask_writer": nm["ask_writer"], "measured": measured is not None}

    def result(stops, shot_kind, motive, why, target=None, cue=None, legs=0, motives=(), on_word=None):
        tl = T.build(stops, dur, size, aspect, zmax, no_zoom=no_zoom)
        end = tl["stops"][-1]
        kind = target["kind"] if target is not None else None
        out.update(shot=shot_kind, motive=motive, why=why, stops=stops, legs=legs, motives=list(motives),
                   on_word=on_word,
                   size=size_of(end["z"], kind if (kind == "text" and end["z"] > WIDE_MAX) else None),
                   target=None if target is None else {"name": target.get("name"), "kind": kind,
                                                       "box": [round(v, 4) for v in target["box"]],
                                                       "src": target.get("src")},
                   cue=None if cue is None else {"t": round(cue["t"], 3), "word": cue["word"], "by": cue["by"],
                                                 "measured": cue.get("measured"), "lead_s": cue.get("lead_s")},
                   text_smart=text_smart(tl, target, any(c["region"]["kind"] == "text" for c in nm["cues"]), bands,
                                         measured, size, aspect))
        return out

    def ok(stops) -> bool:
        return check_people(stops, dur, size, aspect, zmax, folk, must)["ok"]

    def coverage_stops(toward_box=None):
        """REVEAL: one monotone sweep end to end toward ``toward_box`` (or the face, or the salient core)."""
        aim = toward_box or face_aim(measured) or (faces[0] if faces else (sal["box"] if sal else None))
        st_ = reveal_stops(size, aspect, dur, aim, cbox) if cbox is not None else None
        if st_ is None or not ok(st_):          # truth first: the whole picture when the content alone falls short
            st_ = reveal_stops(size, aspect, dur, aim)
            if cbox is not None and st_ is not None and caption_share(st_[-1], bands, size, aspect) > CAPTION_IN_REST:
                away = reveal_stops(size, aspect, dur, cbox)     # the same sweep, ending on the content side
                if away is not None and ok(away):
                    st_ = away
        return st_

    def coverage(why, target=None, cue=None):
        """The whole picture must be seen (A7): REVEAL, then ARRIVE on the subject when there is one and time for
        both legs (the pan across, then the rest on who or what the sentence is about); else the plain sweep. The
        subject is the first of these the camera can truly push to (z >= PUSH_MIN_Z): the named region itself, the
        face inside it, the best face, a located person's head, then the picture's strongest saliency peak (a
        detail)."""
        cands = []
        if target is not None:
            if target["kind"] in T.PERSON_KINDS or target["kind"] == "group":
                fa_ = face_aim(measured, target["box"])
                if fa_ is not None and _inside(fa_, target["box"], 0.6):
                    cands.append((fa_, "face", True))
            cands.append((target["box"], target["kind"], True))
            # a named region too big to push into: what inside it can be (its heads, its strongest details)
            cands += [(T.head_box(q), "face", True) for q in T.person_regions(item)
                      if _inside(q["box"], target["box"], 0.6)]
            cands += [(detail_box(pk), "object", True) for pk in detail_peaks(measured, target["box"])]
        fa = face_aim(measured)
        if fa is not None:
            cands.append((fa, "face", False))
        for q in sorted(T.person_regions(item), key=lambda q: -T._area(q["box"])):
            cands.append((T.head_box(q), "face", False))
        for pk in detail_peaks(measured):
            cands.append((detail_box(pk), "object", False))
        how = "no subject to come to rest on"
        for aim, kind, is_target in cands:
            person_ = kind in T.PERSON_KINDS or kind == "group"
            zl_ = 1.0 if no_zoom else (min(zmax, face_cap) if person_ else zmax)
            cue_ = cue if is_target else None
            lead_ = (M.CINE["anchor_estimated_lead_s"] if person_ and cue_ is not None and not cue_.get("measured")
                     else ARRIVE_LEAD_S)
            for within in ((cbox, None) if cbox is not None else (None,)):
                st, how = reveal_arrive_stops(size, aspect, dur, aim, zl_, record=record or kind == "text",
                                              kind=kind if kind in T.KINDS else "object",
                                              cue_t=None if cue_ is None else cue_["t"], lead=lead_, within=within)
                if st is not None and ok(st):
                    break                       # the sweep kept off the caption when that still shows everyone
            if st is None or not ok(st):
                continue
            if cue_ is not None:
                cue_["lead_s"] = lead_
            on_word = how == "on the word" if cue_ is not None else (False if cue is not None else None)
            tgt = (target if is_target else
                   {"kind": kind, "box": aim, "name": "face" if kind == "face" else "detail",
                    "src": "yunet" if kind == "face" else "saliency"})
            return result(st, "MOVE", "REVEAL", f"{why}; the whole picture is seen end to end, then the camera "
                          f"comes to rest on the {'named ' if is_target else ''}{kind} ({how})", target=tgt,
                          cue=cue_ if cue_ is not None else cue, legs=2, motives=("REVEAL", "ARRIVE"),
                          on_word=on_word)
        st = coverage_stops(None if target is None else target["box"])
        if st is not None and ok(st):
            return result(st, "MOVE", "REVEAL", f"{why}; everyone in it is seen only end to end: one sweep "
                          f"toward {'it' if target is not None else 'the face'} ({how})", target=target, cue=cue,
                          legs=1, motives=("REVEAL",))
        return None

    need_cover = not ok([_stop(hold, 0.0, "HOLD")])

    # 1. Nothing named (or the writer must say who): HOLD; a portrait rests at its face's end; a picture that
    #    cannot be seen whole from one rest is revealed in one monotone sweep
    if not nm["cues"]:
        why = nm["why"]
        if need_cover and ends is not None:
            r_ = coverage(why)
            if r_ is not None:
                return r_
        if T.long_axis(size, aspect) == "y" and faces and not need_cover:
            rest_at = place_pose(faces, size, aspect, hold)
            return result([_stop(rest_at, 0.0, "HOLD")], "HOLD", None, f"{why}: a portrait rests at its face's end")
        if pan_to is not None:
            st = [_stop(hold, 0.0, "REVEAL"), _stop(pan_to, dur, "REVEAL")]
            if ok(st):
                return result(st, "MOVE", "REVEAL", f"{why}: the picture is wider than a rest that keeps its "
                              "printed caption out, so the camera reads across it, left to right, caption unread",
                              legs=1, motives=("REVEAL",))
            hold = base
        return result([_stop(hold, 0.0, "HOLD")], "HOLD", None, why)

    # 2. Something named: ONE move that arrives on the word, or a HOLD on it when the word comes at the cut
    cue = nm["cues"][0]
    g = cue["region"]
    person = g["kind"] in T.PERSON_KINDS
    zl = min(zmax, face_cap) if person else zmax
    if no_zoom:
        zl = 1.0
    if g["kind"] in ("place",) and T._area(g["box"]) >= 0.4:
        motive = "ESTABLISH"
        end = dict(hold)
        zs = min(max(1.0, zmax), 1.5)
        start = (T.settle({"z": zs, "x": hold["x"], "y": hold["y"]}, size, aspect) if sal is None
                 else target_pose(sal, size, aspect, zs, record=record))
        start = {k: start[k] for k in ("z", "x", "y")}

        def pose_at(z):
            return dict(end)
    else:
        motive = "ARRIVE"

        def pose_at(z):
            q = target_pose(g, size, aspect, z, record=record or g["kind"] == "text", avoid=avoid)
            return {k: q[k] for k in ("z", "x", "y")}
        end = pose_at(zl)
        start = dict(hold)
        if end["z"] < PUSH_MIN_Z and not no_zoom:
            # the named region fills the frame: the push comes to rest on what in it can be pushed to (its face, a
            # head, its strongest detail); with none, the shot rests on the region itself (below)
            subs = [face_aim(measured, g["box"])] if person or g["kind"] == "group" else []
            subs += [T.head_box(q) for q in T.person_regions(item) if _inside(q["box"], g["box"], 0.6)]
            subs += [detail_box(pk) for pk in detail_peaks(measured, g["box"])]
            for sb in [b for b in subs if b is not None and _inside(b, g["box"], 0.6)]:
                kind_ = "face" if (person or g["kind"] == "group") else "object"
                zl2 = min(zmax, face_cap) if kind_ == "face" else zmax
                q = T.end_pose({"box": sb, "kind": kind_}, size, aspect, zl2, record=record)
                if q["z"] >= PUSH_MIN_Z:
                    sub_box = sb

                    def pose_at(z, sub_box=sub_box, kind_=kind_):
                        q2 = T.end_pose({"box": sub_box, "kind": kind_}, size, aspect, z, record=record)
                        return {k: q2[k] for k in ("z", "x", "y")}
                    zl = zl2
                    end = pose_at(zl)
                    break
            else:
                rest_on = T.settle({"z": 1.0, "x": end["x"], "y": end["y"]}, size, aspect)
                if ok([_stop(rest_on, 0.0, "HOLD")]):
                    return result([_stop(rest_on, 0.0, "HOLD")], "HOLD", None,
                                  f"{cue['word']!r} names a {g['kind']} that fills the frame: the shot rests on it",
                                  target=g, cue=cue)
    lead = (M.CINE["anchor_estimated_lead_s"] if (person and not cue.get("measured")) else ARRIVE_LEAD_S)
    cue["lead_s"] = lead
    arrive = max(0.0, min(dur, cue["t"] - lead))
    dist = T._leg_dist(start, end, size, aspect)
    if dist[0] < 1e-6 and dist[1] < 1e-6:
        if not ok([_stop(end, 0.0, "HOLD")]) and ends is not None:
            # the rest frames the subject but not everyone (A7): across the picture, then onto it
            r_ = coverage(f"{cue['word']!r} names a {g['kind']}, but the whole picture must be seen", target=g,
                          cue=cue)
            if r_ is not None:
                return r_
        return result([_stop(end, 0.0, "HOLD")], "HOLD", None,
                      f"{cue['word']!r} names what the rest already frames", target=g, cue=cue)
    want = leg_time(start, end, size, aspect)
    legs: list[dict] = []
    if arrive >= want + OPEN_HOLD_MIN_S:
        stops = [_stop(start, 0.0, motive), _stop(start, arrive - want, motive), _stop(end, arrive, motive)]
    elif arrive >= max(MOVE_MIN_S, T.leg_min_s(start, end, size, aspect)):
        stops = [_stop(start, 0.0, motive), _stop(end, arrive, motive)]
    elif arrive >= MOVE_MIN_S and motive == "ARRIVE":
        # the word comes early: the move still starts on the wide and lands on the subject, less deep
        end = fit_depth(start, pose_at, zl, arrive, size, aspect)
        stops = [_stop(start, 0.0, motive), _stop(end, arrive, motive)]
        if max(T._leg_dist(start, end, size, aspect)) < 1e-6:
            stops = [_stop(pose_at(zl), 0.0, "HOLD")]
    else:
        stops = [_stop(end, 0.0, "HOLD")]
    if len(stops) > 1:
        legs.append({"motive": motive, "from": stops[-2], "to": stops[-1]})
    # truth first (A7): the move must still show everyone; else the REVEAL sweep, or the plain hold
    if not ok(stops):
        if ends is not None:
            r_ = coverage(f"{cue['word']!r} names a {g['kind']}, but the whole picture must be seen", target=g,
                          cue=cue)
            if r_ is not None:
                return r_
        return result([_stop(hold, 0.0, "HOLD")], "HOLD", None, f"{cue['word']!r} names a {g['kind']}, but a move "
                      "onto it would leave someone unseen: held wide", target=g, cue=cue)
    if len(stops) == 1:
        return result(stops, "HOLD", None, f"{cue['word']!r} is spoken at the cut: the shot rests on it",
                      target=g, cue=cue)
    # 3. A second leg: FOLLOW a second named region, or LEAVE into the cut, never doubling back
    v1 = pan_vector(stops[-2], stops[-1], size, aspect)
    second = None
    for c2 in nm["cues"][1:]:
        g2 = c2["region"]
        p2 = g2["kind"] in T.PERSON_KINDS
        # FOLLOW carries the camera across at the arrival's own scale (a pan that follows, not a second push)
        e2 = target_pose(g2, size, aspect, min(end["z"], face_cap) if p2 else end["z"],
                         record=record or g2["kind"] == "text")
        e2 = {k: e2[k] for k in ("z", "x", "y")}
        a2 = c2["t"] - (M.CINE["anchor_estimated_lead_s"] if (p2 and not c2.get("measured")) else ARRIVE_LEAD_S)
        lt = max(leg_time(end, e2, size, aspect), MOVE_MIN_S)
        s2 = max(arrive + M.CINE["settle_read_s"], a2 - lt)
        if a2 > dur or a2 - s2 < max(MOVE_MIN_S, T.leg_min_s(end, e2, size, aspect)):
            continue
        tv = turn_deg(v1, pan_vector(end, e2, size, aspect))
        if tv is not None and tv > DOUBLE_BACK_DEG:
            continue
        cand = stops + [_stop(end, s2, "FOLLOW"), _stop(e2, a2, "FOLLOW")]
        if ok(cand):
            second = ("FOLLOW", cand, c2)
            break
    if second is None and last_in_chapter and motive == "ARRIVE" and dur - arrive >= LEAVE_MIN_S + 1.0:
        # pulled back about the subject (it keeps its place: a zoom out, never a pan back the way it came)
        back = T.settle({"z": math.sqrt(end["z"] * start["z"]), "x": end["x"], "y": end["y"]}, size, aspect)
        back = {k: back[k] for k in ("z", "x", "y")}
        lt = max(leg_time(end, back, size, aspect), MOVE_MIN_S)
        s2 = max(arrive + LEAVE_MIN_S, dur - lt)
        tv = turn_deg(v1, pan_vector(end, back, size, aspect))
        if (tv is None or tv <= DOUBLE_BACK_DEG) and dur - s2 >= MOVE_MIN_S:
            cand = stops + [_stop(end, s2, "LEAVE"), _stop(back, dur, "LEAVE")]
            if ok(cand):
                second = ("LEAVE", cand, None)
    if second is not None:
        return result(second[1], "MOVE", motive, f"{cue['word']!r} names a {g['kind']}: {motive}, then "
                      f"{second[0]}", target=g, cue=cue, legs=2, motives=(motive, second[0]))
    return result(stops, "MOVE", motive, f"{cue['word']!r} names a {g['kind']}: {motive} on the word",
                  target=g, cue=cue, legs=1, motives=(motive,))


LOCATE_FACE_MIN = 0.7            # A59: a measured face binds an unlocated person only at this score or more


def locate_people(item: dict, measured: dict | None, key: str = "yunet") -> tuple[list | None, list[dict], int]:
    """A59 (CoS 2026-12-07): a person the ledger counts but does not locate (a ``people`` entry with no box, as the
    A45 rulebook leaves one) is located from the still's measured faces (YuNet, pinned, cached on C:): each takes
    the best free face (score >= LOCATE_FACE_MIN, not inside anyone already located). Returns (the new ``people``
    list, or None when nothing changed; the located entries; how many stay unlocated). A ledger that gives no count
    (a string, or no ``people``) is never guessed at: the whole picture is shown for it (A7). Pure."""
    pe = item.get("people")
    if not isinstance(pe, list):
        return None, [], 0
    holes = [k for k, e in enumerate(pe) if not (isinstance(e, dict) and T.roi_box(e) is not None)]
    if not holes:
        return None, [], 0
    taken = [q["box"] for q in T.person_regions(item)]
    free = sorted((f for f in (measured or {}).get("faces") or []
                   if _box_of(f) is not None and float(f.get("score") or 0.0) >= LOCATE_FACE_MIN
                   and not any(_inside(_box_of(f), b, 0.5) for b in taken)),
                  key=lambda f: (-float(f["score"]), f["x"], f["y"]))
    new, located = list(pe), []
    for k in holes:
        if not free:
            break
        f = free.pop(0)
        e = pe[k] if isinstance(pe[k], dict) else {}
        ent = {"name": e.get("name") or f"located-{len(located) + 1}", "x": f["x"], "y": f["y"], "w": f["w"],
               "h": f["h"], "source": "auto", "confidence": float(f["score"]), "model": key}
        new[k] = ent
        located.append(ent)
    left = sum(1 for e in new if not (isinstance(e, dict) and T.roi_box(e) is not None))
    return (new if located else None), located, left


def eligible(shot: dict) -> bool:
    """A still the cinematographer plans: no authored ``camera`` path or ``move``, no preset but HOLD (A51: HOLD
    lets the engine choose), not a ``fill_exception`` (A50's bracket draws those)."""
    p = shot.get("preset")
    return (shot.get("camera") is None and shot.get("move") is None and (p is None or str(p).upper() == "HOLD")
            and shot.get("fill_exception") is None)


# --------------------------------------------------------------------------
# Grammar lints (R-C1, R-C2, R-C3, R-C4, R-C5, R-C6, R-C10): pure, on the drawn timeline
# --------------------------------------------------------------------------


def drawn_legs(tl: dict) -> list[dict]:
    """The moves the drawn path makes: each ``move`` segment (and a creep that travels a real distance) with its
    pan vector, its zoom and when it lands."""
    size, aspect = tl["size"], tl["aspect"]
    out = []
    for g in tl["segments"]:
        if g["kind"] not in ("move", "creep"):
            continue
        pan, zl = T._leg_dist(g["a"], g["b"], size, aspect)
        if g["kind"] == "creep" and pan < LEG_MIN_PAN and zl < 0.02:
            continue
        if pan < 1e-6 and zl < 1e-6:
            continue
        out.append({"t0": round(g["t0"], 4), "t1": round(g["t1"], 4), "kind": g["kind"],
                    "pan": [round(v, 4) for v in pan_vector(g["a"], g["b"], size, aspect)], "zoom": round(zl, 4)})
    return out


def double_backs(tl: dict) -> list[dict]:
    """R-C2: consecutive legs (or a creep after a leg) whose pan turns by more than 120 degrees."""
    legs = drawn_legs(tl)
    bad = []
    for a, b in zip(legs, legs[1:]):
        tv = turn_deg(a["pan"], b["pan"])
        if tv is not None and tv > DOUBLE_BACK_DEG:
            bad.append({"at": b["t0"], "turn_deg": round(tv, 1), "first": a["pan"], "then": b["pan"]})
    return bad


def grammar_lints(tl: dict, plan: dict | None, *, authored: bool) -> list[dict]:
    """The camera grammar on one drawn still path: [{rule, ok, severity, evidence}]. ``plan`` is the
    cinematographer's (None for a path the engine did not plan); ``authored`` a written ``camera`` path or an
    authored ``move`` (R-C3's third leg is theirs to take)."""
    out = []
    legs = [g for g in drawn_legs(tl) if g["kind"] == "move"]
    db = double_backs(tl)
    out.append({"rule": "camera-double-back", "ok": not db, "severity": "block", "grammar": "A59 R-C2",
                "evidence": {"double_backs": db, "fix": None if not db else
                             "a still's camera never turns back on itself (more than 120 degrees): end on the "
                             "subject in one direction, or cut to another still"}})
    if not authored:
        out.append({"rule": "camera-legs", "ok": len(legs) <= MAX_ENGINE_LEGS, "severity": "block",
                    "grammar": "A59 R-C3", "evidence": {"legs": len(legs), "max": MAX_ENGINE_LEGS,
                                                        "fix": None if len(legs) <= MAX_ENGINE_LEGS else
                                                        "two legs at most from the engine; a third only from an "
                                                        "authored camera path"}})
    if plan is None:
        return out
    motives = plan.get("motives") or []
    good = (plan["shot"] == "HOLD" and not motives) or (
        plan["shot"] == "MOVE" and motives and all(m in MOTIVES for m in motives) and len(motives) == plan["legs"])
    out.append({"rule": "camera-motive", "ok": bool(good) and len(legs) <= max(plan.get("legs", 0), 0),
                "severity": "block", "grammar": "A59 R-C1",
                "evidence": {"shot": plan["shot"], "motives": motives, "planned_legs": plan.get("legs"),
                             "drawn_legs": len(legs), "fix": None if good else
                             "every move names its motive (ESTABLISH, ARRIVE, REVEAL, FOLLOW, LEAVE), or the shot "
                             "is a HOLD"}})
    if plan["shot"] == "HOLD":
        moving = [g for g in tl["segments"] if g["kind"] != "hold"
                  and any(abs(g["a"][k] - g["b"][k]) > 1e-9 for k in ("x", "y", "z"))]
        out.append({"rule": "camera-hold", "ok": not moving, "severity": "block", "grammar": "A59 R-C4",
                    "evidence": {"segments": [g["kind"] for g in tl["segments"]],
                                 "fix": None if not moving else "a HOLD rests: no creep, no drift"}})
    cue = plan.get("cue")
    arrives = plan.get("motive") in ("ARRIVE", "ESTABLISH") or (
        (plan.get("motives") or [])[-1:] == ["ARRIVE"] and plan.get("on_word") is not False)
    if cue is not None and plan["shot"] == "MOVE" and arrives and legs:
        # the leg that arrives: the first for a single ARRIVE, the last after a REVEAL across the picture
        land = legs[-1]["t1"] if plan.get("motive") == "REVEAL" else legs[0]["t1"]
        onset = cue["t"]
        tol = ARRIVE_TOL_S + max(0.0, (cue.get("lead_s") or 0.0) - ARRIVE_LEAD_S)
        okw = land is not None and abs(land - onset) <= tol + 1e-6
        out.append({"rule": "arrive-on-word", "ok": okw, "severity": "warn", "grammar": "A59 R-C5, A39",
                    "evidence": {"word": cue["word"], "onset_s": onset, "lands_s": land, "tolerance_s": round(tol, 3),
                                 "fix": None if okw else "the move lands on the word that names its subject"}})
    z_end = tl["stops"][-1]["z"]
    sz = plan.get("size")
    band_ok = not (sz == "MEDIUM" and not (MEDIUM_BAND[0] - 1e-6 <= z_end <= MEDIUM_BAND[1] + 1e-6))
    held_end = tl["dur"] - (legs[-1]["t1"] if legs else 0.0)
    dur_ok = not ((sz == "WIDE" and plan["shot"] == "HOLD" and tl["dur"] < WIDE_MIN_S)
                  or (sz == "CLOSE" and held_end < CLOSE_MIN_S))
    out.append({"rule": "shot-size", "ok": band_ok and dur_ok, "severity": "warn", "grammar": "A59 R-C6, A39",
                "evidence": {"size": sz, "z_end": round(z_end, 4), "held_end_s": round(held_end, 3),
                             "bands": {"WIDE": [1.0, WIDE_MAX], "MEDIUM": list(MEDIUM_BAND), "CLOSE": [CLOSE_MIN, None]},
                             "floors_s": {"WIDE": WIDE_MIN_S, "CLOSE": CLOSE_MIN_S}}})
    ts = plan.get("text_smart") or {}
    if ts.get("caption_bands") and not ts.get("named_text"):
        okc = ts.get("caption_share_end", 0.0) <= CAPTION_IN_REST + 1e-9
        out.append({"rule": "camera-caption", "ok": okc, "severity": "warn", "grammar": "text-smart (founder 2026-12-11)",
                    "evidence": {"caption_share_end": ts.get("caption_share_end"), "max": CAPTION_IN_REST,
                                 "fix": None if okc else "the words name no text: the camera ends on the picture, "
                                 "not its printed caption (only the A7 whole-picture sweep may pass over it)"}})
    if "line_px_1080" in ts:
        okl = ts["line_px_1080"] >= LEGIBLE_LINE_PX - 1e-9
        out.append({"rule": "camera-text-legible", "ok": okl, "severity": "warn",
                    "grammar": "text-smart (founder 2026-12-11)",
                    "evidence": {"line_px_1080": ts["line_px_1080"], "min": LEGIBLE_LINE_PX,
                                 "fix": None if okl else "the named text is framed too small to read: push deeper"}})
    if "reading_dx" in ts:
        okr = ts["reading_dx"] >= -1e-6
        out.append({"rule": "camera-text-reading", "ok": okr, "severity": "warn",
                    "grammar": "text-smart (founder 2026-12-11)",
                    "evidence": {"reading_dx": ts["reading_dx"], "fix": None if okr else
                                 "text wider than the frame is travelled in reading direction (left to right)"}})
    out.append({"rule": "cine-ask-writer", "ok": not plan.get("ask_writer"), "severity": "warn", "grammar": "A59 R-C9",
                "evidence": {"fix": None if not plan.get("ask_writer") else
                             "two or more faces and a name the ledger does not bind: give the shot subject_at "
                             "{at: <the name as spoken>, region: <face-n or a ledger person>}; held WIDE until then"}})
    return out


def camera_mix(plans: list[dict]) -> dict:
    """R-C10 (guidance, per film): HOLD or a single slow push on >= 25% of the planned stills; flat pans at the
    fill <= 20%; moves that start and end on the whole picture <= 10% (a HOLD is a rest, never counted as one).
    A still the law keeps flat (``exempt``: ``no_zoom``, A47, or a softness cap with no room to push, A41) is no
    choice of the planner's: it is reported and left out of the shares."""
    exempt = [p for p in plans if p.get("exempt")]
    plans = [p for p in plans if not p.get("exempt")]
    n = len(plans)
    if not n:
        return {"ok": True, "stills": 0, "exempt": len(exempt)}
    calm = sum(1 for p in plans if p["shot"] == "HOLD" or (p["legs"] == 1 and p.get("motive") in ("ARRIVE", "ESTABLISH")))
    flat = sum(1 for p in plans if p.get("flat_pan"))
    whole = sum(1 for p in plans if p.get("whole_whole"))
    ok = calm / n >= 0.25 and flat / n <= 0.20 and whole / n <= 0.10
    return {"ok": ok, "stills": n, "exempt": len(exempt), "hold_or_push": round(calm / n, 3),
            "flat_pans": round(flat / n, 3),
            "whole_whole": round(whole / n, 3), "guides": {"hold_or_push_min": 0.25, "flat_pans_max": 0.20,
                                                          "whole_whole_max": 0.10}}


def mix_flags(tl: dict, plan: dict | None = None) -> dict:
    """For ``camera_mix``: a flat pan at the fill (a move at z 1 start and end), whole-to-whole (a move that starts
    and ends on the fill; a HOLD has no move, so it is a rest and never counted), and ``exempt`` when the plan says
    the law kept the move flat."""
    st = tl["stops"]
    legs = [g for g in drawn_legs(tl) if g["kind"] == "move"]
    flat = bool(legs) and all(abs(s["z"] - 1.0) < 0.02 for s in (st[0], st[-1]))
    return {"flat_pan": flat and any(math.hypot(*g["pan"]) >= LEG_MIN_PAN for g in legs),
            "whole_whole": bool(legs) and abs(st[0]["z"] - 1.0) < 0.02 and abs(st[-1]["z"] - 1.0) < 0.02,
            "exempt": (plan or {}).get("exempt")}


# --------------------------------------------------------------------------
# R-C8: FILL is not a screenplay word; the migration
# --------------------------------------------------------------------------

STILL_KINDS = ("archive_still", "drawn")


def fill_shots(play: dict) -> list[str]:
    """Still shots that still say ``preset: FILL`` (refused at plan time, R-C8)."""
    return [s.get("id") for part in play.get("parts", []) for s in part.get("shots", [])
            if s.get("kind") in STILL_KINDS and str(s.get("preset") or "").upper() == "FILL"]


def migrate(play: dict) -> tuple[dict, list[str]]:
    """Drop ``preset: FILL`` from every still shot: the cinematographer owns it now. Nothing else changes."""
    play = json.loads(json.dumps(play))
    done = []
    for part in play.get("parts", []):
        for s in part.get("shots", []):
            if s.get("kind") in STILL_KINDS and str(s.get("preset") or "").upper() == "FILL":
                s.pop("preset")
                done.append(s.get("id"))
    return play, done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m studio.engine.cinematographer")
    sub = ap.add_subparsers(dest="cmd", required=True)
    mg = sub.add_parser("migrate", help="retire FILL from a screenplay's still shots (R-C8)")
    mg.add_argument("film", type=Path)
    mg.add_argument("--write", action="store_true", help="write it back (the old one kept as screenplay.pre-a59.json)")
    mg.add_argument("--screenplay", default="screenplay.json")
    pl = sub.add_parser("plan", help="the shot list for a film's stills (plan only, nothing rendered)")
    pl.add_argument("film", type=Path)
    pl.add_argument("--json", type=Path)
    pl.add_argument("--height", type=int, default=1080)
    a = ap.parse_args(argv)
    if a.cmd == "migrate":
        p = a.film / a.screenplay
        play = json.loads(p.read_text(encoding="utf-8"))
        new, done = migrate(play)
        print(f"{p}: {len(done)} still shot(s) said FILL" + (f": {', '.join(map(str, done))}" if done else ""))
        if a.write and done:
            bak = p.with_name(p.stem + ".pre-a59.json")
            if not bak.exists():
                bak.write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
            p.write_text(json.dumps(new, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"wrote {p} (was kept as {bak.name})")
        return 0
    from studio.engine import render as R
    from studio.engine.journal import Journal
    W, H = R.frame_size(a.height)
    j = Journal(film=f"{a.film.name}-cine-plan")
    plan = R.build_plan(a.film.resolve(), W=W, H=H, burn_subtitles=False, journal=j, write_overlays=False,
                        draft=True, voice_lints="off")
    rows, plans = [], []
    for s in plan["shots"]:
        sp = (s.get("_cam") or {}).get("shot_plan")
        if sp is None:
            continue
        plans.append(sp)
        rows.append({"id": s["id"], "size": sp["size"], "shot": sp["shot"], "motives": sp.get("motives"),
                     "cue": sp.get("cue"), "target": sp.get("target"), "why": sp["why"],
                     "ask_writer": sp["ask_writer"], "measured": sp["measured"]})
        cue = sp.get("cue") or {}
        print(f"{s['id']:<10} {sp['size']:<7} {sp['shot']:<5} {'+'.join(sp.get('motives') or []) or '-':<16} "
              f"{(cue.get('word') or '-')!s:<18} {sp['why']}")
    print(f"{len(rows)} stills planned; mix {json.dumps(camera_mix(plans))}")
    if a.json:
        a.json.write_text(json.dumps(rows, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
