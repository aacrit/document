"""A59: the content-aware rostrum cinematographer (founder rulings 2026-12-07, Fable's Plan 2).

Each rule is tested both ways: the planner and its lints on synthetic regions and word timings (pure, no model),
the regions cache and its gate (R-C7) on the fixture film, FILL's retirement (R-C8), and the pinned OpenCV stack
itself on a tiny image when it is installed here."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pytest

from studio.engine import cinematographer as CG
from studio.engine import regions as RG
from studio.engine import tour as T
from studio.engine import tourlint as TL

ASPECT = 16 / 9


def words(spec, line="L1"):
    """[(word, t), ...] as tour.shot_words gives them (measured)."""
    out = []
    for i, (w, t) in enumerate(spec):
        e = spec[i + 1][1] if i + 1 < len(spec) else t + 0.4
        out.append({"w": w, "n": T.norm_word(w), "i": i, "t": float(t), "line": line, "kind": "narration", "e": e,
                    "m": True})
    return out


def plan(item=None, measured=None, ws=(), *, size=(1920, 1080), dur=8.0, shot=None, last=False, zmax=3.0):
    item = dict({"id": "X", "people": False}, **(item or {}))
    return CG.plan_shot(dict({"id": "S", "kind": "archive_still"}, **(shot or {})), item, measured, list(ws),
                        size=size, dur=dur, t0=0.0, zmax=zmax, face_cap=1.3, last_in_chapter=last)


def tl_of(p, size=(1920, 1080), dur=8.0, zmax=3.0):
    return T.build(p["stops"], dur, size, ASPECT, zmax)


def rules(p, tl, authored=False):
    return {g["rule"]: g for g in CG.grammar_lints(tl, p, authored=authored)}


PLANE = {"faces": [], "text": [], "objects": [{"label": "airplane", "score": 0.9, "x": 0.70, "y": 0.20, "w": 0.12,
                                               "h": 0.08}],
         "saliency": {"x": 0.3, "y": 0.3, "w": 0.4, "h": 0.4, "concentration": 0.3, "peaks": []}}


# --------------------------------------------------------------------------
# R-C4: HOLD is a shot, and the default when the sentence names nothing
# --------------------------------------------------------------------------


def test_nothing_named_holds_and_the_hold_rests():
    p = plan(measured=PLANE, ws=words([("The", 1.0), ("morning", 1.3), ("was", 1.8), ("clear", 2.0)]))
    assert p["shot"] == "HOLD" and p["motives"] == [] and len(p["stops"]) == 1
    tl = tl_of(p)
    assert all(g["kind"] == "hold" for g in tl["segments"])            # no creep, no drift: rest
    r = rules(p, tl)
    assert r["camera-hold"]["ok"] and r["camera-motive"]["ok"] and r["camera-double-back"]["ok"]
    assert TL.min_move_after_cut(tl)["ok"]                              # A54(c) repealed: rest from the cut


def test_a_hold_that_creeps_fails_camera_hold():
    p = plan(measured=PLANE)
    creeping = T.build([{"t": 0.0, "x": 0.5, "y": 0.5, "z": 1.0}], 8.0, (1920, 1080), ASPECT, 3.0)   # the old creep
    assert any(g["kind"] == "creep" for g in creeping["segments"])
    assert not rules(p, creeping)["camera-hold"]["ok"]


def test_a_portrait_rests_at_the_end_that_holds_its_face():
    face = {"faces": [{"x": 0.40, "y": 0.08, "w": 0.2, "h": 0.1, "score": 0.9}], "text": [],
            "saliency": {"x": 0, "y": 0, "w": 1, "h": 1, "concentration": 0.0}}
    p = plan({"people": [{"name": "a sitter", "x": 0.40, "y": 0.08, "w": 0.2, "h": 0.1}]}, face,
             size=(1000, 2000))
    assert p["shot"] == "HOLD"
    assert p["stops"][0]["y"] < 0.4                                     # the top end, where the face is


# --------------------------------------------------------------------------
# R-C1, R-C5: one move with a named motive, arriving on the word
# --------------------------------------------------------------------------


def test_a_named_object_is_arrived_on_at_its_word():
    ws = words([("At", 4.0), ("nine", 4.3), ("the", 4.8), ("plane", 5.6), ("turned", 6.1)])
    p = plan(measured=PLANE, ws=ws)
    assert p["shot"] == "MOVE" and p["motives"] == ["ARRIVE"] and p["cue"]["word"] == "plane"
    assert p["target"]["kind"] == "object"
    tl = tl_of(p)
    r = rules(p, tl)
    assert r["camera-motive"]["ok"] and r["arrive-on-word"]["ok"] and r["camera-legs"]["ok"]
    assert abs(r["arrive-on-word"]["evidence"]["lands_s"] - 5.6) <= CG.ARRIVE_TOL_S
    moves = [g for g in tl["segments"] if g["kind"] == "move"]
    assert len(moves) == 1 and moves[0]["v0"] == 0.0 and moves[0]["v1"] == 0.0    # eased from rest to rest
    assert tl["segments"][-1]["kind"] == "hold"                        # and rests on it after the word


def test_a_late_landing_is_flagged_by_arrive_on_word():
    ws = words([("the", 4.8), ("plane", 5.6)])
    p = plan(measured=PLANE, ws=ws)
    late = dict(p, stops=[dict(st) for st in p["stops"]])
    late["stops"][-1]["t"] = 7.5                                        # lands two seconds after the word
    r = rules(late, tl_of(late))
    assert not r["arrive-on-word"]["ok"] and r["arrive-on-word"]["severity"] == "warn"


def test_a_word_at_the_cut_holds_on_its_subject():
    p = plan(measured=PLANE, ws=words([("plane", 0.3)]))
    assert p["shot"] == "HOLD" and p["target"]["kind"] == "object" and p["stops"][0]["z"] > 1.0


def test_a_move_without_a_motive_fails_camera_motive():
    p = plan(measured=PLANE, ws=words([("plane", 5.6)]))
    bad = dict(p, motives=[], motive=None)
    assert not rules(bad, tl_of(bad))["camera-motive"]["ok"]
    worse = dict(p, motives=["WANDER"])
    assert not rules(worse, tl_of(worse))["camera-motive"]["ok"]


def test_text_named_is_an_insert():
    m = {"faces": [], "objects": [], "text": [{"x": 0.10, "y": 0.70, "w": 0.30, "h": 0.05, "score": 0.9}],
         "saliency": {"x": 0, "y": 0, "w": 1, "h": 1, "concentration": 0.0}}
    p = plan(measured=m, ws=words([("the", 4.0), ("headline", 5.0), ("read", 5.6)]))
    assert p["motives"] == ["ARRIVE"] and p["target"]["kind"] == "text" and p["size"] == "INSERT"


# --------------------------------------------------------------------------
# R-C9 and the writer's override
# --------------------------------------------------------------------------

TWO = {"faces": [{"x": 0.10, "y": 0.30, "w": 0.08, "h": 0.12, "score": 0.9},
                 {"x": 0.80, "y": 0.30, "w": 0.08, "h": 0.12, "score": 0.9}], "text": [], "objects": [],
       "saliency": {"x": 0, "y": 0, "w": 1, "h": 1, "concentration": 0.0}}
TWO_ITEM = {"people": [{"name": "left man", "x": 0.10, "y": 0.30, "w": 0.08, "h": 0.12},
                       {"name": "right man", "x": 0.80, "y": 0.30, "w": 0.08, "h": 0.12}],
            "caption": "Mineta and Cheney in the bunker", "caption_names": ["Mineta", "Cheney"]}


def test_two_faces_and_an_unbound_name_ask_the_writer_and_hold_wide():
    p = plan(TWO_ITEM, TWO, words([("Mineta", 3.0), ("listened", 3.5)]))
    assert p["ask_writer"] and p["shot"] == "HOLD" and p["stops"][0]["z"] == 1.0
    assert not rules(p, tl_of(p))["cine-ask-writer"]["ok"]


def test_subject_at_with_a_region_is_the_writers_override():
    p = plan(TWO_ITEM, TWO, words([("Mineta", 4.5), ("listened", 5.0)]),
             shot={"subject_at": {"at": "Mineta", "region": "right man"}})
    assert not p["ask_writer"] and p["motives"] == ["ARRIVE"] and p["target"]["name"] == "right man"
    assert p["cue"]["by"] == "subject_at"
    assert rules(p, tl_of(p))["cine-ask-writer"]["ok"]


def test_one_located_person_named_by_the_caption_is_arrived_on():
    m = {"faces": [{"x": 0.45, "y": 0.2, "w": 0.1, "h": 0.15, "score": 0.9}], "text": [], "objects": [],
         "saliency": {"x": 0, "y": 0, "w": 1, "h": 1, "concentration": 0.0}}
    item = {"people": [{"name": "Powell", "x": 0.45, "y": 0.2, "w": 0.1, "h": 0.15}], "caption_names": ["Powell"]}
    p = plan(item, m, words([("Then", 4.0), ("Powell", 5.0), ("spoke", 5.5)]))
    assert p["motives"] == ["ARRIVE"] and p["target"]["kind"] in T.PERSON_KINDS
    assert max(st["z"] for st in p["stops"]) <= 1.3 + 1e-9                   # the face cap holds


def test_the_schema_takes_subject_at_region():
    bad, unknown = T.shot_schema({"subject_at": {"at": "Mineta", "region": "right man"}})
    assert not bad and not unknown
    bad, _ = T.shot_schema({"subject_at": {"at": "Mineta", "region": 3}})
    assert bad


# --------------------------------------------------------------------------
# R-C2, R-C3: no double-back; two engine legs at most
# --------------------------------------------------------------------------


def _path(*pts, dur=12.0):
    stops = [{"t": t, "x": x, "y": y, "z": z, "rest": True} for t, x, y, z in pts]
    return T.build(stops, dur, (4000, 1080), ASPECT, 3.0)


def test_a_pan_that_comes_back_is_a_double_back():
    tl = _path((0, 0.2, 0.5, 1.0), (4, 0.8, 0.5, 1.0), (8, 0.3, 0.5, 1.0))
    r = {g["rule"]: g for g in CG.grammar_lints(tl, None, authored=True)}
    assert not r["camera-double-back"]["ok"] and r["camera-double-back"]["severity"] == "block"
    assert r["camera-double-back"]["evidence"]["double_backs"][0]["turn_deg"] > 120


def test_a_pan_that_turns_a_corner_is_not_a_double_back():
    tl = T.build([{"t": 0, "x": 0.3, "y": 0.2, "z": 1.5, "rest": True}, {"t": 4, "x": 0.7, "y": 0.2, "z": 1.5,
                                                                          "rest": True},
                  {"t": 8, "x": 0.7, "y": 0.8, "z": 1.5, "rest": True}], 12.0, (2000, 2000), ASPECT, 3.0)
    assert {g["rule"]: g for g in CG.grammar_lints(tl, None, authored=True)}["camera-double-back"]["ok"]


def test_three_engine_legs_fail_and_an_authored_path_may_take_them():
    tl = _path((0, 0.1, 0.5, 1.0), (3, 0.4, 0.5, 1.0), (6, 0.6, 0.5, 1.4), (9, 0.9, 0.5, 1.4))
    eng = {g["rule"]: g for g in CG.grammar_lints(tl, None, authored=False)}
    assert not eng["camera-legs"]["ok"] and eng["camera-legs"]["evidence"]["legs"] == 3
    auth = {g["rule"]: g for g in CG.grammar_lints(tl, None, authored=True)}
    assert "camera-legs" not in auth


def test_the_planner_never_follows_back_the_way_it_came():
    m = {"faces": [], "text": [], "saliency": {"x": 0, "y": 0, "w": 1, "h": 1, "concentration": 0.0},
         "objects": [{"label": "airplane", "score": 0.9, "x": 0.85, "y": 0.4, "w": 0.1, "h": 0.1},
                     {"label": "boat", "score": 0.9, "x": 0.05, "y": 0.4, "w": 0.1, "h": 0.1}]}
    p = plan(measured=m, ws=words([("plane", 3.0), ("then", 6.0), ("boat", 11.0)]), size=(4000, 1080), dur=14.0)
    tl = T.build(p["stops"], 14.0, (4000, 1080), ASPECT, 3.0)
    assert "FOLLOW" not in p["motives"]
    assert not CG.double_backs(tl)


def test_a_second_region_further_on_is_followed():
    m = {"faces": [], "text": [], "saliency": {"x": 0, "y": 0, "w": 1, "h": 1, "concentration": 0.0},
         "objects": [{"label": "airplane", "score": 0.9, "x": 0.40, "y": 0.4, "w": 0.06, "h": 0.1},
                     {"label": "boat", "score": 0.9, "x": 0.85, "y": 0.4, "w": 0.06, "h": 0.1}]}
    p = plan(measured=m, ws=words([("plane", 4.0), ("then", 6.0), ("boat", 15.0)]), size=(4000, 1080), dur=18.0)
    assert p["motives"] == ["ARRIVE", "FOLLOW"] and p["legs"] == 2
    tl = T.build(p["stops"], 18.0, (4000, 1080), ASPECT, 3.0)
    r = rules(p, tl)
    assert r["camera-legs"]["ok"] and r["camera-double-back"]["ok"] and r["camera-motive"]["ok"]


def test_everyone_is_seen_a_tall_crowd_is_revealed_in_one_sweep():
    item = {"people": [{"name": "top", "x": 0.4, "y": 0.02, "w": 0.2, "h": 0.08},
                       {"name": "bottom", "x": 0.4, "y": 0.90, "w": 0.2, "h": 0.08}]}
    p = plan(item, {"faces": [], "text": [], "saliency": {"x": 0, "y": 0, "w": 1, "h": 1, "concentration": 0}},
             size=(1000, 2000), dur=9.0)
    assert p["motives"] == ["REVEAL"]
    tl = tl_of(p, size=(1000, 2000), dur=9.0)
    assert T.people_check(T.windows_of(tl), T.people_of(dict(item, id="X")), (1000, 2000))["ok"]
    assert not CG.double_backs(tl)


def test_leave_pulls_back_off_the_subject_at_a_chapters_end():
    ws = words([("the", 1.5), ("plane", 3.0)])
    p = plan(measured=PLANE, ws=ws, dur=12.0, last=True)
    assert p["motives"] == ["ARRIVE", "LEAVE"]
    tl = tl_of(p, dur=12.0)
    assert not CG.double_backs(tl) and tl["stops"][-1]["z"] < tl["stops"][-2]["z"]


# --------------------------------------------------------------------------
# R-C6, R-C10: sizes and the film's mix (guidance)
# --------------------------------------------------------------------------


def test_sizes_by_depth():
    assert CG.size_of(1.0, None) == "WIDE" and CG.size_of(1.5, None) == "MEDIUM"
    assert CG.size_of(2.2, None) == "CLOSE" and CG.size_of(2.2, "text") == "INSERT"


def test_camera_mix_guides_both_ways():
    calm = [{"shot": "HOLD", "legs": 0}] * 3 + [{"shot": "MOVE", "legs": 1, "motive": "REVEAL", "flat_pan": True}]
    assert not CG.camera_mix(calm)["ok"]                                # 25% flat pans, over 20%
    good = [{"shot": "HOLD", "legs": 0}] * 9 + [{"shot": "MOVE", "legs": 1, "motive": "REVEAL", "flat_pan": True}]
    assert CG.camera_mix(good)["ok"]


# --------------------------------------------------------------------------
# R-C8: FILL is not a screenplay word
# --------------------------------------------------------------------------


def test_fill_is_found_and_migrated_away_on_stills_only():
    play = {"parts": [{"shots": [{"id": "A", "kind": "archive_still", "preset": "FILL"},
                                 {"id": "B", "kind": "archive_still", "preset": "HOLD"},
                                 {"id": "C", "kind": "archive_video", "preset": "FILL"}]}]}
    assert CG.fill_shots(play) == ["A"]
    new, done = CG.migrate(play)
    assert done == ["A"] and CG.fill_shots(new) == [] and "preset" not in new["parts"][0]["shots"][0]
    assert new["parts"][0]["shots"][2]["preset"] == "FILL"            # a clip's A34 fill is not a camera move
    assert play["parts"][0]["shots"][0]["preset"] == "FILL"           # the input is never changed


def _copy(film, tmp_path, name):
    dest = tmp_path / name
    shutil.copytree(film, dest)
    return dest


def _plan(film, **kw):
    from studio.engine.journal import Journal
    from studio.engine.render import build_plan, frame_size
    W, H = frame_size(360)
    return build_plan(film, W=W, H=H, burn_subtitles=False, journal=Journal(film="a59"), voice_lints="off",
                      write_overlays=False, **kw)


def test_a_screenplay_that_says_fill_on_a_still_is_refused(film, tmp_path):
    from studio.engine.render import Refused
    f = _copy(film, tmp_path, "fill")
    play = json.loads((f / "screenplay.json").read_text(encoding="utf-8"))
    shot = next(s for p in play["parts"] for s in p["shots"] if s["kind"] == "archive_still")
    shot["preset"] = "FILL"
    (f / "screenplay.json").write_text(json.dumps(play), encoding="utf-8")
    with pytest.raises(Refused, match="screenplay-fill"):
        _plan(f, draft=True)


# --------------------------------------------------------------------------
# R-C7: no unmeasured still in a release render
# --------------------------------------------------------------------------


def test_the_fixture_stills_are_measured_and_the_plan_passes(film):
    rep = RG.check(film)
    assert rep["stills"] >= 1 and rep["unmeasured"] == []
    sidecar = RG.sidecar_path(film / "stills-ledger.json")
    e = next(iter(json.loads(sidecar.read_text(encoding="utf-8"))["entries"].values()))
    prov = e["provenance"]                                              # provenance recorded per still
    assert prov["face"]["sha256"] == RG.manifest()["opencv"]["face"]["sha256"] and prov["opencv"] == "5.0.0"
    assert len(e["sha256"]) == 64 and e["file"]


def test_an_unmeasured_still_fails_a_release_and_warns_a_draft(film, tmp_path):
    from studio.engine.render import Refused
    f = _copy(film, tmp_path, "unmeasured")
    RG.sidecar_path(f / "stills-ledger.json").unlink()
    with pytest.raises(Refused, match="still-measured"):
        _plan(f)
    _plan(f, draft=True)                                                # a draft keeps it as a warning


def test_a_redrawn_still_is_unmeasured_until_measured_again(film, tmp_path):
    from PIL import Image
    f = _copy(film, tmp_path, "redrawn")
    p = f / "stills" / "FX-STILL-A.png"
    Image.new("RGB", (1500, 1050), (90, 80, 70)).save(p)
    assert "FX-STILL-A" in RG.check(f)["unmeasured"]
    RG.run(f, write=True, objects=False)
    assert RG.check(f)["unmeasured"] == []


# --------------------------------------------------------------------------
# The regions module: pure parts, the drive guard, and the pinned stack itself
# --------------------------------------------------------------------------


def test_the_cache_is_never_written_on_the_failing_drive(tmp_path):
    with pytest.raises(RG.MissingModel, match="never_on"):
        RG.refuse_drive(Path("D:/document-media/x.regions.json"))
    RG.refuse_drive(tmp_path / "ok.regions.json")                     # C: (or the runner's disk) is fine
    assert "D:" in RG.never_on() and not RG.manifest()["model_dir"].upper().startswith("D:")


def test_text_boxes_from_a_probability_map():
    prob = np.zeros((64, 128), dtype=np.float32)
    prob[10:18, 20:90] = 0.95                                            # a line of text
    prob[40:42, 5:8] = 0.99                                              # a speck, too small
    prob[50:58, 100:120] = 0.35                                          # weak: under the box threshold
    boxes = RG.text_boxes(prob)
    assert len(boxes) == 1 and boxes[0]["x"] < 20 / 128 and boxes[0]["x"] + boxes[0]["w"] > 90 / 128


def test_faces_from_yunet_rows_are_fractions_sorted_and_clamped():
    rows = np.array([[10, 20, 30, 40, 15, 30, 30, 30, 20, 40, 15, 50, 30, 50, 0.7],
                     [-5, 0, 20, 20, 1, 5, 10, 5, 5, 10, 2, 15, 8, 15, 0.9]], dtype=np.float32)
    f = RG.faces_from_yunet(rows, 100, 100)
    assert [x["score"] for x in f] == [0.9, 0.7] and f[0]["x"] == 0.0 and f[1]["w"] == 0.3


def test_the_required_key_names_every_pinned_model():
    k = RG.required_key()
    man = RG.manifest()
    assert man["opencv"]["face"]["sha256"][:12] in k and man["opencv"]["text"]["sha256"][:12] in k
    assert k.startswith(f"rg{RG.REGIONS_VERSION}:cv{man['opencv']['version']}")


def _stack():
    return RG.Detectors(objects=False)        # CI installs the pinned wheel and fetches the pinned models (gate.yml)


def test_the_pinned_stack_measures_a_tiny_still_the_same_twice():
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (240, 160), (200, 190, 170))
    d = ImageDraw.Draw(img)
    d.text((20, 60), "EXTRA EDITION", fill=(10, 10, 10))
    d.ellipse([150, 30, 210, 110], fill=(120, 90, 70))
    a, b = _stack().measure(img), _stack().measure(img)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    assert set(a) >= {"faces", "text", "saliency", "size"} and a["size"] == [240, 160]


# --------------------------------------------------------------------------
# A54(c) repealed in the engine: rest paths
# --------------------------------------------------------------------------


def test_a_rest_path_holds_still_and_every_move_is_eased_both_ends():
    tl = T.build([{"t": 0, "x": 0.3, "y": 0.5, "z": 1.0, "rest": True},
                  {"t": 2, "x": 0.3, "y": 0.5, "z": 1.0, "rest": True},
                  {"t": 5, "x": 0.6, "y": 0.5, "z": 1.4, "rest": True}], 8.0, (1920, 1080), ASPECT, 3.0)
    kinds = [g["kind"] for g in tl["segments"]]
    assert kinds[0] == "hold" and kinds[-1] == "hold" and "creep" not in kinds and tl["rest"]
    assert all(g["v0"] == 0.0 and g["v1"] == 0.0 for g in tl["segments"])


# --------------------------------------------------------------------------
# A59 follow-up (CoS 2026-12-07): truth before the shot; the detector locates the unlocated
# --------------------------------------------------------------------------

TALL = {"people": [{"name": "person-1", "cue": "Attorney", "x": 0.3322, "y": 0.1321, "w": 0.3739, "h": 0.8613,
                    "source": "auto", "confidence": 0.64}]}   # Real World 6.6a: taller than the fill window shows
TALL_FACE = {"faces": [{"x": 0.4788, "y": 0.155, "w": 0.0806, "h": 0.1631, "score": 0.94}], "text": [],
             "objects": [], "saliency": {"x": 0, "y": 0, "w": 1, "h": 1, "concentration": 0.0}}


def _people_ok(p, item, size, dur):
    tl = T.build(p["stops"], dur, size, ASPECT, 3.0)
    return T.people_check(T.windows_of(tl), T.people_of(dict(item, id="X")), size)


def test_a_hold_whose_frame_holds_everyone_stays_a_hold():
    item = {"people": [{"name": "a", "x": 0.4, "y": 0.4, "w": 0.1, "h": 0.2}]}
    p = plan(item, TALL_FACE, words([("Attorney", 5.0)]), size=(1824, 1226), dur=12.0)
    assert p["truth"] is None and _people_ok(p, item, (1824, 1226), 12.0)["ok"]


def test_a_person_taller_than_the_fill_is_tilted_over_never_held_and_never_refused():
    ws = words([("The", 4.0), ("Attorney", 5.5), ("General", 6.0)])
    p = plan(TALL, TALL_FACE, ws, size=(1824, 1226), dur=48.08, shot={"preset": "HOLD"})
    # across the figure (the whole of him is seen), then the camera comes to rest on his face on the word
    assert p["motives"] == ["REVEAL", "ARRIVE"] and p["target"]["name"] == "person-1"
    assert _people_ok(p, TALL, (1824, 1226), 48.08)["ok"]
    tl = T.build(p["stops"], 48.08, (1824, 1226), ASPECT, 3.0)
    assert not CG.double_backs(tl) and tl["stops"][-1]["y"] < 0.5          # it ends at the face's end (the top)
    # the name comes before a sweep could finish: the push lands as soon after it as the legs allow, not at the cut
    assert p["stops"][-1]["t"] < 12.0


def test_a_named_face_after_the_sweep_is_arrived_on_at_its_word():
    p = plan(TALL, TALL_FACE, words([("Then", 18.0), ("Attorney", 20.0)]), size=(1824, 1226), dur=30.0)
    assert p["motives"] == ["REVEAL", "ARRIVE"] and p["on_word"] is True
    tl = T.build(p["stops"], 30.0, (1824, 1226), ASPECT, 3.0)
    assert {g["rule"]: g for g in CG.grammar_lints(tl, p, authored=False)}["arrive-on-word"]["ok"]


def test_the_guard_re_plans_a_plan_that_would_hide_someone():
    bad = {"shot": "HOLD", "motives": [], "motive": None, "legs": 0, "why": "x", "target": None,
           "stops": [{"t": 0.0, "z": 1.0, "x": 0.5, "y": 0.5, "rest": True}]}
    p = CG._guard(dict(bad), {"kind": "archive_still"}, TALL, TALL_FACE, size=(1824, 1226), dur=48.08, zmax=3.0,
                  aspect=ASPECT)
    assert p["truth"] and p["truth"]["now"] == "REVEAL" and "misses person-1" in p["why"]
    assert _people_ok(p, TALL, (1824, 1226), 48.08)["ok"]


def test_the_guard_never_changes_a_truthful_plan():
    p = plan(measured=PLANE, ws=words([("plane", 5.6)]))
    assert p["truth"] is None and p["motives"] == ["ARRIVE"]


def test_an_unlocated_person_is_located_from_a_free_measured_face():
    item = {"people": [{"name": "person-1", "x": 0.2, "y": 0.5, "w": 0.1, "h": 0.3}, {"name": "unlocated-1"}]}
    m = {"faces": [{"x": 0.22, "y": 0.52, "w": 0.03, "h": 0.05, "score": 0.95},     # inside person-1: taken
                   {"x": 0.70, "y": 0.30, "w": 0.04, "h": 0.06, "score": 0.65},     # under the floor
                   {"x": 0.12, "y": 0.53, "w": 0.03, "h": 0.06, "score": 0.77}]}    # free: binds
    new, located, left = CG.locate_people(item, m)
    assert left == 0 and len(located) == 1 and located[0]["x"] == 0.12 and located[0]["name"] == "unlocated-1"
    assert new[1]["source"] == "auto" and T.people_of({"people": new})["unlocated"] == 0
    assert item["people"][1] == {"name": "unlocated-1"}                     # the ledger itself is never rewritten


def test_no_free_face_leaves_the_person_unlocated_and_the_whole_picture_is_shown():
    item = {"people": [{"name": "person-1", "x": 0.0, "y": 0.0, "w": 0.675, "h": 0.985}, {"name": "unlocated-1"}]}
    m = {"faces": [{"x": 0.25, "y": 0.08, "w": 0.16, "h": 0.35, "score": 0.91}], "text": [], "objects": [],
         "saliency": {"x": 0, "y": 0, "w": 1, "h": 1, "concentration": 0.0}}
    assert CG.locate_people(item, m) == (None, [], 1)                        # the face is person-1's own
    p = plan(item, m, words([("June", 3.0)]), size=(800, 480), dur=17.6, shot={"focus": [0.4, 0.4]})
    r = _people_ok(p, item, (800, 480), 17.6)
    assert r["ok"] and r["whole_shown"] and p["motives"][0] == "REVEAL"


def test_a_ledger_that_gives_no_count_is_never_guessed_at():
    assert CG.locate_people({"people": "a crowd"}, TALL_FACE) == (None, [], 0)
    assert CG.locate_people({}, TALL_FACE) == (None, [], 0)


def _tall_on_s3(f, **shot):
    item_path = f / "stills-ledger.json"
    led = json.loads(item_path.read_text(encoding="utf-8"))
    it = next(i for i in led["items"] if i["id"] == "FX-STILL-A")
    # past the 0.8 of the height the fill shows; named by the narration over S3 ("tone"), so the shot rests on him
    it["people"] = [{"name": "the tall man", "cue": "tone", "x": 0.30, "y": 0.04, "w": 0.30, "h": 0.92}]
    item_path.write_text(json.dumps(led), encoding="utf-8")
    play = json.loads((f / "screenplay.json").read_text(encoding="utf-8"))
    s3 = next(s for p in play["parts"] for s in p["shots"] if s["id"] == "S3")
    s3.pop("preset", None)
    s3.update(shot)
    (f / "screenplay.json").write_text(json.dumps(play), encoding="utf-8")


def test_an_authored_hold_and_focus_that_would_hide_someone_are_re_planned_and_journaled(film, tmp_path):
    from studio.engine import journal as J
    from studio.engine.render import build_plan, frame_size
    f = _copy(film, tmp_path, "tall-hold")
    _tall_on_s3(f, preset="HOLD", focus=[0.5, 0.5])
    W, H = frame_size(360)
    j = J.Journal(film="a59-tall")
    plan_ = build_plan(f, W=W, H=H, burn_subtitles=False, journal=j, voice_lints="off", write_overlays=False)
    s3 = next(s for s in plan_["shots"] if s["id"] == "S3")
    sp = s3["_cam"]["shot_plan"]
    assert sp["motives"][:1] == ["REVEAL"] or (sp["truth"] or {}).get("now") in ("HOLD", "REVEAL")
    evs = J.read(j.path)
    assert [e["status"] for e in evs if e.get("rule") == "tour-people" and e.get("unit") == "S3"] == ["pass"]
    assert any(e["kind"] == "decision" and e.get("unit") == "S3" and "REVEAL" in e.get("what", "") for e in evs)


def test_an_authored_camera_path_that_hides_someone_is_refused_with_its_fix(film, tmp_path):
    from studio.engine.render import Refused
    f = _copy(film, tmp_path, "tall-path")
    _tall_on_s3(f, camera=[{"t": 0, "x": 0.5, "y": 0.5, "z": 1.2}])
    with pytest.raises(Refused, match=r"tour-people \(S3\).*never re-planned"):
        _plan(f)


# --------------------------------------------------------------------------
# A59 camera mix (CoS 2026-12-07): the three films' real planner inputs as a regression fixture
# --------------------------------------------------------------------------

MIX_FIXTURE = Path(__file__).resolve().parent / "fixture" / "a59-camera-mix.json"


def _replay(film_key):
    doc = json.loads(MIX_FIXTURE.read_text(encoding="utf-8"))
    out = []
    for row in doc["films"][film_key]["stills"]:
        ws, seen = [], {}
        for w, t, e, line, m in row["words"]:
            i = seen.get(line, 0)
            seen[line] = i + 1
            ws.append({"w": w, "n": T.norm_word(w), "i": i, "t": t, "e": e, "line": line, "m": bool(m),
                       "kind": "narration"})
        item = dict(row["item"])
        new, _, _ = CG.locate_people(item, row["measured"])
        if new is not None:
            item["people"] = new
        kw = dict(row["kw"], size=tuple(row["kw"]["size"]))
        p = CG.plan_shot(dict(row["shot"]), item, row["measured"], ws, **kw)
        tl = T.build(p["stops"], kw["dur"], kw["size"], ASPECT, kw["zmax"])
        p.update(CG.mix_flags(tl, p))
        out.append((row, item, p, tl))
    return out


@pytest.mark.parametrize("film_key", ["nv", "rw", "nfa"])
def test_the_three_films_land_inside_the_camera_mix_guide(film_key):
    """Before: flat pans 0.26 to 0.60 and whole-to-whole 0.43 to 0.67 (a flat sweep wherever an unlocated person
    needed the whole picture). Now: across, then a rest on the face, text or detail."""
    plans = _replay(film_key)
    mix = CG.camera_mix([p for _, _, p, _ in plans])
    assert mix["ok"], mix
    assert mix["flat_pans"] <= 0.2 and mix["whole_whole"] <= 0.1 and mix["hold_or_push"] >= 0.25
    assert mix["exempt"] <= 0.15 * (mix["stills"] + mix["exempt"])      # the law's flat pans stay few


@pytest.mark.parametrize("film_key", ["nv", "rw", "nfa"])
def test_every_replanned_still_stays_truthful_and_lawful(film_key):
    for row, item, p, tl in _replay(film_key):
        folk = T.people_of(item, kind=row["shot"].get("kind", "archive_still"))
        assert T.people_check(T.windows_of(tl), folk, tuple(row["kw"]["size"]))["ok"], row["shot"]["id"]
        lints = {g["rule"]: g for g in CG.grammar_lints(tl, p, authored=False)}
        for rule in ("camera-double-back", "camera-legs", "camera-motive"):
            assert lints[rule]["ok"], (row["shot"]["id"], rule, lints[rule]["evidence"])
        if p.get("exempt"):
            assert p["motives"] == ["REVEAL"]


def test_a_hold_is_a_rest_and_never_whole_to_whole():
    p = plan(measured=PLANE, ws=words([("morning", 1.0)]))
    f = CG.mix_flags(tl_of(p), p)
    assert p["shot"] == "HOLD" and not f["whole_whole"] and not f["flat_pan"]


def test_a_sweep_the_whole_picture_needs_comes_to_rest_on_the_face():
    item = {"people": [{"name": "a", "x": 0.4, "y": 0.1, "w": 0.2, "h": 0.25}, {"name": "unlocated-1"}]}
    m = {"faces": [{"x": 0.45, "y": 0.12, "w": 0.06, "h": 0.08, "score": 0.9}], "text": [], "objects": [],
         "saliency": {"x": 0, "y": 0, "w": 1, "h": 1, "concentration": 0.0, "peaks": []}}
    p = plan(item, m, size=(1600, 1200), dur=12.0)
    assert p["motives"] == ["REVEAL", "ARRIVE"] and p["stops"][-1]["z"] >= CG.PUSH_MIN_Z
    tl = tl_of(p, size=(1600, 1200), dur=12.0)
    r = T.people_check(T.windows_of(tl), T.people_of(dict(item, id="X")), (1600, 1200))
    assert r["ok"] and r["whole_shown"]                               # the whole picture is still seen (A7)
    assert not CG.double_backs(tl) and not CG.mix_flags(tl, p)["whole_whole"]


def test_a_no_zoom_still_keeps_its_flat_pan_and_is_exempt():
    item = {"people": [{"name": "unlocated-1"}], "no_zoom": True}
    m = {"faces": [{"x": 0.45, "y": 0.12, "w": 0.06, "h": 0.08, "score": 0.9}], "text": [], "objects": [],
         "saliency": {"x": 0, "y": 0, "w": 1, "h": 1, "concentration": 0.0, "peaks": []}}
    p = plan(item, m, size=(1600, 1200), dur=12.0)
    assert p["motives"] == ["REVEAL"] and all(abs(st["z"] - 1.0) < 1e-9 for st in p["stops"])
    assert p["exempt"] and "no_zoom" in p["exempt"]
    assert CG.camera_mix([p])["exempt"] == 1


def test_a_short_shot_pushes_less_deep_rather_than_not_at_all():
    st, how = CG.reveal_arrive_stops((1444, 1487), ASPECT, 8.0, (0.39, 0.09, 0.63, 0.33), 2.26, record=False,
                                     kind="object")
    assert st is not None and CG.PUSH_MIN_Z <= st[-1]["z"] < 2.26 and st[-1]["t"] <= 8.0


# --------------------------------------------------------------------------
# Text-smart camera (founder 2026-12-11: "sitalas picture with caption only focuses on caption?")
# --------------------------------------------------------------------------

CAPTIONED = {"faces": [], "objects": [],
             "text": [{"x": 0.05, "y": 0.70 + 0.04 * k, "w": 0.9, "h": 0.025, "score": 0.98} for k in range(6)],
             "saliency": {"x": 0.1, "y": 0.1, "w": 0.8, "h": 0.8, "concentration": 0.3,
                          "peaks": [{"x": 0.5, "y": 0.85, "v": 1.0}, {"x": 0.4, "y": 0.3, "v": 0.8}]}}


def _rows(film_key, ids):
    return {row["shot"]["id"]: (row, item, p, tl) for row, item, p, tl in _replay(film_key) if row["shot"]["id"] in ids}


def test_nv_sitala_plate_reads_the_drawing_and_never_rests_on_its_caption():
    """NV 1.1 (S-SHI-1913-SITALA, the 1913 plate with its printed caption): it held at the fill with a quarter of
    the frame on the caption. Now it reads across the drawing left to right, the caption out of frame throughout;
    O1 (the Kalighat painting, no caption band) is unchanged; 6.12b's whole-plate sweep ends off its caption."""
    rows = _rows("nv", {"1.1", "O1", "6.12b"})
    row, item, p, tl = rows["1.1"]
    size = tuple(row["kw"]["size"])
    bands = CG.caption_bands(item, row["measured"])
    assert len(bands) == 1 and bands[0][1] > 0.6
    assert p["shot"] == "MOVE" and p["motives"] == ["REVEAL"]
    assert p["stops"][-1]["x"] > p["stops"][0]["x"]                                  # reading direction
    for f in (0.0, 0.25, 0.5, 0.75, 1.0):
        st = CG.interp(p["stops"][0], p["stops"][-1], f)
        assert CG.caption_share(st, bands, size, ASPECT) <= 0.01
    lints = {g["rule"]: g for g in CG.grammar_lints(tl, p, authored=False)}
    assert lints["camera-caption"]["ok"]
    assert rows["O1"][2]["shot"] == "HOLD" and rows["O1"][2]["stops"][0]["y"] == pytest.approx(0.33)
    r6, i6, p6, _ = rows["6.12b"]
    assert CG.caption_share(p6["stops"][-1], CG.caption_bands(i6, r6["measured"]), tuple(r6["kw"]["size"]),
                            ASPECT) <= CG.CAPTION_IN_REST


