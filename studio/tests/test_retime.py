"""Free trims (retime.py, founder ruling 2026-12-10): the edited V1 as a time map, the screenplay re-timed through it,
the whole-score take re-cut at the same points."""

from __future__ import annotations

import math

import numpy as np
import pytest

from studio.engine import retime as RT

FPS = 24.0


def _layers():
    """Three shots of 48 frames (A, B, C), each plate with a 24-frame head and tail."""
    plates = [{"shot": s, "file": f"plates/{s}.0123456789abcdef.mov", "record_in": 48 * k, "record_out": 48 * (k + 1),
               "plate_in": 24, "frames": 96} for k, s in enumerate("ABC")]
    runs = [{"plate": p["shot"], "record_in": p["record_in"], "record_out": p["record_out"]} for p in plates]
    return {"fps": FPS, "plates": plates, "timeline": {"runs": runs}}


def _v1(*items):
    return [{"file": f"C:/r/layers/plates/{s}.0123456789abcdef.mov", "record_in": r, "duration": n, "source_in": s0}
            for s, r, n, s0 in items]


def test_an_untouched_v1_is_the_identity():
    segs = RT.time_map(_layers(), _v1(("A", 0, 48, 24), ("B", 48, 48, 24), ("C", 96, 48, 24)))
    assert RT.is_identity(segs, _layers())


def test_a_ripple_tail_trim_moves_everything_after_it():
    segs = RT.time_map(_layers(), _v1(("A", 0, 36, 24), ("B", 36, 48, 24), ("C", 84, 48, 24)))
    assert [(s.shot, s.old, s.new, s.n) for s in segs] == [("A", 0, 0, 36), ("B", 48, 36, 48), ("C", 96, 84, 48)]
    assert RT.map_frame(segs, 60) == 48 and RT.map_frame(segs, 40, side="none") is None
    assert RT.map_frame(segs, 40, side="in") == 36 and RT.map_frame(segs, 40, side="out") == 36


def test_a_head_trim_and_a_handle_extension():
    segs = RT.time_map(_layers(), _v1(("A", 0, 48, 24), ("B", 48, 36, 36), ("C", 84, 60, 12)))
    assert [(s.old, s.new, s.n) for s in segs] == [(0, 0, 48), (60, 48, 36), (84, 84, 60)]


@pytest.mark.parametrize("items,msg", [
    ((("A", 0, 48, 24), ("C", 48, 48, 24), ("B", 96, 48, 24)), "reordering"),
    ((("A", 0, 48, 24), ("B", 50, 46, 24)), "gap"),
    ((("A", 0, 48, 24), ("B", 40, 48, 24)), "overlap"),
    ((("A", 0, 48, 60),), "handles"),
    ((("A", 6, 42, 24),), "first frame"),
])
def test_what_is_not_a_trim_is_refused(items, msg):
    with pytest.raises(RT.RetimeRefused, match=msg):
        RT.time_map(_layers(), _v1(*items))


def test_a_v1_item_that_is_not_a_plate_is_refused():
    with pytest.raises(RT.RetimeRefused, match="not one of the route's plates"):
        RT.time_map(_layers(), [{"file": "x.mov", "record_in": 0, "duration": 48, "source_in": 0}])


def _play():
    return {"title": "T", "runtime_target_s": 6.0,
            "music": [{"id": "m1", "kind": "music", "start_s": 0.5, "end_s": 5.5},
                      {"id": "take", "kind": "music", "take": True, "start_s": 0, "end_s": 6.0}],
            "moments": [{"id": "sil", "start_s": 1.6, "end_s": 1.9, "silence": "intended"}],
            "subtitle_source": [{"ref": "L2", "start_s": 2.5, "end_s": 3.5, "en": "two"},
                                {"ref": "LTX", "start_s": 4.2, "end_s": 4.8, "en": "[a speaker]"},
                                {"ref": "L3", "start_s": 4.0, "end_s": 4.5, "en": "gone"}],
            "parts": [{"id": "p", "shots": [
                {"id": "A", "kind": "archive_still", "start_s": 0.0, "dur_s": 2.0},
                {"id": "B", "kind": "archive_video", "start_s": 2.0, "in_s": 10.0, "out_s": 12.0, "asset": "FV"},
                {"id": "C", "kind": "card", "start_s": 4.0, "dur_s": 2.0}],
                "lines": [{"id": "L1", "kind": "narration", "start_s": 0.2},
                          {"id": "L2", "kind": "narration", "start_s": 2.5},
                          {"id": "L3", "kind": "reading", "start_s": 4.0}],
                "text": [{"id": "LTX", "start_s": 4.2, "end_s": 4.8}], "cues": []}]}


