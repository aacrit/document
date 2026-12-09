"""GRAMMAR A60 (4), the dialogue carve (CoS 2026-12-07): a sidechain dynamic EQ on the music and ambience under
speech, cutting the intelligibility band just enough for the phone-check, at most 9 dB, linked across L and R, lows
and highs untouched; bed-under-speech is judged on the broadband bed before it. Synthetic signals only."""

from __future__ import annotations

import json

import numpy as np
import pytest

from conftest import make_film
from studio.engine import bed as BD
from studio.engine import journal as J
from studio.engine import render as R
from studio.engine import score as SC
from studio.engine import stereo as ST

RATE = 48000
T = 20.0
SPAN = [(4.0, 16.0)]


def _noise(sec, seed, lo, hi):
    x = np.random.default_rng(seed).standard_normal(int(sec * RATE))
    return SC._filtered(x, lambda f: SC.butter_mag(f, lo, 4, "high") * SC.butter_mag(f, hi, 4, "low")).astype(np.float32)


def _at(x, lufs):
    return (x * np.float32(10 ** ((lufs - SC.integrated_lufs(x)) / 20))).astype(np.float32)


def _voice():
    """Speech-like noise (250 Hz to 3.5 kHz, syllables at 4 Hz) at -20 LUFS from 4 s to 16 s."""
    v = _noise(T, 1, 250, 3500)
    t = np.arange(len(v)) / RATE
    v *= (0.6 + 0.4 * np.sin(2 * np.pi * 4 * t)).astype(np.float32)
    v[(t < 4) | (t > 16)] = 0
    v[4 * RATE: 16 * RATE] = _at(v[4 * RATE: 16 * RATE], -20)
    return v


def _dense_bed(level):
    """A bed dense in the voice band (900 Hz to 4.5 kHz) with a low body (60 to 250 Hz, and 300 to 450 Hz) and air
    (9 to 14 kHz)."""
    return (_at(_noise(T, 2, 900, 4500), level - 0.5) + _at(_noise(T, 3, 60, 250), level - 6)
            + _at(_noise(T, 7, 300, 450), level - 9) + _at(_noise(T, 4, 9000, 14000), level - 12))


def _band_db(x, lo, hi):
    y = SC._filtered(x[5 * RATE: 15 * RATE], lambda f: SC.butter_mag(f, lo, 4, "high") * SC.butter_mag(f, hi, 4, "low"))
    return 10 * np.log10(np.mean(y.astype(np.float64) ** 2))


def _phone(v, bg):
    return SC.phone_check(v, bg, SPAN)["checks"][0]


def test_a_dense_bed_fails_the_phone_check_and_the_carve_passes_it_cutting_only_the_band():
    v, bed = _voice(), _dense_bed(-34.0)
    before = _phone(v, bed)
    assert not before["ok"] and before["evidence"]["min_margin_db"] < SC.PHONE_VOICE_MARGIN_DB
    cv = BD.carve(v, bed, SPAN, T)
    d = cv["depths"][0]
    assert -BD.CARVE_MAX_DB <= d["gain_db"] < 0 and not d["capped"]
    carved = BD.apply_carve(bed, cv["curve"], cv["shape"], presence=cv["presence"])
    after = _phone(v, carved)
    assert after["ok"] and after["evidence"]["min_margin_db"] >= SC.PHONE_VOICE_MARGIN_DB
    # just enough: a step shallower would not have passed
    assert d["min_margin_after_db"] < SC.PHONE_VOICE_MARGIN_DB + BD.CARVE_SAFETY_DB + 1.5
    # the band falls; the body and the air keep their level
    assert _band_db(bed, 1500, 3000) - _band_db(carved, 1500, 3000) > 3.0
    assert abs(_band_db(bed, 60, 250) - _band_db(carved, 60, 250)) < 0.2
    assert abs(_band_db(bed, 300, 450) - _band_db(carved, 300, 450)) < 1.0      # the body under 500 Hz is kept
    assert abs(_band_db(bed, 9000, 14000) - _band_db(carved, 9000, 14000)) < 0.5
    # outside speech (and past the release) it is untouched, sample for sample
    assert np.array_equal(carved[: int(3.9 * RATE)], bed[: int(3.9 * RATE)])
    assert np.array_equal(carved[int(16.3 * RATE):], bed[int(16.3 * RATE):])


