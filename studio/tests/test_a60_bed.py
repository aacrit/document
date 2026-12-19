"""GRAMMAR A60, the bed contract (founder rulings 2026-12-07): floors beside A29's ceilings, measured on the music as
the mix plays it, and the level automation that meets them. Small synthetic signals only, no film render. Every lint
is pinned both ways: a score that meets the contract passes, and one that breaks each rule fails it."""

from __future__ import annotations

import numpy as np
import pytest

from studio.engine import bed as BD
from studio.engine import journal as J
from studio.engine import render as R
from studio.engine import score as SC

RATE = 48000


def _noise(seconds, seed=3):
    """A steady score stand-in: noise band-passed 200 Hz to 3 kHz (no breath, no notes; the level is what is judged)."""
    x = np.random.default_rng(seed).standard_normal(int(seconds * RATE))
    x = SC._filtered(x, lambda f: SC.butter_mag(f, 200.0, 4, "high") * SC.butter_mag(f, 3000.0, 4, "low"))
    return x.astype(np.float32)


def _at(x, lufs_target):
    """``x`` scaled so its loudness (bed.level over the whole of it) is ``lufs_target``."""
    lv = BD.level(BD.grids(x)["kp"], 0.0, len(x) / RATE)
    return (x * np.float32(10 ** ((lufs_target - lv) / 20))).astype(np.float32)


def _get(checks, rule, unit=None):
    hits = [c for c in checks if c["rule"] == rule and (unit is None or c["unit"] == unit)]
    assert hits, f"no {rule} {unit}"
    return hits[0]


def _all(checks, rule):
    return [c for c in checks if c["rule"] == rule]


SPEECH = [(5.0, 15.0), (25.0, 35.0)]          # two 10 s speaking spans in a 40 s film
CH = [{"id": "ch-1", "start_s": 0.0, "end_s": 40.0}]


def _run(music, gmap, **kw):
    g = BD.grids(music)
    auto = BD.automate(g["kp"], gmap, rms_raw=g["rms_db"])
    played = music * BD.gain_at_rate(auto, len(music))
    return BD.checks(BD.grids(played), gmap, auto=auto, chapters=kw.pop("chapters", CH), **kw), auto, played


# --------------------------------------------------------------------------
# The gap map and the cue sheet
# --------------------------------------------------------------------------

def test_the_gap_map_holds_short_gaps_and_lets_a_declared_silence_win():
    gm = BD.gap_map(40.0, [(5.0, 8.0), (8.8, 15.0), (25.0, 35.0)], silences=[{"start_s": 30.0, "end_s": 32.0,
                                                                                "why": "rule 8.2"}],
                    transitions=[(18.0, 22.0)], chapters=CH)
    kinds = [(s["cls"], s["start_s"], s["end_s"]) for s in gm]
    assert ("speech", 5.0, 15.0) in kinds                      # 0.8 s between two lines: one span, the bed holds
    assert ("transition", 18.0, 22.0) in kinds
    assert ("silence", 30.0, 32.0) in kinds                    # 8.2: no music under it, even under the voice
    assert next(s for s in gm if s["cls"] == "silence")["why"] == "rule 8.2"
    sheet = BD.cue_sheet(gm)
    assert {r["class"] for r in sheet} == {"bed-gap", "bed-speech", "transition", "silence"}
    assert next(r for r in sheet if r["class"] == "bed-speech")["window_lufs"] == [-41.0, -37.0]   # -39 +-2 (founder 2026-12-08; was -35)
    assert next(r for r in sheet if r["class"] == "transition")["window_lufs"] == [-31.0, -28.0]


# --------------------------------------------------------------------------
# 1 and 2: the bed under speech and in the gaps, the rise and the hold
# --------------------------------------------------------------------------

def test_a_steady_score_is_automated_into_both_windows_and_passes():
    music = _at(_noise(40.0), -32.0)
    gm = BD.gap_map(40.0, SPEECH, chapters=CH)
    checks, auto, played = _run(music, gm, voice100=None)
    fails = [(c["rule"], c["unit"], c["evidence"].get("fix")) for c in checks if not c["ok"]]
    assert fails == []
    sp = _all(checks, "bed-under-speech")
    assert len(sp) == 2 and all(-41 <= c["evidence"]["level_lufs"] <= -37 for c in sp)
    gp = _all(checks, "gap-lift")
    assert gp and all(-34 <= c["evidence"]["level_lufs"] <= -30 for c in gp)
    assert _get(checks, "gap-rise")["evidence"]["judged"] >= 1 and _get(checks, "bed-hold")["ok"]
    assert auto["reperform"] == []
    # A37 still holds: no fall steeper than 2 dB in 100 ms
    assert SC.duck_slopes(10 ** (auto["gain_db"] / 20))["attack_db_per_100ms"] <= SC.DUCK_ATTACK_MAX_DB + 1e-6


