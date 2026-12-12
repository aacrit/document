"""The camera law (founder ruling 2026-12-11, "Never start from still"): every shot is fully static, or in motion from
its first frame to its last, the move already at speed at the in point and still at speed at the out point.
``overlays.framing_at`` re-times every planned path (tours, FILL, FIND, brackets) so; ``camera-in-motion`` refuses
a visible ease or a rest."""

from __future__ import annotations

import math

import pytest

from studio.engine import motion as M
from studio.engine import overlays as OV

FPS = 24.0
WHOLE = {"z": 1.0, "x": 0.5, "y": 0.5}
FILL_END = {"z": 1.4, "x": 0.45, "y": 0.5}


def _fill(dur=10.0):
    """A34's FILL as planned: whole for open_s, a rostrum push over move_s, then a hold."""
    return {"path": [dict(WHOLE), dict(FILL_END)], "open_s": 2.5, "move_s": 6.0, "clamp": "image"}


def _steps(cam, dur, fps=FPS):
    n = int(math.floor(dur * fps))
    fs = [OV.framing_at(cam, min(k / fps, dur - 1e-6), dur) for k in range(n + 1)]
    return fs, [OV._step(a, b) for a, b in zip(fs, fs[1:])]


def test_a_planned_fill_with_holds_is_one_move_at_one_speed_from_the_first_frame_to_the_last():
    cam, dur = _fill(), 10.0
    raw = [OV.raw_framing_at(cam, t, dur) for t in (0.0, 1.0, 9.5)]
    assert raw[0] == raw[1] and raw[2]["z"] == pytest.approx(FILL_END["z"])        # the plan held at both ends
    fs, steps = _steps(cam, dur)
    assert fs[0] == pytest.approx(WHOLE)                                            # A7: still the whole picture first
    assert fs[-1]["z"] == pytest.approx(FILL_END["z"], abs=2e-3)
    med = sorted(steps)[len(steps) // 2]
    assert min(steps) > 0.9 * med and max(steps) < 1.1 * med                        # at speed at both ends, no rest
    assert OV.motion_check(cam, dur, FPS)["ok"]


def test_the_raw_plan_would_fail_the_lint():
    """The same plan drawn as planned (eased from rest, settling to rest) is what the lint refuses."""
    cam, dur = _fill(), 10.0
    raw = dict(cam)

    def raw_steps():
        n = int(dur * FPS)
        fs = [OV.raw_framing_at(raw, k / FPS, dur) for k in range(n + 1)]
        return [OV._step(a, b) for a, b in zip(fs, fs[1:])]
    st = raw_steps()
    moving = [x for x in st if x > 0]
    med = sorted(moving)[len(moving) // 2]
    assert st[0] < 0.5 * med and st[-1] < 0.5 * med                                 # rest at both ends, as planned


def test_a_static_camera_stays_static():
    cam = {"path": [dict(FILL_END)], "open_s": 0.0, "clamp": "image"}
    fs, steps = _steps(cam, 5.0)
    assert all(f == pytest.approx(FILL_END) for f in fs) and max(steps) == 0.0
    chk = OV.motion_check(cam, 5.0, FPS)
    assert chk["ok"] and chk["pieces"] == [{"from_s": 0.0, "to_s": 5.0, "moves": False, "ok": True}]


def test_a_hard_cut_inside_a_shot_makes_static_pieces():
    """still > cut to medium > cut to close: each piece holds its own framing, no move between them."""
    medium, close = {"z": 1.5, "x": 0.5, "y": 0.45}, {"z": 2.2, "x": 0.52, "y": 0.4}
    segs = [{"t0": 0.0, "t1": 3.0, "a": WHOLE, "b": WHOLE, "kind": "hold"},
            {"t0": 3.0, "t1": 6.0, "a": medium, "b": medium, "kind": "hold"},
            {"t0": 6.0, "t1": 9.0, "a": close, "b": close, "kind": "hold"}]

    class Cam(dict):
        pass
    cam = {"tour": {"segments": segs, "cuts": [3.0, 6.0], "size": [1000.0, 800.0], "stops": [], "dur": 9.0},
           "W": 1920, "H": 1080, "path": [], "open_s": 0.0}
    from studio.engine import tour as T
    orig = T.to_frame
    try:
        T.to_frame = lambda f, size, W, H: dict(f)                                   # picture space is frame space here
        assert OV.framing_at(cam, 1.0, 9.0) == pytest.approx(WHOLE)
        assert OV.framing_at(cam, 4.0, 9.0) == pytest.approx(medium)
        assert OV.framing_at(cam, 8.9, 9.0) == pytest.approx(close)
        chk = OV.motion_check(cam, 9.0, FPS)
        assert chk["ok"] and [p["moves"] for p in chk["pieces"]] == [False, False, False]
    finally:
        T.to_frame = orig


def test_the_lint_refuses_an_eased_move(monkeypatch):
    """A camera drawn eased (the law bypassed) is refused: its end steps are far under its median."""
    cam, dur = _fill(), 10.0
    monkeypatch.setattr(OV, "framing_at", lambda c, t, d, fps=None: M.rostrum_framing(t, d, WHOLE, FILL_END))
    chk = OV.motion_check(cam, dur, FPS)
    assert not chk["ok"] and chk["pieces"][0]["eased_ends"]


def test_the_law_never_writes_onto_the_camera():
    """The camera dict is part of a shot's cache key: the law's table lives in the module, never on it."""
    cam = _fill()
    before = dict(cam)
    OV.framing_at(cam, 3.0, 10.0)
    assert cam == before


def test_a_slow_sweep_then_a_push_still_shows_the_whole_picture():
    """NFA 5.25 (2026-12-12): REVEAL then ARRIVE on a 16:9-ish scan with someone unlocated. The sweep's far end
    (t 1.5) was neither a dip nor a slow stretch, so the law ran start to finish in one leg and never showed the
    whole (A7). A tour's own stops are always anchors."""
    from studio.engine import render as R
    from studio.engine import tour as T
    size, dur, fps = (3551, 2037), 5.733, 24.0
    stops = [{"t": 0.0, "z": 1.0, "x": 0.5, "y": 0.49, "rest": True},
             {"t": 1.5, "z": 1.0, "x": 0.5, "y": 0.51, "rest": True},
             {"t": 4.733, "z": 1.3, "x": 0.429, "y": 0.623, "rest": True}]
    tl = T.build(stops, dur, size, 16 / 9, 3.0)
    assert T.covered(T.windows_of(tl), T.whole_box(size, 16 / 9), size)              # the plan shows it whole
    cam = {"tour": tl, "W": 1920, "H": 1080, "clamp": "image", "fps": fps}
    ws = [w for _, w in R.still_windows(cam, {"_dur": dur}, size, 1920, 1080, fps)]
    assert T.covered(ws, T.whole_box(size, 16 / 9), size)                            # and so does the law
    assert OV.motion_check(cam, dur, fps)["ok"]
