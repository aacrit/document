"""GRAMMAR A58: the stereo programme and the score as an acoustically mastered stereo performance (founder ruling
2026-12-06). The pan law and the mid/side convention, the decorrelator, the spatial model (placement by level and time
differences, the image-source geometry, the pinned hall IR, the FDN tail), the stereo lints in both directions,
dialogue centring, the linked duck, loudness measured on stereo, and the fixture film rendered end to end in stereo
(and in mono with --mono)."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from studio.engine import hall as H
from studio.engine import journal as J
from studio.engine import render as R
from studio.engine import stereo as ST
from studio.engine import titles as TS
from conftest import HEIGHT, WORKERS

RATE = ST.RATE


def _noise(seconds: float, seed: int = 1, lowpass_hz: float | None = 2000.0) -> np.ndarray:
    """Broadband noise, low-passed (music's energy sits under a few kHz), unit-ish RMS 0.1."""
    x = np.random.default_rng(seed).standard_normal(int(seconds * RATE))
    if lowpass_hz:
        X = np.fft.rfft(x)
        f = np.fft.rfftfreq(len(x), 1 / RATE)
        X /= np.sqrt(1 + (f / lowpass_hz) ** 4)
        x = np.fft.irfft(X, len(x))
    return (0.1 * x / np.sqrt(np.mean(x ** 2))).astype(np.float32)


# --------------------------------------------------------------------------
# The convention: constant-power pan law, mid and side
# --------------------------------------------------------------------------


def test_centre_keeps_power_and_folds_back_to_the_mono():
    m = _noise(1.0)
    st = ST.centre(m)
    assert st.shape == (len(m), 2) and np.array_equal(st[:, 0], st[:, 1])
    assert float(np.sum(st.astype(np.float64) ** 2)) == pytest.approx(float(np.sum(m.astype(np.float64) ** 2)), rel=1e-5)
    assert np.allclose(ST.fold(st), m, atol=1e-6)            # the mono fold is the source
    mid, side = ST.to_ms(st)
    assert np.allclose(mid, m, atol=1e-6) and np.abs(side).max() < 1e-7


def test_from_ms_round_trips_and_a_soundfile_read_keeps_the_engines_mid(tmp_path):
    l, r = _noise(1.0, 2), _noise(1.0, 3)
    p = tmp_path / "st.wav"
    sf.write(str(p), np.stack([l, r], axis=1), RATE, subtype="FLOAT")
    mid, side, kind = ST.read_ms(p)
    assert kind == "stereo"
    assert np.array_equal(mid, R._read_wav(p))                # the mid is what the engine always read, exactly
    out = ST.from_ms(mid, side)
    assert np.allclose(out[:, 0], l * ST.G, atol=1e-6) and np.allclose(out[:, 1], r * ST.G, atol=1e-6)


@pytest.mark.parametrize("make,kind", [
    (lambda m: np.stack([m, m], 1), "dual-mono"),
    (lambda m: np.stack([m, m * 1e-3], 1), "dead-channel"),
    (lambda m: np.stack([m, _noise(1.0, 9)], 1), "stereo"),
])
def test_a_source_that_is_mono_in_two_channels_is_centred(make, kind):
    m = _noise(1.0, 4)
    mid, side, got = ST.split(make(m))
    assert got == kind
    assert (side is None) == (kind != "stereo")


def test_a_reels_side_follows_ffmpegs_downmix_law_so_its_channels_come_back_at_unity(tmp_path):
    """ffmpeg's -ac 1 mid is (L + R) * G (measured), so the side is (L - R) * G and from_ms gives back L and R."""
    l, r = _noise(2.0, 5), _noise(2.0, 6) * 0.5
    p = tmp_path / "reel.wav"
    sf.write(str(p), np.stack([l, r], axis=1), RATE, subtype="FLOAT")
    mid = R.reel_audio(p, 0.0, 2.0)
    side, kind = R.reel_side(p, 0.0, 2.0, len(mid))
    assert kind == "stereo"
    out = ST.from_ms(mid, side)
    n = min(len(out), len(l))
    assert np.allclose(out[:n, 0], l[:n], atol=1e-5) and np.allclose(out[:n, 1], r[:n], atol=1e-5)


# --------------------------------------------------------------------------
# The decorrelator (a mono ambience)
# --------------------------------------------------------------------------


def test_the_decorrelator_never_changes_the_mono_fold_and_stays_positively_correlated():
    m = _noise(4.0, 7, lowpass_hz=None)
    st = ST.from_ms(m, ST.decorrelate(m))
    assert np.allclose(ST.fold(st), m, atol=1e-6)             # mono listeners hear the recording exactly
    meas = ST.measure(st)
    assert 0.5 <= meas["correlation"] <= 0.8                  # (1 - k^2) / (1 + k^2) = 0.6 for k at -6 dB
    assert meas["fold_loss_db"] <= 1.0                        # 10 log10(1 + k^2) = 0.97 dB at most
    assert abs(meas["balance_db"]) < 0.2                      # still centred on average
    # nothing of it under the high-pass: the side's bass is gone (a decorrelated bass is what sounds phasey)
    s = ST.decorrelate(m).astype(np.float64)
    S = np.abs(np.fft.rfft(s)) ** 2
    f = np.fft.rfftfreq(len(s), 1 / RATE)
    assert S[f < 80].sum() / S.sum() < 0.002


# --------------------------------------------------------------------------
# The stereo lints, in both directions
# --------------------------------------------------------------------------


def test_correlation_and_mono_fold_pass_in_phase_and_fail_out_of_phase():
    m = _noise(3.0, 8)
    good = ST.from_ms(m, 0.4 * _noise(3.0, 9))
    rows, bad = ST.sections_ok(good, [{"id": "a", "start_s": 0.0, "end_s": 3.0}])
    assert not bad and rows[0]["correlation"] > 0.5 and rows[0]["fold_loss_db"] < 1.0
    flipped = np.stack([m, -m], axis=1)                       # one channel's polarity inverted: cancels in mono
    rows, bad = ST.sections_ok(flipped, [{"id": "b", "start_s": 0.0, "end_s": 3.0}])
    assert any("out of phase" in b for b in bad) and any("mono fold" in b for b in bad)
    wide = ST.from_ms(0.3 * m, _noise(3.0, 10))               # more side than mid: anti-correlated, loses > 3 dB
    rows, bad = ST.sections_ok(wide, [{"id": "c", "start_s": 0.0, "end_s": 3.0}])
    assert rows[0]["correlation"] < 0 and rows[0]["fold_loss_db"] > ST.FOLD_LOSS_MAX_DB and len(bad) == 2


def test_sections_measured_from_mid_and_side_are_the_stereo_sections():
    mid, side = _noise(4.0, 50), 1.2 * _noise(4.0, 51)
    secs = [{"id": "a", "start_s": 0.5, "end_s": 1.5}, {"id": "b", "start_s": 2.0, "end_s": 3.75}]
    rows, bad = ST.sections_ok(ST.from_ms(mid, side), secs)
    rows2, bad2 = ST.sections_ok_ms(mid, side, secs)
    assert [r["correlation"] for r in rows] == [r["correlation"] for r in rows2]
    assert [r["fold_loss_db"] for r in rows] == [r["fold_loss_db"] for r in rows2] and bad == bad2 and len(bad) == 4


def test_a_silent_section_is_not_judged():
    rows, bad = ST.sections_ok(np.zeros((RATE, 2), np.float32), [{"id": "s", "start_s": 0.0, "end_s": 1.0}])
    assert not bad and rows[0]["judged"] is False


def test_dialogue_is_centred_and_a_panned_voice_is_refused():
    v = _noise(2.0, 11)
    music = ST.from_ms(0.05 * _noise(2.0, 12), 0.03 * _noise(2.0, 13))
    spans = [(0.2, 1.8)]
    ok_ev, bad = ST.dialogue_centred(ST.centre(v) + music, ST.centre(v), spans)
    assert not bad and abs(ok_ev["programme"]["balance_db"]) < ST.CENTRE_TOL_DB
    left = np.stack([v * 0.9, v * 0.5], axis=1)               # a voice 5 dB left of centre
    ev, bad = ST.dialogue_centred(left + music, left, spans)
    assert len(bad) == 2 and ev["programme"]["balance_db"] > ST.CENTRE_TOL_DB


def test_the_duck_is_linked_so_the_image_never_moves():
    l, r = _noise(2.0, 14), 0.4 * _noise(2.0, 15)
    music = np.stack([l, r], axis=1)
    duck = np.ones(len(l), np.float32)
    duck[RATE // 2: RATE] = 10 ** (-9 / 20)                   # A29's 9 dB duck
    out = ST.link_duck(music, duck)
    live = (np.abs(music[:, 1]) > 1e-4)
    ratio_before = music[live, 0] / music[live, 1]
    ratio_after = out[live, 0] / out[live, 1]
    assert np.allclose(ratio_before, ratio_after, rtol=1e-5)  # every sample's L/R ratio unchanged
    # the engine ducks the mid and the side by the same curve: identical to ducking L and R together
    mid, side = ST.to_ms(music)
    assert np.allclose(ST.from_ms(mid * duck, side * duck), out, atol=1e-6)


# --------------------------------------------------------------------------
# Loudness on stereo (A15)
# --------------------------------------------------------------------------


def test_a_centred_programme_measures_as_its_mono_self_and_loudnorm_keeps_two_channels(tmp_path):
    m = _noise(6.0, 16) * 0.5
    mono = R._measure(m)
    st = R._measure(ST.centre(m))
    assert st["input_i"] == pytest.approx(mono["input_i"], abs=0.1)        # BS.1770 sums the channels' power
    assert st["input_tp"] == pytest.approx(mono["input_tp"] - 3.01, abs=0.3)  # each channel peaks 3 dB lower
    src = tmp_path / "mix.wav"
    sf.write(str(src), ST.from_ms(m, 0.3 * _noise(6.0, 17)), RATE, subtype="FLOAT")
    loud = R.loudnorm(src, tmp_path / "mix-norm.wav")
    assert loud["normalised"] and loud["linear"]
    assert loud["output_i"] == pytest.approx(R.TARGET_LUFS, abs=0.5) and loud["output_tp"] <= R.TARGET_TP + 0.1
    assert sf.info(str(tmp_path / "mix-norm.wav")).channels == 2


# --------------------------------------------------------------------------
# The spatial model
# --------------------------------------------------------------------------


def test_air_absorption_is_iso_9613_1():
    """ISO 9613-1 Table 1, 20 C and 50% RH: 4.66 dB/km at 1 kHz, 9.86 at 2 kHz."""
    assert float(H.air_db_per_m(1000.0)) * 1000 == pytest.approx(4.66, abs=0.15)
    assert float(H.air_db_per_m(2000.0)) * 1000 == pytest.approx(9.86, abs=0.4)


def test_the_rooms_reverberation_is_sabines():
    ac = H.acoustics("hall")
    assert ac["volume_m3"] == pytest.approx(24 * 36 * 13)
    assert 1.6 <= ac["rt60_s"]["1000"] <= 2.2 and ac["rt60_s"]["8000"] < ac["rt60_s"]["1000"]   # the air takes the top
    assert ac["mixing_time_s"] == pytest.approx(math.sqrt(ac["volume_m3"]) / 1000, abs=1e-3)


@pytest.mark.parametrize("section,side", [("violins_1", "left"), ("cellos", "right"), ("voice", "centre")])
def test_placement_is_heard_by_level_and_time_difference(section, side):
    seat = H.resolve_seating([section], {"layout": "orchestra"})["players"][section]
    p = H.placement("hall", seat, "orchestra")
    if side == "left":
        assert p["azimuth_deg"] < -10 and p["ild_db"] > 1.0 and p["itd_us"] > 50     # L louder, R later
    elif side == "right":
        assert p["azimuth_deg"] > 10 and p["ild_db"] < -1.0 and p["itd_us"] < -50
    else:
        assert abs(p["ild_db"]) < 1.5 and abs(p["itd_us"]) < 60


def test_a_performed_click_on_the_left_arrives_first_and_louder_on_the_left():
    click = np.zeros(RATE, np.float32)
    click[1000] = 1.0
    take, rec = H.perform({"violins_1": click}, {"layout": "orchestra"})
    direct = take[: 1000 + int(0.004 * RATE)].astype(np.float64)              # the direct sound only
    l, r = direct[:, 0], direct[:, 1]
    assert np.sum(l ** 2) > np.sum(r ** 2) * 10 ** (1.0 / 10)                # ILD over 1 dB toward the left
    assert int(np.argmax(np.abs(l))) < int(np.argmax(np.abs(r)))            # and the left capsule hears it first
    assert rec["players"]["violins_1"]["itd_us"] > 0


def test_early_reflections_arrive_at_the_image_sources_geometric_delay():
    room = H.room_spec("chamber")
    seat = {"x": -1.0, "d": 2.0, "z": 1.2}
    h, info = H.early_ir(room, seat, "chamber")
    src = H._room_xyz(room, seat)
    cap = H.mic_pair(room, "chamber")["caps"][0]
    floor_img = src * np.array([1.0, 1.0, -1.0])                              # the floor (z = 0) image
    want = float(np.linalg.norm(floor_img - cap["pos"])) / H.C_SOUND
    taus = [c["tau_s"] for p in info["first_order"] for c in p["caps"][:1]]
    assert any(abs(t - want) < 1e-6 for t in taus)
    k = int(round(want * RATE))
    near = np.abs(h[k - 2: k + 3, 0]).max()
    before = np.abs(h[k - 40: k - 10, 0]).max()
    assert near > 3 * before                                                  # the reflection is there, at that sample
    direct = float(np.linalg.norm(src - cap["pos"])) / H.C_SOUND
    assert abs(int(np.argmax(np.abs(h[:, 0]))) - direct * RATE) <= 2        # and the direct sound leads it


def test_the_fdn_tail_decays_at_the_rooms_rt60_and_its_channels_are_partly_coherent():
    tail, rec = H.tail_ir("chamber", "chamber")
    assert rec["kind"] == "fdn" and len(rec["delays"]) == H.TAIL_LINES and len(set(rec["delays"])) == H.TAIL_LINES
    x = tail[int(rec["start_s"] * RATE):].astype(np.float64)
    e = np.cumsum((x ** 2).sum(axis=1)[::-1])[::-1]                         # Schroeder's backward integral
    db = 10 * np.log10(e / e[0])
    t5, t25 = np.argmax(db < -5) / RATE, np.argmax(db < -25) / RATE
    rt = 3 * (t25 - t5)                                                       # T20 * 3, ISO 3382
    assert rt == pytest.approx(H.acoustics("chamber")["rt60_s"]["1000"], rel=0.3)
    c = ST.measure(tail)["correlation"]
    assert 0.0 < c < 0.9                                                      # wide as the pair hears it, never anti-phase


def test_the_hall_ir_is_used_only_pinned(tmp_path):
    ir = np.random.default_rng(3).standard_normal((RATE, 2)) * np.exp(-np.arange(RATE) / 9000.0)[:, None]
    p = tmp_path / "hall.wav"
    sf.write(str(p), ir.astype(np.float32), RATE, subtype="FLOAT")
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    pin = {"kind": "ir", "file": "hall.wav", "sha256": sha, "licence": "CC BY 4.0", "source": "a test hall",
           "url": "https://example.org/hall.wav"}
    tail, rec = H.tail_ir("chamber", "chamber", tail=pin, base=tmp_path)
    assert rec["kind"] == "ir" and rec["sha256"] == sha and tail.shape[1] == 2
    with pytest.raises(H.HallError, match="hashes to"):
        H.tail_ir("chamber", "chamber", tail=dict(pin, sha256="0" * 64), base=tmp_path)
    with pytest.raises(H.HallError, match="allowlist"):
        H.tail_ir("chamber", "chamber", tail=dict(pin, licence="CC BY-NC 4.0"), base=tmp_path)
    with pytest.raises(H.HallError, match="url is missing"):
        H.tail_ir("chamber", "chamber", tail={k: v for k, v in pin.items() if k != "url"}, base=tmp_path)
    mono = tmp_path / "mono.wav"
    sf.write(str(mono), ir[:, 0].astype(np.float32), RATE, subtype="FLOAT")
    with pytest.raises(H.HallError, match="not stereo"):
        H.tail_ir("chamber", "chamber", base=tmp_path, tail=dict(pin, file="mono.wav",
                                                                 sha256=hashlib.sha256(mono.read_bytes()).hexdigest()))


def test_seating_is_recorded_and_an_unknown_instrument_is_never_guessed():
    st = H.resolve_seating(["violin", "cello_pizz", "piano"])
    assert st["layout"] == "chamber" and st["room"] == "chamber"
    assert st["players"]["violin"]["from"] == "chamber:violins_1" and st["players"]["cello_pizz"]["x"] > 0
    with pytest.raises(H.HallError, match="no seat for"):
        H.resolve_seating(["violin", "theremin"])
    st = H.resolve_seating(["violin", "theremin"], {"players": {"theremin": {"x": 1.0, "d": 3.0, "z": 1.3}}})
    assert st["players"]["theremin"]["from"] == "declared"
    with pytest.raises(H.HallError, match="off the stage"):
        H.placement("chamber", {"x": 40.0, "d": 2.0, "z": 1.2}, "chamber")


def test_a_performance_is_mono_compatible_clean_and_never_loops_its_room_tone():
    rest = np.zeros(4 * RATE, np.float32)                                    # the score rests for its last 4 s
    stems = {"violins_1": np.concatenate([_noise(4.0, 20), rest]), "cellos": np.concatenate([_noise(4.0, 21), rest]),
             "flute": np.concatenate([_noise(4.0, 22) * 0.5, rest])}
    take, rec = H.perform(stems, {"layout": "chamber"})
    take = H.master(take, -12.0)
    tone = H.room_tone(_noise(30.0, 23, lowpass_hz=3000.0), len(take))
    rms = np.sqrt(np.mean(tone.astype(np.float64) ** 2, axis=0))
    assert np.all(20 * np.log10(rms) <= H.ROOM_TONE_MAX_DBFS + 0.01)        # score-clean: -72 dBFS in each channel
    take = take + tone
    m = ST.measure(take)
    assert m["correlation"] >= 0.0 and m["fold_loss_db"] <= ST.FOLD_LOSS_MAX_DB
    assert rec["layout"] == "chamber" and set(rec["players"]) == set(stems) and rec["tail"]["kind"] == "fdn"
    assert rec["room"]["rt60_s"]["1000"] > 1.0 and rec["mic"]["angle_deg"] == 110.0
    with pytest.raises(H.HallError, match="never looped"):
        H.room_tone(_noise(1.0, 24), RATE * 2)
    rep = H.check(take, spans=[{"id": "s1", "start": 0.5, "end": 3.5}], rests=[{"id": "r1", "start": 6.0, "end": 8.0}])
    assert rep["ok"], rep["problems"]
    assert rep["floors"] and rep["floors"][0]["floor_dbfs"] <= H.ROOM_TONE_MAX_DBFS + 0.5
    hiss = take + 0.01 * _noise(len(take) / RATE, 27, lowpass_hz=None)[:, None].repeat(2, axis=1)[: len(take)]
    bad = H.check(hiss, rests=[{"id": "r1", "start": 6.0, "end": 8.0}])
    assert not bad["ok"] and "score-clean" in bad["problems"][0]           # an audible floor is refused
    assert not H.check(ST.fold(take))["ok"]                                  # a mono score is not a stereo performance


def test_a_hall_performed_takes_room_is_the_model_or_a_pinned_ir(tmp_path):
    """room-ir-licence (A29 take) on a take performed by the hall: an FDN tail is a modelled room (nothing to license);
    an IR tail is held to the room IR's rule (an open licence, its source and url) and must carry its sha256 pin."""
    from studio.engine import score as SC
    import test_score_take as T
    good = T._abs(T._manifest(tmp_path), tmp_path)
    _, rec = H.perform({"cellos": _noise(1.0, 60)}, {"layout": "solo"})
    man = {"room_tone": good["room_tone"], "performance": rec}
    ir = {c["rule"]: c for c in SC.take_provenance(T._take(manifest=man))}["room-ir-licence"]
    assert ir["ok"] and "modelled" in ir["evidence"]["source"]
    pinned = dict(rec, tail={"kind": "ir", "sha256": "a" * 64, "licence": "CC BY 4.0", "source": "a hall",
                             "url": "https://example.org/ir.wav"})
    assert {c["rule"]: c for c in SC.take_provenance(T._take(manifest=dict(man, performance=pinned)))}["room-ir-licence"]["ok"]
    for bad in ({"licence": "All rights reserved"}, {"sha256": "nope"}, {"url": ""}):
        perf = dict(pinned, tail=dict(pinned["tail"], **bad))
        assert not {c["rule"]: c for c in SC.take_provenance(T._take(manifest=dict(man, performance=perf)))}["room-ir-licence"]["ok"]


def test_the_mastering_bus_is_linked_and_changes_no_width():
    st = ST.from_ms(_noise(2.0, 25), 0.5 * _noise(2.0, 26))
    out = H.master(st, -6.0)
    a, b = ST.measure(st[RATE // 2: -RATE // 2]), ST.measure(out[RATE // 2: -RATE // 2])
    assert b["correlation"] == pytest.approx(a["correlation"], abs=0.01)
    assert b["balance_db"] == pytest.approx(a["balance_db"], abs=0.05)
    assert b["rms_l_dbfs"] == pytest.approx(a["rms_l_dbfs"] - 6.0, abs=0.1)


# --------------------------------------------------------------------------
# The series titles keep their own stereo mix
# --------------------------------------------------------------------------


@pytest.mark.parametrize("with_tail", [False, True])
def test_a_titles_side_is_cut_and_continued_exactly_as_its_mid(with_tail):
    """Replaying title_track's operations on the mid itself gives the mid's own result, sample for sample: the side
    is cut, spliced, continued and faded by the same choices."""
    rate = RATE
    master = np.concatenate([_noise(3.0, 30), _noise(3.0, 31) * 0.003]).astype(np.float32)   # music, then its room
    tail = np.concatenate([master, _noise(4.0, 32) * 0.003]).astype(np.float32) if with_tail else None
    title_n, end_n = int(5.0 * rate), int(8.0 * rate)
    out, how = TS.title_track(master, title_n, end_n, tail=tail, side=master, tail_side=tail)
    assert np.array_equal(how.pop("_side"), out)
    assert how["from"] == ("tail" if with_tail else "room")


# --------------------------------------------------------------------------
# The fixture film, end to end in stereo (and --mono)
# --------------------------------------------------------------------------


def _lints(journal: str, rule: str) -> list[dict]:
    return [e for e in J.read(journal) if e["kind"] == "lint" and e.get("rule") == rule]


def test_the_fixture_film_renders_in_stereo_end_to_end(rendered):
    """The shared render (the default): its master's sound is two channels of AAC at 48 kHz, its mix is the stereo
    programme, every stereo lint ran and passed, and sources.json says so."""
    master = Path(rendered["master"])
    assert TS.audio_channels(R.ffprobe(), str(master)) == 2
    mix, sr = sf.read(str(Path(rendered["out"]) / "work" / "mix.wav"), dtype="float32", always_2d=True)
    assert sr == RATE and mix.shape[1] == 2
    for rule in ("stereo-correlation", "mono-fold", "dialogue-centre"):
        got = _lints(rendered["journal"], rule)
        assert got and all(e["status"] == "pass" for e in got), (rule, got)
    fmt = _lints(rendered["journal"], "master-format")[0]
    assert fmt["evidence"]["audio_channels"] == 2 == fmt["evidence"]["expected_audio_channels"]
    doc = json.loads(Path(rendered["sources"]).read_text(encoding="utf-8"))
    assert doc["audio"]["channels"] == 2 and doc["audio"]["layout"] == "stereo"
    # the fixture is its voices only (its ambience WAV is absent): the programme is the centred dialogue
    meas = ST.measure(mix)
    assert meas["correlation"] > 0.999 and abs(meas["balance_db"]) < 0.01
    sp = _lints(rendered["journal"], "stereo-correlation")[0]["evidence"]["programme"]
    assert sp["correlation"] == pytest.approx(meas["correlation"], abs=1e-3)


@pytest.fixture(scope="module")
def scored(film_safe, tmp_path_factory) -> dict:
    """The fixture film with a score and an ambience: a stereo take performed by the hall (two players, a chamber
    layout) as a music cue, and the fixture's ambience cue as a mono recording. Rendered whole, as a draft (the
    synthetic score is not held to A29 here), with --stems."""
    import shutil
    root = tmp_path_factory.mktemp("scored")
    film = root / "fixture"
    shutil.copytree(film_safe, film, ignore=shutil.ignore_patterns("out"))
    rest = np.zeros(2 * RATE, np.float32)
    take, rec = H.perform({"violins_1": np.concatenate([_noise(9.0, 40, 1500.0), rest]),
                           "cellos": np.concatenate([_noise(9.0, 41, 600.0), rest])}, {"layout": "chamber"})
    sf.write(str(film / "audio" / "M1.wav"), H.master(take, -6.0), RATE, subtype="FLOAT")
    sf.write(str(film / "audio" / "C1.wav"), _noise(4.0, 42, 3000.0) * 0.3, RATE, subtype="FLOAT")
    play = json.loads((film / "screenplay.json").read_text(encoding="utf-8"))
    play["music"] = [{"id": "M1", "kind": "music", "source": "the hall, a test performance", "licence": "CC0",
                      "start_s": 2.0, "end_s": 11.0, "fade_in_s": 2.0, "fade_out_s": 2.0, "wav": "audio/M1.wav"}]
    (film / "screenplay.json").write_text(json.dumps(play, indent=2), encoding="utf-8")
    out = root / "out"
    s = R.render(film, out, height=HEIGHT, workers=WORKERS, min_free_gb=1, encode_preset="veryfast", draft=True,
                 write_stems=True)
    return dict(s, out=out, performance=rec)


def test_a_scored_film_renders_end_to_end_with_a_stereo_score_and_a_decorrelated_ambience(scored):
    j = scored["journal"]
    assert TS.audio_channels(R.ffprobe(), scored["master"]) == 2
    stereo = _lints(j, "score-stereo")[0]
    assert stereo["status"] == "pass"
    m1 = [c for c in stereo["evidence"]["cues"] if c["id"] == "M1"][0]
    assert m1["stereo"] is True and m1["source"] == "stereo"
    c1 = [c for c in stereo["evidence"]["cues"] if c["id"] == "C1"][0]
    assert c1["decorrelated"] is True and c1["stereo"] is False
    for rule in ("stereo-correlation", "mono-fold", "dialogue-centre"):
        got = _lints(j, rule)
        assert got and all(e["status"] == "pass" for e in got), (rule, got)
    fold = _lints(j, "mono-fold")[0]["evidence"]
    assert [r["id"] for r in fold["score"]] == ["M1"]
    # real stereo stems for loom and Resolve: the voice mono, the score and the ambience two channels with a side
    stems = Path(scored["out"]) / "stems"
    man = json.loads((stems / "stems.json").read_text(encoding="utf-8"))
    assert man["layout"] == "stereo" and man["channels"]["voice.wav"] == 1
    music, _ = sf.read(str(stems / "music_preduck.wav"), dtype="float32", always_2d=True)
    amb, _ = sf.read(str(stems / "amb.wav"), dtype="float32", always_2d=True)
    assert music.shape[1] == 2 == amb.shape[1]
    mm, am = ST.measure(music), ST.measure(amb)
    assert mm["judged"] and 0.0 <= mm["correlation"] < 0.98      # a real image: not dual mono, never out of phase
    assert am["judged"] and 0.4 <= am["correlation"] < 0.9       # the decorrelated ambience
    # the score's image: violins left, cellos right, as seated
    assert scored["performance"]["players"]["violins_1"]["ild_db"] > 0 > scored["performance"]["players"]["cellos"]["ild_db"]
    # the master's own loudness, measured on the stereo programme (A15)
    loud = json.loads(Path(scored["sources"]).read_text(encoding="utf-8"))["loudness"]
    assert loud["output_i"] == pytest.approx(R.TARGET_LUFS, abs=1.0) and loud["output_tp"] <= R.TARGET_TP + 0.5


def test_mono_is_the_fallback_and_the_stereo_programme_folds_to_it(film_safe, rendered, tmp_path):
    """--mono renders the sound as it was before A58: one channel. Where both renders placed the voices in one pass,
    the stereo programme's mono fold is that mono programme (the mid is unchanged by A58)."""
    s = R.render(film_safe, tmp_path / "mono", height=HEIGHT, workers=WORKERS, min_free_gb=1, encode_preset="veryfast",
                 audio_only=True, mono=True)
    mono, _ = sf.read(str(tmp_path / "mono" / "work" / "mix.wav"), dtype="float32", always_2d=True)
    assert mono.shape[1] == 1
    assert not _lints(s["journal"], "stereo-correlation")
    st, _ = sf.read(str(Path(rendered["out"]) / "work" / "mix.wav"), dtype="float32", always_2d=True)

    def passes(j):
        return [e for e in J.read(j) if e["kind"] == "decision" and e.get("unit") == "voice-ceiling"][0]["evidence"]["passes"]

    if passes(s["journal"]) == passes(rendered["journal"]) == 1:
        n = min(len(st), len(mono))
        assert np.allclose(ST.fold(st[:n]), mono[:n, 0], atol=1e-5)


def test_main_parses_mono(monkeypatch):
    seen = {}
    monkeypatch.setattr(R, "render", lambda *a, **k: seen.update(k) or {"master": "m", "journal": "j", "frames": 0,
                                                                          "duration_s": 0.0, "sources": None,
                                                                          "wall_s": 0.0, "rendered": [], "cached": []})
    try:
        R.main(["films/does-not-matter", "--mono"])
    except Exception:
        pass
    assert seen.get("mono") is True