def test_a_bed_too_quiet_to_lift_is_returned_for_re_performance():
    music = _at(_noise(40.0), -50.0)                  # 11 dB under the -39 bed: more than the 6 dB lift
    gm = BD.gap_map(40.0, SPEECH, chapters=CH)
    checks, auto, _ = _run(music, gm)
    sp = _all(checks, "bed-under-speech")
    assert sp and not any(c["ok"] for c in sp)
    assert "re-perform" in sp[0]["evidence"]["fix"] and "never gain" in sp[0]["evidence"]["fix"]
    assert not any(c["ok"] for c in _all(checks, "gap-lift"))
    assert auto["reperform"] and all(r["short_db"] > 0 for r in auto["reperform"])
    assert max(s["gain_db"] for s in auto["segments"]) == BD.LIFT_MAX_DB     # lifted 6 dB and no further


def test_a_bed_too_loud_under_speech_fails_the_window():
    music = _at(_noise(40.0), -32.0)
    gm = BD.gap_map(40.0, SPEECH, chapters=CH)
    auto = BD.automate(BD.grids(music)["kp"], gm)
    loud = music * BD.gain_at_rate(auto, len(music)) * np.float32(10 ** (5 / 20))   # 5 dB over what was automated
    checks = BD.checks(BD.grids(loud), gm, auto=auto, chapters=CH)
    assert not any(c["ok"] for c in _all(checks, "bed-under-speech"))
    assert "over the window" in _all(checks, "bed-under-speech")[0]["evidence"]["fix"]


def test_the_a29_duck_with_its_250_ms_release_fails_gap_rise():
    gm = BD.gap_map(40.0, SPEECH, chapters=CH)
    grid = SC.DUCK_GRID_S
    t = np.arange(int(40.0 / grid) + 1) * grid
    voiced = np.zeros(len(t), bool)
    for a, b in SPEECH:
        voiced |= (t >= a) & (t < b)
    # A29's duck: -9 dB under voice, back up on a 250 ms ramp (the release A60 replaces with a 1.5 s eased rise)
    k = int(round(0.25 / grid))
    env = np.convolve(voiced.astype(float), np.ones(k) / k, mode="same")
    old = {"grid_s": grid, "gain_db": (-9.0 * env).astype(np.float32), "reperform": []}
    music = _at(_noise(40.0), -32.0)
    played = music * BD.gain_at_rate(old, len(music))
    rise = _get(BD.checks(BD.grids(played), gm, auto=old, chapters=CH), "gap-rise")
    assert not rise["ok"] and rise["evidence"]["count"] >= 1


def test_a_pumping_curve_under_speech_fails_bed_hold():
    gm = BD.gap_map(40.0, SPEECH, chapters=CH)
    music = _at(_noise(40.0), -32.0)
    auto = BD.automate(BD.grids(music)["kp"], gm)
    g = np.asarray(auto["gain_db"]).copy()
    i = int(round(10.0 / auto["grid_s"]))
    g[i: i + 50] += 4.0                                   # the bed comes up for half a second mid-sentence
    bad = dict(auto, gain_db=g)
    assert not _get(BD.checks(BD.grids(music * BD.gain_at_rate(bad, len(music))), gm, auto=bad, chapters=CH),
                    "bed-hold")["ok"]


# --------------------------------------------------------------------------
# 3: the doors
# --------------------------------------------------------------------------

def test_transitions_stand_over_the_gap_bed_and_agree_with_each_other():
    music = _at(_noise(60.0), -32.0)
    speech = [(2.0, 12.0), (24.0, 34.0), (46.0, 56.0)]
    doors = [(15.0, 21.0), (37.0, 43.0)]
    chapters = [{"id": "ch-1", "start_s": 0.0, "end_s": 60.0}]
    gm = BD.gap_map(60.0, speech, transitions=doors, chapters=chapters)
    checks, auto, played = _run(music, gm, chapters=chapters)
    td = _all(checks, "transition-door")
    assert len(td) == 2 and all(c["ok"] for c in td), [c["evidence"] for c in td]
    assert all(-31 <= c["evidence"]["peak_lufs"] <= -28 for c in td)
    assert _get(checks, "transition-consistency")["ok"]
    # one door 4 dB louder than the other: out of the band, and the two disagree
    g = np.asarray(auto["gain_db"]).copy()
    a, b = (int(round(x / auto["grid_s"])) for x in doors[1])
    g[a:b] += 4.0
    bad = dict(auto, gain_db=g)
    checks = BD.checks(BD.grids(music * BD.gain_at_rate(bad, len(music))), gm, auto=bad, chapters=chapters)
    assert not _get(checks, "transition-consistency")["ok"]
    assert not _all(checks, "transition-door")[1]["ok"]


