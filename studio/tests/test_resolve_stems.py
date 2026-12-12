"""--no-master --stems, the Resolve layout (founder ruling 2026-12-10, resolvestems.py): the engine's final mix as
beds, regions and every line, each file starting on a frame that falls on a whole sample, every fader at 0 dB,
summing to the programme (work/mix.wav times the programme gain) sample for sample."""

from __future__ import annotations

import math
from fractions import Fraction

import numpy as np
import pytest

from studio.engine import render as R
from studio.engine import resolvestems as RS
from studio.engine import stereo as ST

SR = R.AUDIO_RATE


def test_the_grid_is_the_shortest_whole_number_of_frames_on_a_whole_sample():
    assert RS.grid_samples(Fraction(24)) == 2000
    assert RS.grid_samples(Fraction(25)) == 1920
    assert RS.grid_samples(Fraction(30000, 1001)) == 8008                # five frames
    assert RS.grid_samples(Fraction(24000, 1001)) == 2002
    assert (RS.align_down(8009, 8008), RS.align_up(8009, 8008), RS.align_up(8008, 8008)) == (8008, 16016, 8008)


def test_regions_are_the_non_zero_stretches_with_near_ones_joined():
    x = np.zeros(100, np.float32)
    x[10:20] = 1
    x[23:30] = 1                    # 3 apart: joined at 5
    x[60:61] = 1
    assert RS.regions(x, 5) == [(10, 30), (60, 61)]
    assert RS.regions(x, 2) == [(10, 20), (23, 30), (60, 61)]
    assert RS.regions(np.zeros((8, 2), np.float32), 5) == []
    st = np.zeros((10, 2), np.float32)
    st[4, 1] = -0.5                 # sound on one channel only still counts
    assert RS.regions(st, 1) == [(4, 5)]


def test_the_limiter_envelope_holds_every_sample_under_the_ceiling_and_leaves_the_rest():
    rng = np.random.default_rng(3)
    prog = (rng.standard_normal((2 * SR, 2)) * 0.05).astype(np.float32)
    prog[24000:24010] = 0.95                                          # a 10-sample peak
    env = RS.limiter_env(prog, 0.5)
    assert np.max(np.abs(prog * env[:, None])) <= 0.5 + 1e-6
    assert env[:23640].min() == pytest.approx(1.0)                   # untouched before the ramp into its look-ahead block
    assert env[24010 + int(0.6 * SR):].min() > 0.999                  # recovered after the release
    assert env.min() == pytest.approx(0.5 / 0.95, rel=1e-3)


def _plan(fps_rate="24"):
    fps = float(Fraction(fps_rate))
    return {"fps": fps, "fps_rate": fps_rate, "frames": int(round(4 * fps)),
            "shots": [{"id": "S1", "kind": "archive_video", "f0": 0, "f1": int(round(2 * fps))},
                      {"id": "TS1", "kind": "title_sequence", "f0": int(round(2 * fps)), "f1": int(round(4 * fps))}],
            "lines": [{"id": "N:1", "kind": "narration", "text": "The morning was clear."},
                      {"id": "R:1", "kind": "reading", "speaker": "Ong", "read_by": "v-ong", "text": "x" * 200},
                      {"id": "A:1", "kind": "archival", "archival_audio": True, "speaker": "Boston Center"}],
            "narrator_voice": {"engine": "human", "credit": "Narrated by void's founder."},
            "reader_voices": {"R:1": "af_ong"}}