def test_a_clear_bed_is_not_carved_and_an_impossible_one_is_capped():
    v = _voice()
    quiet = _dense_bed(-40.0)
    cv = BD.carve(v, quiet, SPAN, T)
    assert cv["depths"][0]["gain_db"] == 0.0 and not np.any(cv["curve"] < 0)
    assert np.array_equal(BD.apply_carve(quiet, cv["curve"], cv["shape"], presence=cv["presence"]), quiet)
    loud = _dense_bed(-20.0)
    cv = BD.carve(v, loud, SPAN, T)
    d = cv["depths"][0]
    assert d["gain_db"] == -BD.CARVE_MAX_DB and d["presence_db"] == -BD.CARVE_PRESENCE_MAX_DB and d["capped"]
    rec = BD.carve_record(cv)
    assert rec["capped"] == 1 and rec["deepest_db"] == -BD.CARVE_PRESENCE_MAX_DB


def test_the_curve_keys_on_the_voice_with_its_attack_and_release():
    c = BD.carve_curve([{"start_s": 4.0, "end_s": 16.0, "gain_db": -6.0}], T)
    t = np.arange(len(c)) * BD.CARVE_GRID_S
    assert c[np.argmin(abs(t - 10.0))] == pytest.approx(-6.0)
    assert c[np.argmin(abs(t - (4.0 - BD.CARVE_ATTACK_S - 0.02)))] == 0.0
    assert c[np.argmin(abs(t - (16.0 + BD.CARVE_RELEASE_S + 0.02)))] == 0.0
    assert -6.0 < c[np.argmin(abs(t - 16.125))] < 0.0                     # half way out of the release


def test_the_shape_follows_the_voice():
    low = _noise(T, 5, 250, 1500)
    high = _noise(T, 6, 2500, 4500)
    a, b = BD.carve_shape(low, SPAN), BD.carve_shape(high, SPAN)
    assert a["peak_hz"] < 1600 < b["peak_hz"]
    f = a["f"]
    i = np.argmin(abs(f - 3500))
    assert b["w"][i] > a["w"][i]                         # the cut is deeper where this voice speaks


# --------------------------------------------------------------------------
# The engine: build_mix carves under A60, linked in stereo; the bed's level holds
# --------------------------------------------------------------------------

def _film(tmp_path):
    import soundfile as sf
    film = make_film(tmp_path / "film")
    v = _noise(6.5, 1, 60, 1600)
    t = np.arange(len(v)) / RATE
    v *= (0.55 + 0.45 * np.sin(2 * np.pi * 4 * t)).astype(np.float32) * 0.2
    v[(t < 0.25) | (t > 6.25)] = 0
    sf.write(str(film / "audio" / "L1.wav"), v, RATE)
    (film / "score").mkdir(exist_ok=True)
    sf.write(str(film / "score" / "bed.wav"), ST.from_ms(_noise(22, 2, 900, 3000), 0.5 * _noise(22, 3, 900, 3000)),
             RATE, subtype="FLOAT")
    play = json.loads((film / "screenplay.json").read_text(encoding="utf-8"))
    play["music"] = [{"id": "M1", "kind": "music", "role": "underscore", "tradition": "underscore: the test",
                      "source": "test", "licence": "CC0", "start_s": 0.5, "end_s": 21.5, "fade_in_s": 1.5,
                      "fade_out_s": 2.0, "wav": "score/bed.wav"}]
    (film / "screenplay.json").write_text(json.dumps(play), encoding="utf-8")
    return film