def test_the_screenplay_follows_the_trims():
    # A loses its last half second (12 frames); B loses its first 6 frames (0.25 s); C is untouched
    segs = RT.time_map(_layers(), _v1(("A", 0, 36, 24), ("B", 36, 42, 30), ("C", 78, 48, 24)))
    play, log = RT.retime_play(_play(), fps=FPS, segs=segs, line_starts={"L2": 60.0}, removed_lines={"L3"})
    sh = {s["id"]: s for s in play["parts"][0]["shots"]}
    assert sh["A"] == dict(sh["A"], start_s=0.0, dur_s=1.5)
    assert (sh["B"]["start_s"], sh["B"]["in_s"], sh["B"]["out_s"]) == (1.5, 10.25, 12.0)
    assert (sh["C"]["start_s"], sh["C"]["dur_s"]) == (3.25, 2.0)
    lines = {ln["id"]: ln["start_s"] for ln in play["parts"][0]["lines"]}
    assert lines == {"L1": 0.2, "L2": 2.5}                  # L2 where its clip now plays; L3 deleted by the founder
    subs = {c["ref"]: (c["start_s"], c["end_s"]) for c in play["subtitle_source"]}
    assert subs["L2"] == (2.5, 3.5) and "L3" not in subs     # a caption moves exactly with its words
    assert subs["LTX"] == (3.45, 4.05)                       # the rest through the map
    assert play["parts"][0]["text"][0]["start_s"] == 3.45
    assert play["moments"] == []                             # the silence's whole span was trimmed away
    m1 = next(c for c in play["music"] if c["id"] == "m1")
    assert (m1["start_s"], m1["end_s"]) == (0.5, 4.75)
    take = next(c for c in play["music"] if c["id"] == "take")
    assert take["end_s"] == 5.25 and play["runtime_target_s"] == 5.25
    whats = [x["what"] for x in log]
    assert "line removed" in whats and "shot re-timed" in whats and any("removed" in w for w in whats)


def test_a_clip_whose_points_live_in_its_ledger_gets_them_moved():
    play = _play()
    b = play["parts"][0]["shots"][1]
    del b["in_s"], b["out_s"]
    b["dur_s"] = 2.0
    segs = RT.time_map(_layers(), _v1(("A", 0, 48, 24), ("B", 48, 42, 30), ("C", 90, 48, 24)))
    with pytest.raises(RT.RetimeRefused, match="ledger"):
        RT.retime_play(play, fps=FPS, segs=segs, line_starts={"L2": 60.0}, removed_lines={"L3"})
    new, _ = RT.retime_play(play, fps=FPS, segs=segs, line_starts={"L2": 60.0}, removed_lines={"L3"},
                            clip_inout=lambda sh: (10.0, 12.0))
    sh = new["parts"][0]["shots"][1]
    assert (sh["start_s"], sh["in_s"], sh["out_s"]) == (2.0, 10.25, 12.0)


def test_a_line_left_in_a_trimmed_span_is_refused():
    segs = RT.time_map(_layers(), _v1(("A", 0, 12, 24), ("B", 12, 48, 24), ("C", 60, 48, 24)))
    play = _play()
    play["parts"][0]["lines"] = [{"id": "L1", "kind": "narration", "start_s": 1.0}]
    with pytest.raises(RT.RetimeRefused, match="L1 .* trimmed span"):
        RT.retime_play(play, fps=FPS, segs=segs, line_starts={}, removed_lines=set())