def _bus(fps_rate="24"):
    """A 4 s film's buses as build_mix captures them: voice from three lines, a clip's own sound in its first
    second, a title's sound in the last, music and ambience throughout; the A58 sides."""
    n = 4 * SR
    rng = np.random.default_rng(7)
    noise = lambda k: (rng.standard_normal(k) * 0.02).astype(np.float32)          # noqa: E731
    lines = []
    voice = np.zeros(n, np.float32)
    for lid, kind, at, k in (("N:1", "narration", 12345, 30000), ("R:1", "reading", 60001, 20000),
                             ("A:1", "archival", 100000, 25000)):
        a = noise(k) * 5
        voice[at:at + k] += a
        lines.append({"id": lid, "kind": kind, "start_sample": at, "start_s": at / SR, "gain_db": -1.5, "audio": a})
    clips_mid, clips_side = np.zeros(n, np.float32), np.zeros(n, np.float32)
    clips_mid[1000:40000], clips_side[1000:40000] = noise(39000), noise(39000) * 0.3
    title_mid, title_side = np.zeros(n, np.float32), np.zeros(n, np.float32)
    title_mid[2 * SR + 500:3 * SR], title_side[2 * SR + 500:3 * SR] = noise(SR - 500), noise(SR - 500) * 0.2
    music, s_music, amb, s_amb = noise(n), noise(n) * 0.4, noise(n) * 0.3, noise(n) * 0.2
    bus = {"voice": voice, "clips": clips_mid + title_mid, "music_ducked": music, "amb": amb, "lines": lines}
    sides = {"music_ducked": s_music, "amb": s_amb, "clips_mid": clips_mid, "clips": clips_side,
             "title_mid": title_mid, "title": title_side}
    mix_lr = (ST.centre(voice) + ST.from_ms(clips_mid, clips_side) + ST.from_ms(title_mid, title_side)
              + ST.from_ms(music, s_music) + ST.from_ms(amb, s_amb)).astype(np.float32)
    return bus, sides, mix_lr


def _placed_sum(built, n):
    total = np.zeros((n, 2), np.float64)
    for f in built["files"]:
        a = f["start_sample"]
        total[a:a + len(f["audio"])] += f["audio"]
    return total


@pytest.mark.parametrize("fps_rate", ["24", "30000/1001"])
def test_every_file_placed_whole_at_its_start_sums_to_the_programme(fps_rate):
    bus, sides, mix_lr = _bus(fps_rate)
    loud = {"normalised": True, "input_i": -24.0, "limiter": None}                # +6 dB to -18
    built = RS.build(_plan(fps_rate), bus, sides, loud, mix_lr)
    g = 10 ** (6 / 20)
    assert built["programme"] == {"post_gain_db": 6.0, "limiter": None}
    assert built["sum_error"] < 1e-6
    assert np.max(np.abs(_placed_sum(built, len(mix_lr)) - mix_lr * g)) < 1e-6
    grid = RS.grid_samples(Fraction(fps_rate))
    for f in built["files"]:
        assert f["start_sample"] % grid == 0, f                                   # Resolve places it exactly
        assert f["kind"] == "bed" or (f["start_sample"] + len(f["audio"])) % grid == 0 or \
            f["start_sample"] + len(f["audio"]) == len(mix_lr)
    kinds = [(f["kind"], f.get("bus") or f.get("id")) for f in built["files"]]
    assert kinds[:2] == [("bed", "music"), ("bed", "amb")]
    assert ("region", "own") in kinds and ("region", "title") in kinds


def test_a_line_is_centred_dual_mono_with_its_sound_where_the_mix_placed_it():
    bus, sides, mix_lr = _bus()
    built = RS.build(_plan(), bus, sides, {"normalised": True, "input_i": -18.0, "limiter": None}, mix_lr)
    lines = {f["id"]: f for f in built["files"] if f.get("kind_of") == "line"}
    n1 = lines["N:1"]
    assert (n1["start_sample"], n1["content_start_sample"]) == (12000, 12345)
    off = n1["content_start_sample"] - n1["start_sample"]
    np.testing.assert_allclose(n1["audio"][off:off + 30000, 0], bus["lines"][0]["audio"] * ST.G, atol=1e-7)
    assert np.array_equal(n1["audio"][:, 0], n1["audio"][:, 1]) and not n1["audio"][:off].any()
    assert (n1["speaker"], n1["class"]) == ("narrator", "human")
    assert (lines["R:1"]["voice"], lines["R:1"]["class"], lines["R:1"]["speaker"]) == ("af_ong", "computer", "Ong")
    assert len(lines["R:1"]["text"]) == 80 and lines["R:1"]["text"].endswith("…")
    assert lines["A:1"]["class"] == "archival"


def test_the_regions_are_named_for_the_shot_they_play_under():
    bus, sides, mix_lr = _bus()
    built = RS.build(_plan(), bus, sides, {"normalised": True, "input_i": -18.0, "limiter": None}, mix_lr)
    regs = [f for f in built["files"] if f["kind"] == "region"]
    assert [(r["bus"], r["shot"]) for r in regs] == [("own", "S1"), ("title", "TS1")]
    assert regs[0]["content_start_sample"] == 1000 and regs[0]["start_sample"] == 0