def test_a_captioned_picture_rests_and_pushes_off_its_caption():
    p = plan({"class": "painting"}, CAPTIONED, size=(3000, 2400),
             ws=words([("The", 1.0), ("morning", 1.3), ("was", 1.8), ("clear", 2.0)]))
    bands = p["text_smart"]["caption_bands"]
    assert bands and p["text_smart"]["caption_share_end"] <= CG.CAPTION_IN_REST
    assert all(t["region"] != "text-1" for t in p["named"])


def test_a_caption_the_words_name_is_still_a_target():
    p = plan({"class": "painting"}, CAPTIONED, size=(3000, 2400),
             ws=words([("The", 1.0), ("caption", 2.0), ("reads", 2.4), ("plainly", 2.8)]))
    assert p["text_smart"]["named_text"] and p["target"]["kind"] == "text"


@pytest.mark.parametrize("cls", ["document", "map"])
def test_a_documents_or_a_maps_text_is_its_picture_not_a_caption(cls):
    assert CG.caption_bands({"class": cls}, CAPTIONED) == []


def test_a_place_has_a_caption_only_as_a_thin_band_at_its_edge():
    tall = {"text": [{"x": 0.05, "y": 0.05 + 0.03 * k, "w": 0.9, "h": 0.025} for k in range(12)]}
    thin = {"text": [{"x": 0.1, "y": 0.90, "w": 0.8, "h": 0.03}, {"x": 0.1, "y": 0.94, "w": 0.8, "h": 0.03}]}
    assert CG.caption_bands({"class": "place"}, tall) == []                  # a page ledgered as a place
    assert len(CG.caption_bands({"class": "place"}, thin)) == 1


def test_named_text_is_framed_legible_and_read_left_to_right_across_the_films():
    for fk in ("nv", "rw", "nfa"):
        for row, item, p, tl in _replay(fk):
            lints = {g["rule"]: g for g in CG.grammar_lints(tl, p, authored=False)}
            for rule in ("camera-text-legible", "camera-text-reading"):
                if rule in lints:
                    assert lints[rule]["ok"], (fk, row["shot"]["id"], lints[rule]["evidence"])