def test_the_take_is_cut_where_the_picture_was_with_an_equal_power_join(tmp_path):
    import soundfile as sf
    sr = 48000
    t = np.arange(6 * sr) / sr
    x = np.stack([np.sin(2 * math.pi * 220 * t), np.sin(2 * math.pi * 330 * t)], axis=1).astype(np.float32) * 0.5
    wav = tmp_path / "take.wav"
    sf.write(str(wav), x, sr, subtype="FLOAT")
    segs = RT.time_map(_layers(), _v1(("A", 0, 36, 24), ("B", 36, 48, 24), ("C", 84, 48, 24)))
    got = RT.splice_take(wav, segs, FPS, tmp_path / "out.wav")
    y, _ = sf.read(got["file"], dtype="float32", always_2d=True)
    assert len(y) == int(5.5 * sr) and len(got["joins"]) == 1 and got["joins"][0]["at_s"] == 1.5
    np.testing.assert_allclose(y[: int(1.4 * sr)], x[: int(1.4 * sr)], atol=1e-6)            # before the join: as was
    np.testing.assert_allclose(y[int(1.6 * sr):], x[int(2.1 * sr):int(2.1 * sr) + len(y) - int(1.6 * sr)], atol=1e-6)
    j = int(1.5 * sr)
    assert np.max(np.abs(y[j - 1200:j + 1200])) <= 0.5 * math.sqrt(2) + 1e-3                 # no doubled level


def test_a_manifests_times_follow_the_map():
    segs = RT.time_map(_layers(), _v1(("A", 0, 36, 24), ("B", 36, 48, 24), ("C", 84, 48, 24)))
    doc = {"spans": [{"role": "bed", "start_s": 0.0, "end_s": 1.8}, {"role": "door", "start_s": 1.6, "end_s": 1.9},
                     {"role": "bed", "start_s": 2.0, "end_s": 6.0, "dur_s": 4.0}]}
    out = RT._map_times(doc, segs, FPS)
    assert out["spans"] == [{"role": "bed", "start_s": 0.0, "end_s": 1.5},
                            {"role": "bed", "start_s": 1.5, "end_s": 5.5, "dur_s": 4.0}]


# --------------------------------------------------------------------------
# End to end on the fixture film: route -> a ripple trim -> retime -> the route again -> finish
# --------------------------------------------------------------------------

import json  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
from pathlib import Path  # noqa: E402

from studio.engine import finish as F  # noqa: E402
from studio.engine import journal as J  # noqa: E402
from studio.engine import layers as LY  # noqa: E402
from studio.engine import render as R  # noqa: E402
from conftest import HEIGHT, WORKERS  # noqa: E402


def _trim_edits(route: Path, k: int) -> tuple[dict, str]:
    """edits.json as loom's deliver writes it for a ripple trim of k frames off the tail of the first still whose
    last 2 s hold no line, every later item moved k earlier."""
    lj = json.loads((route / "layers" / "layers.json").read_text(encoding="utf-8"))
    sj = json.loads((route / "stems" / "stems.json").read_text(encoding="utf-8"))
    fps, sr = float(lj["fps"]), int(sj["sample_rate"])
    lines_at = [int(ln["content_start_sample"]) / sr * fps for ln in sj["lines"]]
    dis_into = {d["to"] for d in lj["timeline"]["dissolves"]}
    pick = None
    for i, r in enumerate(lj["timeline"]["runs"][:-1]):
        nxt = lj["timeline"]["runs"][i + 1]
        p = next(p for p in lj["plates"] if p["shot"] == r["plate"])
        if p["kind"] == "archive_still" and nxt["plate"] not in dis_into and p["dissolve_out_frames"] == 0 \
                and not any(r["record_out"] - 2 * fps <= f < r["record_out"] for f in lines_at) \
                and not any(x["record"] >= r["record_out"] - k - 1 and x["record"] < r["record_out"]
                            for x in lj["timeline"]["levels"]):
            pick = r
            break
    assert pick is not None, "the fixture has no still to trim"
    cut = pick["record_out"]
    video = []
    for r in lj["timeline"]["runs"]:
        p = next(p for p in lj["plates"] if p["shot"] == r["plate"])
        n = r["record_out"] - r["record_in"] - (k if r is pick else 0)
        video.append({"track": 1, "file": p["file"], "record_in": r["record_in"] - (k if r["record_in"] >= cut else 0),
                      "duration": n, "source_in": p["plate_in"]})
    audio = []
    for ln in sj["lines"]:
        f = int(ln["start_sample"]) * fps / sr
        audio.append({"file": ln["file"], "record_in": int(round(f)) - (k if f >= cut else 0)})
    return {"v": 1, "timeline": {"video": video, "audio": audio}}, pick["plate"]