def test_build_mix_carves_under_speech_so_the_phone_check_passes_and_the_bed_and_the_image_hold(tmp_path, monkeypatch):
    film = _film(tmp_path)
    # a stricter phone margin than the house's 15 dB, so this small fixture's bed needs the carve to meet it
    # (24 dB since the bed under speech went to -39, founder 2026-12-08: 4 dB more, as the bed is 4 dB quieter)
    monkeypatch.setattr(SC, "PHONE_VOICE_MARGIN_DB", 24.0)

    def mix(cap):
        monkeypatch.setattr(BD, "CARVE_MAX_DB", cap)
        monkeypatch.setattr(BD, "CARVE_PRESENCE_MAX_DB", 0.0 if cap == 0 else 15.0)
        j = J.Journal(film=f"carve-{cap}")
        plan = R.build_plan(film, W=640, H=360, burn_subtitles=False, journal=j, draft=True)
        assert plan["sound_contract"] == "A60"
        stems, sides = {}, {}
        m, placed = R.build_mix(plan, film, j, stems=stems, sides=sides, draft=True)
        return plan, stems, sides, m, placed, j

    _, stems0, *_ = mix(0.0)                                       # no carve: the words are covered
    assert not stems0["phone"]["checks"][0]["ok"]
    plan, stems, sides, m, placed, j = mix(9.0)
    assert stems["phone"]["checks"][0]["ok"]
    rec = stems["a60"]["carve"]
    assert rec["carved"] >= 1 and rec["capped"] == 0 and -15.0 <= rec["deepest_db"] < 0
    assert any(e["kind"] == "decision" and "dialogue carve" in e["what"] for e in J.read(j.path))
    # the bed's broadband level under speech, judged before the carve, holds at -39 +- 2
    sp = [c for c in BD.checks(stems["a60"]["music"], stems["a60"]["gmap"], auto=stems["a60"]["auto"],
                               chapters=R.a60_chapters(plan)) if c["rule"] == "bed-under-speech"]
    assert sp and all(c["ok"] for c in sp)
    # A58: linked across L and R, so the image holds: correlation, mono fold and the centred dialogue all pass
    st = ST.from_ms(m, sides["side"])
    assert R.stereo_lints(J.Journal(film="carve-st"), plan, st, sides, placed) == []


def test_the_lower_edge_reaches_700_hz_and_keeps_the_body_under_500():
    """Founder 2026-12-07, "arrange around the voice": the carve includes 700 Hz to 1 kHz (the music director re-voices
    the beds out of 400 Hz to 1 kHz under speech; the carve is the complement), and leaves the body under 500 Hz."""
    v = _voice()
    shape = BD.carve_shape(v, SPAN)
    f, w = shape["f"], shape["w"]

    def at(hz):
        return float(np.interp(hz, f, w))
    assert BD.CARVE_LO_HZ == 700.0
    assert at(850.0) > 0.4 and at(1000.0) > 0.45                    # 700 Hz to 1 kHz is carved
    assert at(400.0) < 0.12 and at(250.0) < 0.02                    # the body is not: under 0.6 dB at 400 Hz at full depth
    bed = _at(_noise(T, 8, 700, 1000), -30.0) + _at(_noise(T, 9, 60, 250), -36.0)
    curve = BD.carve_curve([{"start_s": 4.0, "end_s": 16.0, "gain_db": -9.0}], T)
    carved = BD.apply_carve(bed, curve, shape)
    assert _band_db(bed, 750, 950) - _band_db(carved, 750, 950) > 2.5
    assert abs(_band_db(bed, 60, 250) - _band_db(carved, 60, 250)) < 0.2


def _strings(level):
    """A string section's bed: notes whose harmonics stand in 1 to 4 kHz (four voices, 16 partials each, rolling off
    6 dB an octave), at ``level`` LUFS, with a low body (60 to 250 Hz, 300 to 450 Hz) beside it."""
    t = np.arange(int(T * RATE)) / RATE
    x = np.zeros(len(t))
    for f0 in (196.0, 247.0, 294.0, 392.0):
        for k in range(1, 17):
            if 900.0 <= k * f0 <= 4200.0:
                x += np.sin(2 * np.pi * k * f0 * t + k) / k
    return (_at(x.astype(np.float32), level) + _at(_noise(T, 3, 60, 250), level - 12)
            + _at(_noise(T, 7, 300, 450), level - 18))


