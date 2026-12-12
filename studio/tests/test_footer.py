"""The speaker footer (founder ruling 2026-12-11): "for voiceovers the lower third should shrink into a small footer
and appear every 15-20 seconds or appropriate while its playing. Especially on longer ones. Its important for people
to not miss it." The name only (A56 keeps the computer-voice disclosure in the sources data; CoS 2026-12-11)."""

from __future__ import annotations

import numpy as np
from PIL import Image

from studio.engine import footer as FT
from studio.engine import motion as M

SPAN = M.LT_MAX_S
EXIT = M.LT["exit"]


def lt(start, name="Hassan", kind="speaker", id_="T1"):
    return {"id": id_, "start": start, "end": start + SPAN, "end_s": start + SPAN, "lines": [name, "doctor, 1974"],
            "kind": kind, "flag": None}


def voice(id_, start, end, name="Hassan"):
    return {"id": id_, "name": name, "start": start, "end": end}


def words_of(line, start, end, text):
    ws = text.split()
    step = (end - start) / len(ws)
    return [{"w": w, "t": start + k * step, "line": line} for k, w in enumerate(ws)]


def test_a_short_voice_keeps_its_one_lower_third_and_a_footer_to_its_end():
    rec, foot, named = FT.plan([lt(10.0)], [voice("R:1", 10.0, 19.0)], [], exit_s=EXIT)
    assert rec == []
    assert len(foot) == 1 and foot[0]["shrink"] and foot[0]["name"] == "Hassan"
    assert foot[0]["start"] == round(10.0 + SPAN - EXIT, 4) and foot[0]["end"] == 19.0 + FT.TAIL_S
    assert FT.unnamed(named[0]["start"], named[0]["end"], named[0]["spans"]) == 0.0


def test_a_long_voice_brings_the_full_lower_third_back_every_15_to_20_s_on_a_pause():
    ws = (words_of("R:1", 10.0, 26.0, "One two three four five six seven eight nine ten eleven. Twelve") +
          words_of("R:2", 27.0, 60.0, " ".join(["word"] * 40)))
    vs = [voice("R:1", 10.0, 26.0), voice("R:2", 27.0, 60.0)]
    rec, foot, named = FT.plan([lt(10.0)], vs, ws, exit_s=EXIT)
    starts = [10.0] + [r["start"] for r in rec]
    assert len(rec) >= 2
    for a, b in zip(starts, starts[1:]):
        assert 15.0 - 1e-6 <= b - a <= 20.0 + 1e-6
    assert rec[0]["start"] == 27.0                       # R:2's own start: a pause between lines
    assert all(r["recur_of"] == "T1" and abs(r["end"] - r["start"] - SPAN) < 1e-3 for r in rec)
    assert all(r["end"] <= 60.0 + 1e-6 for r in rec)
    # the footer is on between the full ones, and the name is never off screen for more than 20 s
    gap = FT.unnamed(named[0]["start"], named[0]["end"], named[0]["spans"])
    assert gap <= 1e-6
    assert all(f["end"] <= r["start"] + 1e-6 or f["start"] >= r["end"] - EXIT - 1e-6 for f in foot for r in rec)


def test_a_recurrence_lands_after_a_punctuation_mark_when_no_line_starts_in_the_window():
    text = " ".join(["word"] * 24) + ". Then " + " ".join(["more"] * 45)
    ws = words_of("R:1", 0.0, 50.0, text)
    rec, _, _ = FT.plan([lt(0.0)], [voice("R:1", 0.0, 50.0)], ws, exit_s=EXIT)
    then = next(w["t"] for w in ws if w["w"] == "Then")
    assert 15.0 <= then <= 20.0 and rec[0]["start"] == round(then, 4)


def test_another_voice_ends_the_run_and_the_footer_with_it():
    vs = [voice("R:1", 10.0, 18.0), voice("N:1", 18.5, 25.0, name="narrator-x"), voice("R:2", 25.5, 40.0)]
    rec, foot, named = FT.plan([lt(10.0)], vs, [], exit_s=EXIT)
    assert named[0]["lines"] == ["R:1"] and foot[-1]["end"] == 18.0 + FT.TAIL_S and rec == []


def test_the_footer_steps_aside_for_an_overlay_or_another_lower_third():
    vs = [voice("R:1", 0.0, 30.0)]
    rec, foot, _ = FT.plan([lt(0.0)], vs, [], exit_s=EXIT, busy=[(12.0, 15.0)])
    assert all(f["end"] <= 12.0 or f["start"] >= 15.0 for f in foot)
    assert any(f["start"] == 15.0 and not f["shrink"] for f in foot)        # it comes back, faded in


def test_a_place_lower_third_has_no_footer():
    rec, foot, named = FT.plan([lt(0.0, kind="place")], [voice("R:1", 0.0, 30.0)], [], exit_s=EXIT)
    assert (rec, foot, named) == ([], [], [])


def test_unnamed_measures_the_longest_uncovered_stretch():
    assert FT.unnamed(0.0, 60.0, [(0.0, 6.0), (30.0, 36.0)]) == 24.0
    assert FT.unnamed(0.0, 10.0, [(0.0, 10.0)]) == 0.0


def _ink(img, box):
    a = np.asarray(img.convert("RGB"), dtype=np.int32)[box[1]:box[3], box[0]:box[2]]
    return int(a.max())


def test_the_footer_is_drawn_small_at_the_bottom_left_clear_of_the_mark():
    fonts = M.Fonts()
    base = Image.new("RGB", (1280, 720), (0, 0, 0))
    out = M.footer_frame(base, 5.0, start=0.0, end=10.0, name="Hassan", fonts=fonts)
    L = M.Layout(1280, 720)
    lay = M.footer_layout(L, "Hassan", fonts)
    assert lay["baseline"] > L.h(M.LT["bottom"]) - 1                       # below the lower third's own bottom
    assert _ink(out, (0, int(lay["top"]), int(L.w(30)), 720)) > 100        # bottom left: ink
    assert _ink(out, (int(L.w(60)), 0, 1280, 720)) == 0                     # the right side (mark, watermark): none
    assert _ink(out, (0, 0, 1280, int(lay["top"]) - 20)) == 0
    assert M.footer_top(L, "Hassan", fonts) < lay["top"]


def test_the_footer_springs_out_of_the_name_and_cuts_with_reduced_motion():
    fonts = M.Fonts()
    base = Image.new("RGB", (1280, 720), (0, 0, 0))
    lines = (["Hassan", "doctor, 1974"], "speaker", None)
    early = M.footer_frame(base, 0.02, start=0.0, end=10.0, name="Hassan", fonts=fonts, shrink_from=lines)
    late = M.footer_frame(base, 3.0, start=0.0, end=10.0, name="Hassan", fonts=fonts, shrink_from=lines)
    cut = M.footer_frame(base, 0.02, start=0.0, end=10.0, name="Hassan", fonts=fonts, shrink_from=lines, reduced=True)
    assert np.array_equal(np.asarray(cut), np.asarray(late))                # reduced motion: at rest from the start
    assert not np.array_equal(np.asarray(early), np.asarray(late))           # otherwise it travels
    off = M.footer_frame(base, 10.0, start=0.0, end=10.0, name="Hassan", fonts=fonts)
    assert np.array_equal(np.asarray(off.convert("RGB")), np.asarray(base))