def test_a_door_quieter_than_its_range_fails():
    music = _at(_noise(30.0), -32.0)
    gm = BD.gap_map(30.0, [(2.0, 10.0), (20.0, 28.0)], transitions=[(12.0, 18.0)], chapters=CH)
    auto = BD.automate(BD.grids(music)["kp"], gm)
    g = np.asarray(auto["gain_db"]).copy()
    a, b = int(round(12.0 / auto["grid_s"])), int(round(18.0 / auto["grid_s"]))
    g[a:b] -= 6.0                                          # A29(5)'s door, under the bed it leads into
    bad = dict(auto, gain_db=g)
    door = _get(BD.checks(BD.grids(music * BD.gain_at_rate(bad, len(music))), gm, auto=bad, chapters=CH),
                "transition-door")
    assert not door["ok"] and "louder" in door["evidence"]["fix"]


# --------------------------------------------------------------------------
# 4 and 5: coverage, and silence only by declaration
# --------------------------------------------------------------------------

def test_an_unscored_stretch_fails_coverage_and_silence_unless_declared():
    music = _at(_noise(40.0), -32.0)
    music[int(16.0 * RATE): int(24.0 * RATE)] = 0.0         # the gap between the two speeches has no music
    gm = BD.gap_map(40.0, SPEECH, chapters=CH)
    checks, _, _ = _run(music, gm)
    assert not _get(checks, "coverage-floor", "ch-1:unvoiced")["ok"]
    holes = _get(checks, "declared-silence-only")
    assert not holes["ok"] and holes["evidence"]["holes"][0]["dur_s"] > 1.5
    # declared, with its why: it is a decision, not a hole, and coverage does not count it
    sil = [{"start_s": 16.0, "end_s": 24.0, "why": "the record speaks for itself"}]
    gm = BD.gap_map(40.0, SPEECH, silences=sil, chapters=CH)
    checks, _, _ = _run(music, gm, silences=sil)
    assert _get(checks, "declared-silence-only")["ok"]
    assert _get(checks, "coverage-floor", "ch-1:unvoiced")["ok"]


def test_music_absent_under_most_of_the_voice_fails_the_voiced_floor():
    music = _at(_noise(40.0), -32.0)
    music[int(5.0 * RATE): int(13.0 * RATE)] = 0.0         # 8 of the first 10 s of speech unscored
    gm = BD.gap_map(40.0, SPEECH, chapters=CH)
    checks, _, _ = _run(music, gm)
    cov = _get(checks, "coverage-floor", "ch-1:voiced")
    assert not cov["ok"] and cov["evidence"]["share"] < 0.85


def test_declarations_need_a_why_and_a_forward_span_and_8_2_is_declared_by_the_engine():
    play = {"parts": [{"id": "ch-1", "shots": [{"id": "S1", "silence": "intended", "why": "held"},
                                               {"id": "S2", "silence": "intended"}],
                       "cues": []}],
            "moments": [{"id": "m1", "start_s": 71.1, "end_s": 68.2, "silence": "intended", "why": "inverted"},
                        {"id": "m2", "start_s": 5.0, "end_s": 9.0, "silence": "intended", "why": "fine"}]}
    probs = BD.declaration_problems(play)
    assert {(p["unit"], "why" in p["problem"]) for p in probs} == {("S2", True), ("m1", False)}
    shots = [{"id": "c1", "kind": "card", "f0": 24, "f1": 72}, {"id": "s9", "kind": "archive_still", "f0": 96,
                                                                 "f1": 144, "violence": True},
             {"id": "c2", "kind": "card", "f0": 200, "f1": 210}]
    auto = BD.auto_silences(shots, [{"id": "mv", "start_s": 20.0, "end_s": 22.0, "violence": True}], 24.0,
                            card_kind=lambda s: "silent" if s["id"] == "c1" else "chapter")
    assert [(a["unit"], a["start_s"], a["end_s"], a["why"]) for a in auto] == [
        ("c1", 1.0, 3.0, "rule 8.2"), ("s9", 4.0, 6.0, "rule 8.2"), ("mv", 20.0, 22.0, "rule 8.2")]


# --------------------------------------------------------------------------
# 6 and 7: the tail, and the room tone in a silence
# --------------------------------------------------------------------------

def test_music_cut_to_silence_fails_the_tail_and_a_hall_decay_passes():
    music = _at(_noise(30.0), -28.0)
    cut = music.copy()
    cut[int(20.0 * RATE):] = 0.0                            # a hard cut
    sil = [{"start_s": 20.0, "end_s": 30.0, "why": "the close"}]
    gm = BD.gap_map(30.0, [], silences=sil, chapters=CH)
    tail = _get(BD.checks(BD.grids(cut), gm, silences=sil, chapters=CH), "silence-tail")
    assert not tail["ok"] and tail["evidence"]["cuts"][0]["tail_s"] < 1.5
    # a held note cut off and left to the hall alone (RT60 1.9 s) still falls from -28 to -60 in about 1 s: a cut
    t = np.arange(len(music) - int(20.0 * RATE)) / RATE
    hall = (10 ** (-60 * t / 1.9 / 20)).astype(np.float32)
    held = music.copy()
    held[int(20.0 * RATE):] *= hall
    assert not _get(BD.checks(BD.grids(held), gm, silences=sil, chapters=CH), "silence-tail")["ok"]
    # composed to niente over 2 s (12 dB), then the hall: the ending and the tail together take 1.5 s or more
    ring = music.copy()
    dim = np.where(t < 2.0, -12.0 * t / 2.0, -12.0 - 60 * (t - 2.0) / 1.9)
    ring[int(20.0 * RATE):] *= (10 ** (dim / 20)).astype(np.float32)
    assert _get(BD.checks(BD.grids(ring), gm, silences=sil, chapters=CH), "silence-tail")["ok"]