def test_when_the_limiter_ran_every_file_takes_the_same_envelope():
    """A peak in the music the master limiter must catch: the resolve envelope takes it under the ceiling on every
    file alike, so the files still sum to mix.wav times the same gain, and the sum stays under the ceiling."""
    bus, sides, _ = _bus()
    bus["music_ducked"][50000:50040] = 0.9
    sides["music_ducked"][50000:50040] = 0.0
    mix_lr = (ST.centre(bus["voice"]) + ST.from_ms(sides["clips_mid"], sides["clips"])
              + ST.from_ms(sides["title_mid"], sides["title"]) + ST.from_ms(bus["music_ducked"], sides["music_ducked"])
              + ST.from_ms(bus["amb"], sides["amb"])).astype(np.float32)
    loud = {"normalised": True, "input_i": -24.0,
            "limiter": {"attempts": [{"measured": {"input_i": -19.0}}], "pre_gain_db": 5.0, "ceiling_dbtp": -2.0,
                        "file": "work/mix-limited.wav"}}
    built = RS.build(_plan(), bus, sides, loud, mix_lr)
    lim = built["programme"]["limiter"]
    assert lim["resolve_envelope"]["max_reduction_db"] > 0 and built["programme"]["post_gain_db"] == pytest.approx(6.0)
    assert built["sum_error"] < 1e-6
    ceiling = 10 ** ((R.TARGET_TP - R.LIMIT_MARGIN_DB - RS.LIMIT_EXTRA_MARGIN_DB) / 20)
    post = 10 ** ((-18.0 - -19.0) / 20)                          # the limiter's post-gain, after the envelope
    assert np.max(np.abs(_placed_sum(built, len(mix_lr)))) <= ceiling * post + 1e-6


def test_write_refuses_a_stems_folder_that_is_not_ours(tmp_path):
    (tmp_path / "stems").mkdir()
    (tmp_path / "stems" / "notes.txt").write_text("mine", encoding="utf-8")
    from studio.engine.journal import Journal
    with pytest.raises(R.Refused, match="not an earlier render's stems"):
        RS.write(tmp_path, _plan(), {}, {}, {}, Journal(film="rs-test", out_dir=tmp_path))
    assert (tmp_path / "stems" / "notes.txt").read_text(encoding="utf-8") == "mine"


def _with_handles(before, after, fps_rate="24", loud=None, bump=False):
    """The 4 s film built, then own_handles over a fake reel: S1 plays the reel from 7.0 s and the reel's sound at
    reel time t is the constant t (so a handle's samples say where in the reel they came from)."""
    bus, sides, mix_lr = _bus(fps_rate)
    if bump:                                   # a peak the master limiter must catch, inside the clip's own sound
        sides["clips_mid"][20000:20040] = 0.9
        sides["clips"][20000:20040] = 0.0
        bus["clips"] = sides["clips_mid"] + sides["title_mid"]
        mix_lr = (ST.centre(bus["voice"]) + ST.from_ms(sides["clips_mid"], sides["clips"])
                  + ST.from_ms(sides["title_mid"], sides["title"]) + ST.from_ms(bus["music_ducked"], sides["music_ducked"])
                  + ST.from_ms(bus["amb"], sides["amb"])).astype(np.float32)
    plan = _plan(fps_rate)
    plan["shots"][0].update(in_s=7.0, _item={"_path": "reel.mp4"})
    built = RS.build(plan, bus, sides, loud or {"normalised": True, "input_i": -24.0, "limiter": None}, mix_lr)

    def reel_audio(path, a, b, channels=2):
        k = int(round((b - a) * SR))
        return np.repeat((a + np.arange(k) / SR)[:, None], 2, axis=1).astype(np.float32)

    RS.own_handles(plan, built, reel_audio=reel_audio, clip_room=lambda sh: (before, after))
    return plan, built, mix_lr