def test_the_strings_harmonics_fail_at_9_db_and_the_presence_band_meets_the_margin_by_15():
    """CoS 2026-12-07: in NV and RW about 85% of the masking energy left after re-voicing and a 9 dB carve was the
    strings' 1 to 4 kHz harmonics. Under speech the presence band may go to 15 dB, the smallest depth that meets the
    phone-check; 700 Hz to 1 kHz stays at 9 dB and the body is untouched."""
    v, bed = _voice(), _strings(-29.0)
    assert not _phone(v, bed)["ok"]
    nine = BD.carve_shape(v, SPAN)
    c9 = BD.carve_curve([{"start_s": 4.0, "end_s": 16.0, "gain_db": -9.0}], T)
    assert not _phone(v, BD.apply_carve(bed, c9, nine))["ok"]                     # the old 9 dB cap: still covered
    cv = BD.carve(v, bed, SPAN, T)
    d = cv["depths"][0]
    assert d["gain_db"] == -BD.CARVE_MAX_DB and -BD.CARVE_PRESENCE_MAX_DB <= d["presence_db"] < -BD.CARVE_MAX_DB
    assert not d["capped"]
    carved = BD.apply_carve(bed, cv["curve"], cv["shape"], presence=cv["presence"])
    assert _phone(v, carved)["ok"]
    assert BD.carve_record(cv)["past_band_cap"] == 1
    # the smallest such depth: a step shallower in the presence band does not pass
    shallower = BD.carve_curve([dict(d, presence_db=d["presence_db"] + BD.CARVE_STEP_DB)], T, key="presence_db")
    assert not _phone(v, BD.apply_carve(bed, cv["curve"], cv["shape"], presence=shallower))["ok"] or         d["min_margin_after_db"] < SC.PHONE_VOICE_MARGIN_DB + BD.CARVE_SAFETY_DB + 0.5
    # 1.5 to 3 kHz falls by more than 9 dB; 750 to 950 Hz by at most 9; the body holds
    assert _band_db(bed, 1500, 3000) - _band_db(carved, 1500, 3000) > 9.0
    # partial by partial (a band filter would leak the deeper-cut 988 Hz partial): 784 and 882 Hz, under 1 kHz, fall
    # by at most 9 dB; 1470 and 1960 Hz, in the presence band, by more
    def partial_db(x, hz):
        seg = x[5 * RATE: 15 * RATE].astype(np.float64)
        spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
        return 20 * np.log10(spec[int(round(hz * len(seg) / RATE))])
    for hz in (784.0, 882.0):
        assert partial_db(bed, hz) - partial_db(carved, hz) <= 9.0 + 0.1
    for hz in (1470.0, 1960.0):
        assert partial_db(bed, hz) - partial_db(carved, hz) > 9.0
    assert abs(_band_db(bed, 60, 250) - _band_db(carved, 60, 250)) < 0.2
    assert abs(_band_db(bed, 300, 450) - _band_db(carved, 300, 450)) < 1.0


def test_the_presence_window_is_zero_at_1_khz_and_under_and_the_parts_sum_to_the_shape():
    f = np.array([500.0, 900.0, 1000.0, 1075.0, 1200.0, 2500.0, 3850.0, 4000.0, 4500.0])
    p = BD.presence_window(f)
    assert list(p[[0, 1, 2, 7, 8]]) == [0.0, 0.0, 0.0, 0.0, 0.0] and p[4] == p[5] == 1.0 and 0 < p[3] < 1
    shape = BD.carve_shape(_voice(), SPAN)
    ff = np.linspace(100, 8000, 500)
    assert np.allclose(BD._wmag(shape, "rest")(ff) + BD._wmag(shape, "presence")(ff), BD._wmag(shape)(ff))
    ladder = BD.carve_ladder()
    assert ladder[0] == (0.0, 0.0) and ladder[-1] == (-BD.CARVE_MAX_DB, -BD.CARVE_PRESENCE_MAX_DB)
    assert all(a >= -BD.CARVE_MAX_DB for a, _ in ladder) and all(b <= a for a, b in ladder)