def test_room_tone_in_a_declared_silence_stays_at_minus_72():
    sil = [{"start_s": 10.0, "end_s": 30.0, "why": "held"}]
    gm = BD.gap_map(30.0, [], silences=sil, chapters=CH)
    music = _at(_noise(30.0), -28.0)
    music[int(10.0 * RATE):] = 0.0
    hiss = np.zeros_like(music)
    hiss[int(10.0 * RATE):] = _noise(20.0, seed=9) * np.float32(10 ** (-64 / 20)) / np.float32(
        np.sqrt(np.mean(_noise(20.0, seed=9).astype(np.float64) ** 2)))           # about -64 dBFS: audible
    g = BD.grids(music)
    room = _get(BD.checks(g, gm, silences=sil, chapters=CH, room=BD.grids(music + hiss)), "room-tone")
    assert not room["ok"] and room["evidence"]["loud"][0]["room_dbfs"] > -72
    quiet = hiss * np.float32(10 ** (-16 / 20))                                    # about -80 dBFS
    assert _get(BD.checks(g, gm, silences=sil, chapters=CH, room=BD.grids(music + quiet)), "room-tone")["ok"]


# --------------------------------------------------------------------------
# A29 under A60, and the engine
# --------------------------------------------------------------------------

def test_a60_retires_a29s_level_numbers_and_keeps_the_rest():
    tr = {"rule": "transition-ceiling", "ok": False, "unit": "t"}
    keep = {"rule": "bed-breathing", "ok": True, "unit": "b"}
    reg = {"rule": "underscore-level", "ok": True, "unit": "r", "evidence": {"role": "regional"}}
    sting = {"rule": "underscore-level", "ok": False, "unit": "s", "evidence": {"role": "sting"}}
    assert [SC.a60_retired(c) for c in (tr, keep, reg, sting)] == [True, False, False, True]
    assert set(SC.A60_RETIRED) == {"bed-under-voice", "transition-ceiling", "transition-level", "duck-pumping",
                                   "silence-rests"}


def _plan(film, cue, frames=40 * 24):
    return {"film": str(film), "slug": "a60-test", "frames": frames, "duration_s": frames / 24, "lines": [],
            "shots": [], "speakers": {}, "assets": {}, "cues": [cue], "silences": [], "score_standard": dict(SC.STANDARD),
            "sound_contract": "A60", "silences_declared": []}


def test_build_mix_automates_an_a60_film_and_its_lints_block_a_final_render_and_warn_a_draft(tmp_path):
    import soundfile as sf
    film = tmp_path / "film"
    (film / "audio").mkdir(parents=True)
    y = _at(_noise(40.0), -46.0)                            # too quiet everywhere: A60 must refuse it
    sf.write(str(film / "audio" / "bed.wav"), y, RATE)
    cue = {"id": "bed", "kind": "music", "start_s": 0.0, "end_s": 40.0, "fade_in_s": 2.0, "fade_out_s": 2.0,
           "gain_db": -14.0}                                # levelled to -32, then 14 dB under: -46
    plan = _plan(film, cue)
    stems: dict = {}
    R.build_mix(plan, film, J.Journal(film="a60-mix"), stems=stems)
    assert "a60" in stems and stems["a60"]["gmap"][0]["cls"] == "gap"
    jd = J.Journal(film="a60-draft")
    assert R.a60_lints(jd, plan, stems, draft=True) == []
    rows = [e for e in J.read(jd.path) if e.get("kind") == "lint" and e.get("grammar") == "A60"]
    assert rows and all(r["severity"] == "warn" for r in rows)
    out = R.a60_lints(J.Journal(film="a60-final"), plan, stems)
    assert any(o.startswith("gap-lift") for o in out)
    # the A29 path is untouched for a plan that is not under A60 (a hand-made plan; build_plan always sets A60
    # on a scored film)
    legacy = dict(plan, sound_contract=None)
    j = J.Journal(film="a60-none")
    assert R.a60_lints(j, legacy, {}) == []
    assert any(e.get("rule") == "a60-unscored" for e in J.read(j.path))


# --------------------------------------------------------------------------
# A60 (3): the remix, the new sound on an existing master's picture
# --------------------------------------------------------------------------