@pytest.mark.parametrize("fps_rate", ["24", "30000/1001"])
def test_an_own_sound_region_carries_the_reels_handles_and_its_visible_part_is_the_mix(fps_rate):
    """Founder 2026-12-11: the whole archival clip's sound is there to trim into. The handles are whole grid steps
    inside the picture's handles (capped at 30 s), at the programme gain, from the reel's own time either side; the
    part loom shows (head_samples in, tail_samples cut) is byte for byte what the mix placed, so the sum holds."""
    plan, built, mix_lr = _with_handles(3.0, 50.0, fps_rate)
    fps = R.fps_of(plan)
    grid = RS.grid_samples(Fraction(fps_rate))
    own = next(f for f in built["files"] if f.get("bus") == "own")
    hd = own["handles"]
    gf = int(round(grid * fps / SR))
    assert hd["head_frames"] == int(3.0 * fps) // gf * gf and hd["head_samples"] == round(hd["head_frames"] * SR / fps)
    assert hd["head_samples"] % grid == 0 and hd["tail_samples"] % grid == 0
    assert 29 * SR < hd["tail_samples"] <= 30 * SR                                      # capped at 30 s, not 50
    g = 10 ** (6 / 20)
    t0 = 7.0 + own["start_sample"] / SR                                                  # S1 starts at frame 0
    np.testing.assert_allclose(own["audio"][hd["head_samples"] - 1, 0], (t0 - 1 / SR) * g, rtol=1e-5)
    trimmed = []
    for f in built["files"]:
        h = f.get("handles") or {}
        x = f["audio"][h.get("head_samples", 0): len(f["audio"]) - h.get("tail_samples", 0)]
        trimmed.append(dict(f, audio=x))
    assert np.max(np.abs(_placed_sum({"files": trimmed}, len(mix_lr)) - mix_lr * g)) < 1e-6


def test_a_region_whose_shot_is_not_a_reel_keeps_no_handles():
    _, built, _ = _with_handles(3.0, 3.0)
    assert [f.get("handles") is not None for f in built["files"] if f["kind"] == "region"] == [True, False]


def test_finish_reads_a_handled_region_as_its_visible_part(tmp_path):
    """finish's programme from the stems: a region with handles counts only from head_samples in, tail cut."""
    import soundfile as sf
    from studio.engine import finish as F
    (tmp_path / "stems" / "regions").mkdir(parents=True)
    x = np.zeros((300, 2), np.float32)
    x[100:200] = 0.25
    sf.write(str(tmp_path / "stems" / "regions" / "own.wav"), x, SR, subtype="FLOAT")
    sj = {"length_samples": 400, "beds": [], "lines": [],
          "regions": [{"file": "regions/own.wav", "start_sample": 50,
                       "handles": {"head_samples": 100, "tail_samples": 100}}]}
    prog = F.stems_programme(tmp_path, sj)
    assert np.all(prog[50:150] == 0.25) and not prog[:50].any() and not prog[150:].any()


def test_a_limited_programme_still_gets_its_handles_at_the_envelope_of_each_join():
    """MS 2026-12-12: the master limiter acted (0.59 dB) and no region got handles. Now each handle carries the
    resolve envelope's gain at the join it continues, held, so a trim into it stays level; the visible sum holds."""
    loud = {"normalised": True, "input_i": -24.0,
            "limiter": {"attempts": [{"measured": {"input_i": -19.0}}], "pre_gain_db": 5.0, "ceiling_dbtp": -2.0,
                        "file": "work/mix-limited.wav"}}
    plan, built, mix_lr = _with_handles(3.0, 3.0, loud=loud, bump=True)
    assert built["programme"]["limiter"]["resolve_envelope"]["max_reduction_db"] > 0
    own = next(f for f in built["files"] if f.get("bus") == "own")
    hd = own["handles"]
    assert hd["head_samples"] > 0 and hd["tail_samples"] > 0 and len(hd["gain"]) == 2
    assert all("_gain_edges" not in f for f in built["files"])
    t0 = 7.0 + own["start_sample"] / SR
    np.testing.assert_allclose(own["audio"][hd["head_samples"] - 1, 0], (t0 - 1 / SR) * hd["gain"][0], rtol=1e-5)
    trimmed = []
    for f in built["files"]:
        h = f.get("handles") or {}
        trimmed.append(dict(f, audio=f["audio"][h.get("head_samples", 0): len(f["audio"]) - h.get("tail_samples", 0)]))
    want = built["sum_error"]
    assert want < 1e-6
    total = _placed_sum({"files": trimmed}, len(mix_lr))
    g, _ = RS.programme_gain(loud, mix_lr)
    assert np.max(np.abs(total - mix_lr * g[:, None])) < 1e-6