@pytest.fixture(scope="module")
def retimed(film_safe, tmp_path_factory):
    route = tmp_path_factory.mktemp("retime-route")
    R.render(film_safe, route, height=HEIGHT, workers=WORKERS, min_free_gb=1, write_layers=True, write_stems=True,
             no_master=True)
    before = {p.name: J.sha256_file(p) for p in (route / "layers" / "plates").glob("*.mov")}
    old_frames = json.loads((route / "layers" / "layers.json").read_text(encoding="utf-8"))["frames"]
    k = 12
    edits, shot = _trim_edits(route, k)
    rec = RT.retime(film_safe, route, edits)
    s = R.render(film_safe, route, height=HEIGHT, workers=WORKERS, min_free_gb=1, write_layers=True, write_stems=True,
                 no_master=True, use_fitted=True)
    return {"route": route, "film": film_safe, "k": k, "shot": shot, "rec": rec, "summary": s, "before": before,
            "old_frames": old_frames}


def test_the_re_run_route_keeps_every_plate_and_is_k_frames_shorter(retimed):
    route = retimed["route"]
    lj = json.loads((route / "layers" / "layers.json").read_text(encoding="utf-8"))
    assert lj["frames"] == retimed["old_frames"] - retimed["k"] == retimed["rec"]["frames"]
    assert lj["retimed"]["plates_rendered"] == 0 and lj["draft"] is False
    after = {p.name: J.sha256_file(p) for p in (route / "layers" / "plates").glob("*.mov")}
    assert after == retimed["before"]                                    # no plate rendered, none removed
    assert LY.overlay_frames_on_disk(route / "layers" / "overlay") == lj["frames"]
    sj = json.loads((route / "stems" / "stems.json").read_text(encoding="utf-8"))
    assert sj["run"] == lj["run"] == retimed["summary"]["run"] and sj["sum_check"]["max_abs_error"] <= 2e-5
    fitted = json.loads((route / "screenplay.fitted.json").read_text(encoding="utf-8"))
    sh = next(s for p in fitted["parts"] for s in p["shots"] if s["id"] == retimed["shot"])
    assert any(c["what"] == "shot re-timed" and c["shot"] == retimed["shot"] for c in retimed["rec"]["changes"])
    assert "dur_s" in sh


def test_finish_releases_the_trimmed_film(retimed, tmp_path):
    """The founder's trimmed export (its picture the layers' frames as Resolve composes them, its sound the re-run
    stems) passes finish, and sources.json describes the shorter film."""
    import soundfile as sf
    route, film = retimed["route"], retimed["film"]
    lj = json.loads((route / "layers" / "layers.json").read_text(encoding="utf-8"))
    W, H, n = lj["width"], lj["height"], lj["frames"]
    plates = {p["shot"]: list(LY.read_frames(route / "layers" / p["file"], W, H)) for p in lj["plates"]}
    ovs = list(LY.read_overlay(route / "layers" / "overlay"))
    tl = lj["timeline"]
    dis = {fr["record"]: (d["from"], fr) for d in tl["dissolves"] for fr in d["frames"]}
    lv = {x["record"]: x["level"] for x in tl["levels"]}
    raw = tmp_path / "pic.rgb"
    with open(raw, "wb") as fh:
        for r in tl["runs"]:
            for f in range(r["record_in"], r["record_out"]):
                prev = weight = None
                if f in dis:
                    src, fr = dis[f]
                    prev, weight = plates[src][fr["from_plate_frame"]], fr["weight"]
                fh.write(LY.compose_layers(plates[r["plate"]][r["plate_in"] + f - r["record_in"]], ovs[f], prev=prev,
                                           weight=weight, level=lv.get(f, 1.0)).tobytes())
    sjn = json.loads((route / "stems" / "stems.json").read_text(encoding="utf-8"))
    wav = tmp_path / "prog.wav"
    sf.write(str(wav), F.stems_programme(route, sjn).astype(np.float32), R.AUDIO_RATE, subtype="FLOAT")
    exp = tmp_path / "export.mov"
    p = subprocess.run([R.ffmpeg(), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r",
                        lj["fps_rate"], "-i", str(raw), "-i", str(wav), "-map", "0:v", "-map", "1:a", "-c:v", "libx264",
                        "-crf", "14", "-pix_fmt", "yuv420p", "-vf", "scale=out_color_matrix=bt709:out_range=tv",
                        "-c:a", "pcm_s24le", "-ac", "2", str(exp)], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    s = F.finish(film, route, exp)
    assert s["frames"] == n and s["null"]["n_outside"] == 0
    doc = json.loads((route / "sources.json").read_text(encoding="utf-8"))
    assert doc["frames"] == n and doc["draft"] is False and doc["finish"]["layers_run"] == lj["run"]