def test_remix_puts_the_new_sound_on_the_masters_picture_and_refuses_a_master_of_another_length(rendered, tmp_path):
    import subprocess
    from conftest import HEIGHT
    master = rendered["out"] / "master.mp4"
    j = J.Journal(film="remix")
    s = R.render(rendered["film"], tmp_path / "remix", height=HEIGHT, workers=1, min_free_gb=1, remix=master, journal=j)
    new = tmp_path / "remix" / "master.mp4"
    assert new.is_file() and s["frames"] == R.count_frames(master) == R.count_frames(new)
    rows = {e["rule"]: e for e in J.read(j.path) if e.get("kind") == "lint" and e.get("rule") in ("remix-master",
                                                                                                    "master-format")}
    assert rows["remix-master"]["status"] == "pass" and rows["master-format"]["status"] == "pass"
    # the picture is copied, not re-encoded: the video streams are byte-identical
    def video(p):
        return subprocess.run([R.ffmpeg(), "-v", "error", "-i", str(p), "-map", "0:v:0", "-c", "copy", "-f", "md5", "-"],
                              capture_output=True, text=True).stdout
    assert video(master) == video(new)
    # a remixed master is a master (the release train, 2026-12-09): its sources.json records the remix's own run, not a
    # draft, the master's sha256 and what it was remixed from, so --sources-only and release can read it as final
    import json
    doc = json.loads((tmp_path / "remix" / "sources.json").read_text(encoding="utf-8"))
    assert doc["draft"] is False and doc["master_run"] == j.run and doc["master_sha256"] == R.sha256_file(new)
    assert doc["remix_of"] == str(master)
    assert R.master_was_draft(tmp_path / "remix") is False
    short = tmp_path / "short.mp4"
    subprocess.run([R.ffmpeg(), "-v", "error", "-y", "-i", str(master), "-c", "copy", "-t", "3", str(short)], check=True)
    with pytest.raises(R.Refused, match="--remix"):
        R.render(rendered["film"], tmp_path / "remix2", height=HEIGHT, workers=1, min_free_gb=1, remix=short)
    with pytest.raises(R.Refused, match="never overwritten"):
        R.render(rendered["film"], rendered["out"], height=HEIGHT, workers=1, min_free_gb=1, remix=master)


def test_the_gapmap_command_writes_the_gap_map_and_the_cue_sheet(film_safe, tmp_path):
    import json
    assert BD.main(["gapmap", str(film_safe), "--out", str(tmp_path)]) == 0
    doc = json.loads((tmp_path / "gapmap.json").read_text(encoding="utf-8"))
    assert doc["contract"] == "A60" and doc["gap_map"] and len(doc["cue_sheet"]) == len(doc["gap_map"])
    assert doc["summary"]["speech"] > 0 and doc["summary"]["gap"] > 0


# --------------------------------------------------------------------------
# 8: an archival voice is heard alone (founder 2026-12-08, "some places deserve silence")
# --------------------------------------------------------------------------

def test_archival_voices_are_declared_silences_merged_when_close_and_radio_can_hold_a_low_bed():
    play = {"parts": [{"id": "ch-1", "lines": [
        {"id": "N1", "kind": "narration", "start_s": 2.0},
        {"id": "A1", "kind": "testimony", "archival_audio": True, "clip": "FV-1", "start_s": 20.0, "in_s": 3.0,
         "out_s": 13.0},                                   # 20 to 30
        {"id": "A2", "kind": "testimony", "archival_audio": True, "clip": "FV-1", "start_s": 32.0, "in_s": 40.0,
         "out_s": 45.0},                                   # 32 to 37: 2 s after A1, no time for the music: one silence
        {"id": "A3", "kind": "testimony", "archival_audio": True, "clip": "FV-2", "start_s": 60.0, "in_s": 0.0,
         "out_s": 8.0, "archival_bed": "low"},             # radio chatter: a very low bed (Real World, 2026-12-08)
        {"id": "R1", "kind": "testimony", "start_s": 80.0}]}]}    # a reading (no archival audio): the bed stays
    out = BD.archival_silences(play)
    assert [(d["start_s"], d["end_s"], d["unit"]) for d in out] == [(20.0, 37.0, "A1+A2")]
    assert out[0]["door"] and out[0]["why"] == BD.ARCHIVAL_WHY
    assert BD.declaration_problems({"parts": [], "moments": [dict(out[0], silence="intended")]}) == []
    # already inside a declared silence: left to it
    assert BD.archival_silences(play, declared=[{"start_s": 19.0, "end_s": 40.0, "why": "x"}]) == []
    assert BD.archival_lows(play) == [{"start_s": 60.0, "end_s": 68.0, "unit": "A3"}]
    assert BD.archival_bed_problems(play) == []
    play["parts"][0]["lines"][3]["archival_bed"] = "quiet"
    assert [x["unit"] for x in BD.archival_bed_problems(play)] == ["A3"]


def test_a_low_bed_under_radio_sits_at_minus_45_and_every_a60_lint_holds():
    T = 60.0
    music = _at(_noise(T), -32.0)
    speech = [(4.0, 16.0), (24.0, 40.0), (48.0, 56.0)]   # narration, the radio tape, narration
    ch = [{"id": "ch-1", "start_s": 0.0, "end_s": T}]
    play = {"parts": [{"id": "ch-1", "lines": [{"id": "R1", "kind": "testimony", "archival_audio": True,
                                                  "clip": "RLR-1", "start_s": 24.0, "in_s": 0.0, "out_s": 16.0,
                                                  "archival_bed": "low"}]}]}
    lows = BD.archival_lows(play)
    gm = BD.gap_map(T, speech, lows=lows, chapters=ch)
    assert ("low", 24.0, 40.0) in [(s["cls"], s["start_s"], s["end_s"]) for s in gm]
    assert next(r for r in BD.cue_sheet(gm) if r["class"] == "bed-archival-low")["window_lufs"] == [-47.0, -43.0]
    checks, auto, played = _run(music, gm, chapters=ch)
    fails = [(c["rule"], c["unit"], c["evidence"].get("fix")) for c in checks if not c["ok"]]
    assert fails == []
    low = _all(checks, "bed-under-archival")
    assert len(low) == 1 and -47 <= low[0]["evidence"]["level_lufs"] <= -43


def test_the_score_leaves_an_archival_voice_through_doors_and_every_a60_lint_holds():
    T = 60.0
    music = _at(_noise(T), -32.0)
    speech = [(4.0, 16.0), (24.0, 34.0), (44.0, 56.0)]   # narration, the archival voice, narration
    ch = [{"id": "ch-1", "start_s": 0.0, "end_s": T}]
    play = {"parts": [{"id": "ch-1", "lines": [{"id": "A1", "kind": "testimony", "archival_audio": True,
                                                  "clip": "FV-1", "start_s": 24.0, "in_s": 0.0, "out_s": 10.0}]}]}
    sil = BD.archival_silences(play)
    gm = BD.gap_map(T, speech, silences=sil, chapters=ch)
    seg = next(s for s in gm if s["cls"] == "silence")
    assert seg["door"] and (seg["start_s"], seg["end_s"]) == (24.0, 34.0)
    checks, auto, played = _run(music, gm, silences=sil, chapters=ch)
    fails = [(c["rule"], c["unit"], c["evidence"].get("fix")) for c in checks if not c["ok"]]
    assert fails == []
    g, grid = np.asarray(auto["gain_db"]), auto["grid_s"]
    at = lambda s: float(g[int(round(s / grid))])                                       # noqa: E731
    d = auto["doors"][0]
    assert at(25.0) <= at(d['out_from_s']) - BD.DOOR_OUT_DEPTH_DB + 0.1 and at(33.5) == at(25.0)  # nothing under the voice
    assert at(24.0 - 0.1) < at(d['out_from_s']) - 35.0                                             # all but gone by its first word
    d = auto["doors"][0]
    assert BD.DOOR_RATE_MIN <= d["rate_db_per_s"] <= BD.DOOR_RATE_MAX
    assert d["out_from_s"] == pytest.approx(24.0 - d["depth_db"] / d["rate_db_per_s"], abs=0.01)
    # the tail is the fall itself: 1.5 s or more (silence-tail passed above), and no fall steeper than A37's 2 dB/100 ms
    assert SC.duck_slopes(10 ** (g / 20))["attack_db_per_100ms"] <= SC.DUCK_ATTACK_MAX_DB + 1e-6
    # it comes back after the voice, on the rise, to the gap bed
    assert at(34.0 + BD.RISE_S + 0.5) > at(34.0 + 0.2) + 30.0


def test_music_still_sounding_into_a_declared_silence_gets_a_door_and_its_tail():
    """A60 6 (The Next Village, 2026-12-09): a bed performed up to a declared silence would end by a cut; the
    automation opens the same door out into it, so the tail is 1.5 s or more, and leaves an already-ended score alone."""
    T = 40.0
    music = _at(_noise(T), -30.0)
    sil = [{"start_s": 20.0, "end_s": 26.0, "why": "the held breath"}]
    gm = BD.gap_map(T, [(4.0, 12.0), (30.0, 36.0)], silences=sil, chapters=CH)
    checks, auto, played = _run(music, gm, silences=sil)
    assert _get(checks, "silence-tail")["ok"] and _get(checks, "room-tone")["ok"]
    assert [d["archival"] for d in auto["doors"]] == [False]
    quiet = music.copy()
    quiet[int(17.0 * RATE):] = 0.0                       # the score's own ending, before the silence: no door
    assert BD.automate(BD.grids(quiet)["kp"], gm)["doors"] == []


@pytest.mark.parametrize("bed_lufs", [-34.0, -38.0, -42.0, -46.0])
def test_the_door_gives_a_tail_of_1_5_s_from_any_bed_level(bed_lufs):
    """The Next Village (2026-12-09): fixed rates gave tails of 0.8 to 1.4 s at some bed levels; the door's rate
    follows the music's level, so silence-tail holds across A60's range, and the gap before keeps its plateau."""
    T = 40.0
    music = _at(_noise(T), bed_lufs)
    play = {"parts": [{"id": "ch-1", "lines": [{"id": "A1", "kind": "testimony", "archival_audio": True,
                                                  "clip": "FV-1", "start_s": 26.0, "in_s": 0.0, "out_s": 6.0}]}]}
    sil = BD.archival_silences(play)
    gm = BD.gap_map(T, [(4.0, 12.0), (26.0, 32.0)], silences=sil, chapters=CH)
    checks, auto, _ = _run(music, gm, silences=sil)
    assert _get(checks, "silence-tail")["ok"], _get(checks, "silence-tail")["evidence"]
    assert _get(checks, "room-tone")["ok"]


def test_a_door_s_tail_is_read_off_its_curve_not_the_music_s_note_to_note_swing():
    """The Next Village (2026-12-09): note attacks 5 dB over the bed made the measured tail at a door 1.2 s though the
    door fell for 2 s; the door's tail is read off the automation's curve, and a gap whose rise a door cuts short is
    the door's (gap-rise)."""
    T = 40.0
    t = np.arange(int(T * RATE)) / RATE
    swing = (10 ** ((5.0 * (np.sin(2 * np.pi * 1.7 * t) > 0.6)) / 20)).astype(np.float32)   # an attack every 0.6 s
    music = _at(_noise(T) * swing, -36.0)
    play = {"parts": [{"id": "ch-1", "lines": [{"id": "A1", "kind": "testimony", "archival_audio": True,
                                                  "clip": "FV-1", "start_s": 24.0, "in_s": 0.0, "out_s": 6.0}]}]}
    sil = BD.archival_silences(play)
    gm = BD.gap_map(T, [(4.0, 18.5), (24.0, 30.0)], silences=sil, chapters=CH)   # the rise from 18.5 meets the door
    checks, auto, _ = _run(music, gm, silences=sil)
    assert _get(checks, "silence-tail")["ok"], _get(checks, "silence-tail")["evidence"]
    assert _get(checks, "gap-rise")["ok"], _get(checks, "gap-rise")["evidence"]


def test_narration_running_straight_into_radio_holds_its_bed_outside_the_edge():
    """Real World (2026-12-09): narration ending on the radio's first word; the fall to the -45 bed is the edge."""
    T = 50.0
    music = _at(_noise(T), -32.0)
    play = {"parts": [{"id": "ch-1", "lines": [{"id": "R1", "kind": "testimony", "archival_audio": True,
                                                  "clip": "RLR-1", "start_s": 20.0, "in_s": 0.0, "out_s": 12.0,
                                                  "archival_bed": "low"}]}]}
    gm = BD.gap_map(T, [(5.0, 20.0), (20.0, 32.0), (32.0, 44.0)], lows=BD.archival_lows(play), chapters=CH)
    checks, _, _ = _run(music, gm)
    assert _get(checks, "bed-hold")["ok"], _get(checks, "bed-hold")["evidence"]
    assert all(c["ok"] for c in _all(checks, "bed-under-speech") + _all(checks, "bed-under-archival"))


def test_a_short_gap_is_automated_on_its_plateau_the_span_gap_lift_judges():
    """The Next Village (2026-12-09): a 3.1 s gap whose plateau is 3 dB under the gap's mean."""
    T = 40.0
    music = _at(_noise(T), -32.0)
    a, b = int(16.0 * RATE), int(16.9 * RATE)
    music[a:b] *= np.float32(10 ** (-4.0 / 20))            # the music dips across the plateau of the gap 14.4-17.5
    gm = BD.gap_map(T, [(4.0, 14.4), (17.5, 30.0)], chapters=CH)
    checks, auto, _ = _run(music, gm)
    gl = [c for c in _all(checks, "gap-lift") if c["evidence"]["start_s"] == 14.4]
    assert gl and gl[0]["ok"], gl


def test_any_door_comes_back_on_the_rise_so_the_gain_never_jumps():
    """The Next Village (2026-12-09): a door into a declared silence left the gain 42 dB down to its end, then jumped
    back (duck-slope release 48 dB in 100 ms at 68.1 s)."""
    T = 40.0
    music = _at(_noise(T), -30.0)
    sil = [{"start_s": 20.0, "end_s": 26.0, "why": "the held breath"}]
    gm = BD.gap_map(T, [(4.0, 12.0), (30.0, 36.0)], silences=sil, chapters=CH)
    _, auto, _ = _run(music, gm, silences=sil)
    g = np.asarray(auto["gain_db"], np.float64)
    assert np.max(np.abs(np.diff(g))) * (0.1 / auto["grid_s"]) < 30.0     # no step: the rise eases over RISE_S


def test_a_phone_check_waiver_passes_only_the_residue_it_names():
    rng = np.random.default_rng(5)
    voice = (rng.standard_normal(200 * RATE) * 0.05).astype(np.float32)
    music = np.zeros_like(voice)
    music[30 * RATE: 31 * RATE] = voice[30 * RATE: 31 * RATE] * 0.33     # one second about 9.6 dB under the voice
    spans = [(0.0, 200.0)]
    base = SC.phone_check(voice, music, spans)
    under = base["checks"][0]["evidence"]["under_windows"]
    assert under and not base["checks"][0]["ok"]
    w = {"windows": under, "by": "CoS, founder-delegated", "ruling": "2026-12-08 20:13"}
    assert SC.phone_check(voice, music, spans, waiver=w)["checks"][0]["ok"]
    wrong = dict(w, windows=[{"at_s": 70.0, "margin_db": 10.0}])
    ev = SC.phone_check(voice, music, spans, waiver=wrong)["checks"][0]
    assert not ev["ok"] and ev["evidence"]["waiver"]["unmatched"]


def test_a_short_gap_after_a_featured_cue_does_not_step_down_before_the_voice():
    """The Next Village (2026-12-09): featured (0 dB) -> a 0.5 s gap (cut) -> speech (lifted): the pre-roll rise
    started from the gap's level, so the curve stepped down at its start (duck-slope attack 2.01 at 469.0 s)."""
    T = 40.0
    music = _at(_noise(T), -40.0)                                                  # a quiet bed: lifted under speech
    music[int(20.0 * RATE): int(26.1 * RATE)] *= np.float32(10 ** (12.0 / 20))     # the featured cue and the gap: loud
    gm = BD.gap_map(T, [(4.0, 15.0), (26.1, 36.0)], featured=[(20.0, 25.6)], chapters=CH)
    _, auto, _ = _run(music, gm)
    g, grid = np.asarray(auto["gain_db"], np.float64), auto["grid_s"]
    i0, i1 = int(round(24.5 / grid)), int(round(26.1 / grid))
    step = int(round(0.1 / grid))
    drop = max(float(g[i] - g[i + step]) for i in range(i0, i1 - step))
    assert drop <= 1.0, drop                              # no step down at the pre-roll's start (it was about 2 dB)


def _over_share():
    """Speech over 100 s with 5 s of it about 9.6 dB over the music: a residue well over 2% of the windows."""
    rng = np.random.default_rng(7)
    voice = (rng.standard_normal(100 * RATE) * 0.05).astype(np.float32)
    music = np.zeros_like(voice)
    music[30 * RATE: 35 * RATE] = voice[30 * RATE: 35 * RATE] * 0.33
    spans = [(0.0, 100.0)]
    ev = SC.phone_check(voice, music, spans)["checks"][0]["evidence"]
    return voice, music, spans, ev


def test_a_residue_over_the_share_needs_the_founders_share_ruling():
    """NFA (founder ruling 2026-12-11, "Waive all, finish"): over 2% of the windows passes only on a share_ruling by
    the founder that records the share heard; never more than that, never under the 8 dB floor."""
    voice, music, spans, ev = _over_share()
    share = ev["under"] / ev["windows"]
    assert share > SC.PHONE_WAIVER_SHARE and ev["min_margin_db"] >= SC.PHONE_WAIVER_FLOOR_DB
    w = {"windows": ev["under_windows"], "by": "founder", "ruling": "Waive all, finish"}
    plain = SC.phone_check(voice, music, spans, waiver=w)["checks"][0]
    assert not plain["ok"] and plain["evidence"]["waiver"]["share"] > SC.PHONE_WAIVER_SHARE
    ruled = dict(w, share_ruling={"by": "founder", "date": "2026-12-11", "ruling": "Waive all, finish",
                                  "measured_share": round(share, 4)})
    got = SC.phone_check(voice, music, spans, waiver=ruled)["checks"][0]
    assert got["ok"] and got["evidence"]["waiver"]["share_ruling"]["measured_share"] == round(share, 4)
    smaller = dict(ruled, share_ruling=dict(ruled["share_ruling"], measured_share=round(share - 0.01, 4)))
    assert not SC.phone_check(voice, music, spans, waiver=smaller)["checks"][0]["ok"]      # more than was ruled
    for bad in ({"by": "CoS", "ruling": "x", "measured_share": 0.05}, {"by": "founder", "ruling": " ", "measured_share": 0.05},
                {"by": "founder", "ruling": "x"}, "yes"):
        c = SC.phone_check(voice, music, spans, waiver=dict(w, share_ruling=bad))["checks"][0]
        assert not c["ok"] and c["evidence"]["waiver"]["share_ruling_problem"]


def test_the_floor_has_no_ruling():
    voice, music, spans, _ = _over_share()
    music[60 * RATE: 61 * RATE] = voice[60 * RATE: 61 * RATE] * 0.6           # about 4.4 dB: under the 8 dB floor
    ev = SC.phone_check(voice, music, spans)["checks"][0]["evidence"]
    assert ev["min_margin_db"] < SC.PHONE_WAIVER_FLOOR_DB
    w = {"windows": ev["under_windows"], "by": "founder", "ruling": "Waive all, finish",
         "share_ruling": {"by": "founder", "ruling": "Waive all, finish", "measured_share": 0.5}}
    assert not SC.phone_check(voice, music, spans, waiver=w)["checks"][0]["ok"]
