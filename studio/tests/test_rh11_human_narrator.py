"""RH-11: the founder's real read as a human narrator class (Agentique decision 2026-12-04, the recording hub design).

The engine plans and fits a human read from a timing manifest alone (durations, extents, word times, hashes): the
audio never leaves the laptop. Disclosure is three-state (human, clone, computer), tested in both directions. A human
take is cleaned per the founder's issue #9 ruling (session_cleanup: spectral subtraction, or none on a quiet room) and
judged against -72 dBFS, with no profile shift, drift reference or narrator EQ. The fit grows the owning shot, never
the reverse, and a line that would now run into black holds the picture before it."""

import json
from pathlib import Path

import numpy as np
import pytest

from studio.engine import description as DSC
from studio.engine import humanfit as HF
from studio.engine import journal as J
from studio.engine import narrator as NR
from studio.engine import render as R

HUMAN = dict(NR.HUMAN_NARRATOR)
SHA = "a" * 64


# --------------------------------------------------------------------------
# Three-state disclosure, both directions
# --------------------------------------------------------------------------

def test_the_three_classes_and_their_credits():
    assert NR.voice_class(HUMAN) == "human"
    assert NR.voice_class(NR.HOUSE_NARRATOR) == "computer"
    assert NR.voice_class({"engine": "kokoro", "class": "clone", "credit": NR.CLONE_CREDIT}) == "clone"
    assert NR.CREDITS["human"] == "Narrated by void's founder. Quoted words are read by a computer voice."
    for cls, credit in NR.CREDITS.items():
        voice = {"engine": "human" if cls == "human" else "kokoro", "class": cls, "credit": credit}
        assert NR.disclosure_problems(voice) == [], cls


def test_a_human_credit_never_calls_the_narrator_a_machine_and_keeps_the_readings_disclosure():
    assert NR.disclosure_problems(dict(HUMAN, credit="Narrated by a computer voice")) != []
    assert any("machine" in p for p in NR.disclosure_problems(dict(HUMAN, credit="Narrated by a synthesised founder. "
                                                                      "Quoted words are read by a computer voice.")))
    assert any("Quoted words" in p for p in NR.disclosure_problems(dict(HUMAN, credit="Narrated by void's founder.")))
    assert any("needs its credit" in p for p in NR.disclosure_problems(dict(HUMAN, credit="")))


def test_a_synthetic_voice_is_never_credited_as_a_real_read():
    # the human credit on a computer voice, and a human class on a synthetic engine, are refused
    assert NR.disclosure_problems(dict(NR.HOUSE_NARRATOR, credit=NR.HUMAN_CREDIT)) != []
    assert NR.disclosure_problems({"engine": "kokoro", "voice": "af_aoede", "class": "human",
                                   "credit": NR.HUMAN_CREDIT}) != []
    assert NR.disclosure_problems({"engine": "human", "class": "computer", "credit": NR.CREDIT}) != []
    # a clone must say computer voice and cloned
    assert NR.disclosure_problems({"engine": "kokoro", "class": "clone", "credit": "Narrated by Void's voice"}) != []
    assert NR.disclosure_problems({"engine": "kokoro", "class": "clone", "credit": NR.CREDIT}) != []


def test_a_human_narrator_takes_no_synthesis_setting_and_no_narrator_eq():
    assert NR.narrator_problems(HUMAN) == []
    assert NR.narrator_problems(dict(HUMAN, speed=0.88)) != []
    assert NR.narrator_problems(dict(HUMAN, pitch_shift_st=-2)) != []
    eq, how, probs = R.narrator_eq_resolve({}, HUMAN)
    assert eq is None and how.startswith("off") and probs == []
    assert R.narrator_eq_resolve({"narrator_eq": {"warmth": {"db": 1}}}, HUMAN)[2] != []


def test_description_and_sources_say_the_class():
    assert DSC.notes({"narrator": {"credit": NR.HUMAN_CREDIT, "engine": "human", "voice": "founder",
                                   "class": "human"}})["narrator"] == DSC.HUMAN_NOTE
    assert "computer" not in DSC.HUMAN_NOTE
    assert DSC.notes({"narrator": {"engine": "x", "class": "clone"}})["narrator"] == DSC.CLONE_NOTE
    computer = DSC.notes({"narrator": {"credit": NR.CREDIT, "engine": "orpheus", "voice": "tara"}})["narrator"]
    assert computer.startswith("Narration: a computer voice") and "founder" not in computer


# --------------------------------------------------------------------------
# The timing manifest and custody
# --------------------------------------------------------------------------

def _takes_path(*parts):
    return "/".join(["C:", "void" + "-takes", *parts])        # built, never written whole (the repo's custody lint)


def test_custody_refuses_paths_audio_names_and_blobs_and_passes_timing():
    clean = {"lines": {"N1": {"sha256": SHA, "dur_s": 3.2, "take": "film/x/N1/abcd1234/t01",
                              "words": [{"w": "Delhi.", "start_s": 0.1, "end_s": 0.5}]}}}
    assert NR.custody_problems(clean) == []
    assert NR.custody_problems({"lines": {"N1": {"wav": "N1.wav"}}}) != []                       # a key naming audio
    assert NR.custody_problems({"x": _takes_path("film", "a.wav")}) != []                         # the takes folder
    assert NR.custody_problems({"x": "D:/document-media/a.json"}) != []                           # any local path
    assert NR.custody_problems({"x": "N1.t01.flac"}) != []                                        # an audio file name
    assert NR.custody_problems({"x": "QUJD" * 200}) != []                                         # an encoded blob


def _export(lines):
    rows = []
    for ln in lines:
        rows.append({"id": ln["id"], "wav": _takes_path("film", "x", f"{ln['id']}.wav"), "take": f"film/x/{ln['id']}/t01",
                     "wav_sha256": SHA, "text_sha256": NR.sha256_text(ln["text"]),
                     "extent": {"threshold_dbfs": -70.0, "floor_dbfs": -77.0, "sample_rate": 48000,
                                "start_s": 0.3, "end_s": ln["read_s"] + 0.3},
                     "dur_s": ln["read_s"] + 1.5,
                     "words": [{"w": w, "start_s": 0.3 + i * ln["read_s"] / len(ln["text"].split()),
                                "end_s": 0.3 + (i + 0.8) * ln["read_s"] / len(ln["text"].split())}
                               for i, w in enumerate(ln["text"].split())]})
    return {"schema": "rh-film-export/1", "voice": {"engine": "human", "voice": "founder", "class": "human"},
            "freeze": {"script_sha256": SHA}, "lines": rows}


def test_the_timing_manifest_holds_no_audio_and_no_path():
    lines = [{"id": "N1", "kind": "narration", "text": "In Delhi, a hall.", "read_s": 4.0}]
    doc = NR.timing_from_export(_export(lines), lines, session={"id": "s1", "room_tone_dbfs": -74.0})
    assert NR.custody_problems(doc) == []
    assert "wav" not in json.dumps(doc).lower().replace("wav_sha", "")
    assert doc["lines"]["N1"]["sha256"] == SHA and doc["complete"]
    assert NR.placed_span(doc["lines"]["N1"]) == pytest.approx((0.25, 4.42))
    assert NR.timing_problems(doc, lines) == []
    # a text edit after the read makes the take stale; a missing take is named
    assert any("text changed" in p for p in NR.timing_problems(doc, [dict(lines[0], text="Another text.")]))
    assert any("no take" in p for p in NR.timing_problems(doc, lines + [{"id": "N2", "kind": "narration", "text": "x"}]))
    with pytest.raises(NR.NarratorError):
        NR.timing_from_export(_export(lines), [dict(lines[0], text="Changed.")])


# --------------------------------------------------------------------------
# A tiny film: stills, cards, a human narrator known only by timing
# --------------------------------------------------------------------------

def _film(tmp_path, reads=(9.5, 6.0)):
    """Shots S1 (still 0..10), C1 (card 10..14), S2 (still 14..40). The film as it was: N1 at 1.0 (its synthetic take
    5 s, so 4 s of picture before the card), R1 a reading at 16.0 (2 s), N2 at 19.0 (4 s). No WAV is on disk: the
    stand-in lengths are returned. The founder read N1 and N2 for ``reads`` seconds."""
    film = tmp_path / "film"
    (film / "audio").mkdir(parents=True)
    texts = {"N1": "At midnight on the fourteenth of August.", "N2": "Three days earlier, in Karachi."}
    play = {"title": "T", "slug": "t", "cast": {"voices": [dict(NR.HOUSE_NARRATOR)], "speakers": []},
            "parts": [{"id": "p1", "kind": "chapter", "shots": [
                {"id": "S1", "kind": "archive_still", "start_s": 0.0, "dur_s": 10.0, "asset": "a"},
                {"id": "C1", "kind": "card", "start_s": 10.0, "dur_s": 4.0},
                {"id": "S2", "kind": "archive_still", "start_s": 14.0, "dur_s": 26.0, "asset": "b"}],
                "lines": [{"id": "N1", "kind": "narration", "start_s": 1.0, "text": texts["N1"], "read_by": "v-narrator",
                           "wav": "audio/narration/N1.wav"},
                          {"id": "R1", "kind": "testimony", "start_s": 16.0, "text": "We were free.", "read_by": "v-01",
                           "wav": "audio/R1.wav"},
                          {"id": "N2", "kind": "narration", "start_s": 19.0, "text": texts["N2"], "read_by": "v-narrator",
                           "wav": "audio/narration/N2.wav"}],
                "cues": [], "text": []}],
            "music": [{"id": "bed-1", "kind": "music", "start_s": 0.0, "end_s": 20.0}],
            "moments": [{"id": "sil-1", "start_s": 18.0, "end_s": 21.0, "silence": "intended"}],
            "subtitle_source": [{"ref": "N1", "start_s": 1.0, "end_s": 6.0, "en": "null At midnight on the fourteenth of August."},
                                {"ref": "R1", "start_s": 16.0, "end_s": 18.0, "en": "We were free."},
                                {"ref": "N2", "start_s": 19.0, "end_s": 23.0, "en": "Three days earlier, in Karachi."}]}
    (film / "screenplay.json").write_text(json.dumps(play), encoding="utf-8")
    lines = [{"id": k, "kind": "narration", "text": t, "read_s": r} for (k, t), r in zip(texts.items(), reads)]
    doc = NR.timing_from_export(_export(lines), lines, session={"id": "s1", "room_tone_dbfs": -74.0})
    (film / HF.DEFAULT_TIMING).write_text(json.dumps(doc), encoding="utf-8")
    return film, play, {"N1": 5.0, "R1": 2.0, "N2": 4.0}


def test_a_human_narrators_lines_are_measured_from_timing_without_audio(tmp_path):
    film, play, lengths = _film(tmp_path)
    human = HF.human_screenplay(play)
    vl = {v["id"]: v for v in R.voice_lines(human, film, lengths)}
    assert vl["N1"]["dur"] == pytest.approx(9.5 + 0.05 + 0.12)         # the placed span: 50 ms head, 120 ms tail
    assert vl["R1"]["dur"] == 2.0                                      # a stand-in length for a WAV not on this machine
    assert not list(film.rglob("*.wav"))                               # no audio anywhere
    assert R.voice_wav(film, human["parts"][0]["lines"][0]).as_posix().endswith("audio/narration/founder/N1.wav")
    ok, ev = NR.manifest_problems(film, human["parts"][0]["lines"], R.narrator_voice(human))
    assert ok == [] and ev["wavs_checked"] == 0


def test_a_synthetic_take_left_in_place_is_never_credited_as_the_founder(tmp_path):
    film, play, _ = _film(tmp_path)
    human = HF.human_screenplay(play)
    wav = film / "audio/narration/founder/N1.wav"
    wav.parent.mkdir(parents=True)
    wav.write_bytes(b"RIFF not the founder")
    probs, _ = NR.manifest_problems(film, human["parts"][0]["lines"], R.narrator_voice(human))
    assert any("not the founder's take" in p for p in probs)


def test_the_fit_holds_the_picture_before_a_card_with_the_films_own_lead_out(tmp_path):
    film, play, lengths = _film(tmp_path)
    fitted, report = HF.fit(film, lengths=lengths, journal_dir=tmp_path / "j")
    ln = {x["id"]: x for x in fitted["parts"][0]["lines"]}
    sh = {x["id"]: x for x in fitted["parts"][0]["shots"]}
    # the founder's N1 (9.67 s placed) ends at 10.67, past the card at 10.0: S1 holds until N1 has ended plus the
    # film's own 4 s lead-out before that cut, and everything from the card on moves 4.67 s later
    d = 10.67 + 4.0 - 10.0
    assert [(h["black"], h["grown"]) for h in report["holds_before_black"]] == [("C1", "S1")]
    assert sh["S1"]["dur_s"] == pytest.approx(10.0 + d, abs=1e-3) and sh["C1"]["start_s"] == pytest.approx(10.0 + d, abs=1e-3)
    assert ln["N1"]["start_s"] == 1.0                                   # the read is placed where it was; never trimmed
    assert ln["R1"]["start_s"] == pytest.approx(16.0 + d, abs=1e-3)
    assert ln["N2"]["start_s"] == pytest.approx(19.0 + d, abs=1e-3)
    assert report["voice_over_black"]["after_count"] == 0 and report["collisions_after"] == []
    assert report["voice_over_black"]["before"] == []
    assert report["runtime"]["added_s"] == pytest.approx(d, abs=1e-3)
    # the film's top-level music and its moments move with the picture; a bed across the hold plays on into it
    assert fitted["moments"][0]["start_s"] == pytest.approx(18.0 + d, abs=1e-3)
    assert fitted["music"][0]["end_s"] == pytest.approx(20.0 + d, abs=1e-3) and fitted["music"][0]["start_s"] == 0.0
    assert report["score"]["needs_refit"] == ["bed-1"]
    # the original is untouched; the narrator is the founder, credited as such; nothing names audio or a path
    assert play["parts"][0]["lines"][1]["start_s"] == 16.0
    nv = R.narrator_voice(fitted)
    assert nv["engine"] == "human" and nv["credit"] == NR.HUMAN_CREDIT and NR.disclosure_problems(nv) == []
    assert NR.custody_problems({k: v for k, v in fitted.items() if k != "parts"}) == []


def test_the_fit_refuses_a_voice_it_cannot_measure(tmp_path):
    film, _, _ = _film(tmp_path)
    with pytest.raises(HF.FitError, match="no WAV on this machine"):
        HF.fit(film, journal_dir=tmp_path / "j")


def test_captions_are_cut_from_the_founders_words(tmp_path):
    film, play, lengths = _film(tmp_path)
    fitted, report = HF.fit(film, lengths=lengths, journal_dir=tmp_path / "j")
    subs = {c["ref"]: c for c in fitted["subtitle_source"]}
    assert subs["N1"]["en"].startswith("At midnight") and "null" not in subs["N1"]["en"]    # the build defect is gone
    assert subs["N1"]["start_s"] == 1.0
    assert report["captions"]["null_prefix_fixed"] == ["N1"]
    order = sorted(fitted["subtitle_source"], key=lambda c: c["start_s"])
    assert all(a["end_s"] <= b["start_s"] + 1e-9 for a, b in zip(order, order[1:]))           # never overlapping


def test_cut_words_keeps_two_lines_and_seven_seconds():
    toks = ("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
            "seventeen eighteen nineteen twenty, twenty-one twenty-two twenty-three").split()
    words = [{"w": t, "start_s": i * 0.6, "end_s": i * 0.6 + 0.5} for i, t in enumerate(toks)]
    cues = HF.cut_words(toks, words, 100.0, 0.0, words[-1]["end_s"] + 0.12)
    assert len(cues) >= 2 and cues[0]["start_s"] == 100.0
    for c in cues:
        assert c["end_s"] - c["start_s"] <= 7.0 + 1e-9
        assert len(c["en"].split("\n")) <= 2 and all(len(x) <= 42 for x in c["en"].split("\n"))
    assert " ".join(c["en"].replace("\n", " ") for c in cues).split() == toks                 # every word, in order


def test_hold_before_black_keeps_the_films_lead_out(tmp_path):
    film, play, lengths = _film(tmp_path)
    j = J.Journal(film="t", kind="fit", directory=tmp_path / "j", timings=tmp_path / "j" / "t.jsonl")
    # N1 is made to run into the card: 10 s from 1.0 ends at 11.17
    play["parts"][0]["lines"] = [play["parts"][0]["lines"][0]]
    out, holds = R.hold_before_black(play, film, j, lead={"C1": 1.5}, lengths={"N1": 10.17})
    sh = {x["id"]: x for x in out["parts"][0]["shots"]}
    assert holds[0]["grown"] == "S1" and holds[0]["held_s"] == pytest.approx(11.17 + 1.5 - 10.0)
    assert sh["C1"]["start_s"] == pytest.approx(11.17 + 1.5) and sh["S1"]["dur_s"] == pytest.approx(12.67)


# --------------------------------------------------------------------------
# The human chain: session_cleanup wired, -72 dBFS, no profile, no EQ
# --------------------------------------------------------------------------

def _take(noise_dbfs, seconds=3.0, seed=3):
    rng = np.random.default_rng(seed)
    n = int(seconds * R.AUDIO_RATE)
    t = np.arange(n) / R.AUDIO_RATE
    x = rng.standard_normal(n) * 10 ** (noise_dbfs / 20)
    voiced = (t % 1.0) < 0.6                                            # words with pauses between them
    x = x + voiced * 0.2 * np.sin(2 * np.pi * 180 * t) * (1 + 0.3 * np.sin(2 * np.pi * 3 * t))
    return x.astype(np.float32)


def test_the_session_ruling_sets_the_cleanup():
    # founder ruling 2026-12-06: every human read is cleaned, whatever the room measured raw
    assert R.human_session({"session": {"room_tone_dbfs": -74.3}, "lines": {"a": {}}})["cleanup"] == R.HUMAN_CLEANUP
    assert R.human_session({"session": {"room_tone_dbfs": -60.0}, "lines": {"a": {}}})["cleanup"] == R.HUMAN_CLEANUP
    rows = {str(i): ({"rescued": True} if i < 2 else {}) for i in range(10)}
    assert R.human_session({"session": {"room_tone_dbfs": -60.0}, "lines": rows})["rerecord"] is True
    assert R.human_session(None) is None


def test_a_human_take_has_no_profile_and_no_eq_and_is_judged_at_72():
    ln = {"id": "N1", "kind": "narration", "text": "one two three four five six"}
    quiet = R.human_session({"session": {"room_tone_dbfs": -74.0}, "lines": {"N1": {}}})
    y, _, rec = R.process_take(_take(-95), ln, {"warmth": {"db": 3}}, None, human=quiet)
    assert rec["cleaned"]["human"] and rec["profile"] is None and rec["eq"] is None
    assert rec["cleaned"]["path"] == "spectral subtraction"            # no word times: the gate never runs
    assert rec["cleaned"]["gate"] is None
    assert R.human_clean_verdict(rec["cleaned"], rec["level"])["ok"]
    noisy = R.human_session({"session": {"room_tone_dbfs": -55.0}, "lines": {"N1": {}}})
    _, _, rec2 = R.process_take(_take(-40), ln, None, None, human=noisy)
    assert rec2["cleaned"]["path"] == "spectral subtraction"
    v = R.human_clean_verdict(rec2["cleaned"], rec2["level"])
    assert not v["ok"] and any("over -72" in w for w in v["why"])
    # a synthetic narration line still goes through clean_voice and is profiled
    _, _, syn = R.process_take(_take(-95), ln, None, None)
    assert not syn["cleaned"].get("human") and syn["profile"] is not None


def _read(noise_dbfs, words=4, word_s=0.6, gap_s=1.0, seed=5):
    """A read with real pauses: words of word_s with gap_s of room between them, and the word times the hub's
    forced alignment would give."""
    rng = np.random.default_rng(seed)
    step = word_s + gap_s
    n = int(words * step * R.AUDIO_RATE)
    t = np.arange(n) / R.AUDIO_RATE
    x = rng.standard_normal(n) * 10 ** (noise_dbfs / 20)
    voiced = (t % step) < word_s
    x = x + voiced * 0.2 * np.sin(2 * np.pi * 180 * t) * (1 + 0.3 * np.sin(2 * np.pi * 3 * t))
    return x.astype(np.float32), [{"start_s": i * step, "end_s": i * step + word_s} for i in range(words)]


def test_the_pause_gate_acts_only_between_the_founders_words():
    """Founder ruling 2026-12-06: spectral subtraction plus the synthetic lines' pause gate, bounded by the read's own
    word times: every sample inside a word and its guard is the spectral take, bit for bit; the pauses go down; a
    floor the spectral chain alone leaves over -72 as levelled passes once the pauses are gated."""
    ln = {"id": "N1", "kind": "narration", "text": "one two three"}
    sess = R.human_session({"session": {"room_tone_dbfs": -74.0}, "lines": {"N1": {}}})
    x, words = _read(-62)
    y0, r0 = R.clean_human(x, sess)                                  # no words: spectral only
    y1, r1 = R.clean_human(x, dict(sess, words=words))
    assert r1["path"] == R.HUMAN_CLEANUP and r1["gate"]["regions"] >= 2 and r1["gate"]["gated_near_speech_frames"] == 0
    n = int(R.CLEAN_FRAME_S * R.AUDIO_RATE)
    guard = R.human_word_guard(len(x) // n, words)
    inside = np.repeat(guard, n)[: len(x)]
    assert np.array_equal(y0[: len(inside)][inside], y1[: len(inside)][inside])
    assert r1["after"]["floor_dbfs"] < r0["after"]["floor_dbfs"] - 20
    _, _, rec = R.process_take(x, ln, None, None, human=dict(sess, words=words))
    assert R.human_clean_verdict(rec["cleaned"], rec["level"])["ok"]
    assert "words" not in rec["cleaned"]["session"]                   # the record keeps the ruling, not the word list


def test_human_take_carries_the_words_in_the_placed_spans_seconds():
    rec = {"dur_s": 4.0, "extent": {"start_s": 1.0, "end_s": 3.0}, "words": [{"w": "a", "start_s": 1.2, "end_s": 1.5}]}
    plan = {"human_timing": {"lines": {"N1": rec}}, "human_session": R.session_cleanup(-74.0, 1)}
    sess, span = R.human_take(plan, {"id": "N1", "kind": "narration"})
    assert span == (0.95, 3.12) and sess["words"] == [{"start_s": 0.25, "end_s": 0.55}]


def test_a_human_take_is_read_from_its_main_channel_and_its_placed_span(tmp_path):
    import soundfile as sf
    n = R.AUDIO_RATE
    main = np.full(n, 0.5, np.float32)
    safety = np.full(n, 0.05, np.float32)
    f = tmp_path / "t.wav"
    sf.write(str(f), np.stack([main, safety], axis=1), R.AUDIO_RATE, subtype="FLOAT")
    x = R.read_line_audio(f, ({}, (0.25, 0.75)))
    assert len(x) == n // 2 and float(x.mean()) == pytest.approx(0.5)  # never the safety copy mixed in
    assert float(R._read_wav(f).mean()) == pytest.approx(0.275)         # a synthetic take: channels averaged, as before


def test_fit_voices_moves_the_films_top_level_music_and_moments(tmp_path):
    film, play, lengths = _film(tmp_path)
    j = J.Journal(film="t", kind="fit", directory=tmp_path / "j", timings=tmp_path / "j" / "t.jsonl")
    # R1 made 3 s long ends at 19.0: N2 moves to 19.8, inserting 0.8 s at 19.0
    out = R.fit_voices(play, film, j, lengths=dict(lengths, R1=3.0))
    assert out["music"][0]["end_s"] == pytest.approx(20.8)             # a cue across the insertion plays on
    assert out["moments"][0]["end_s"] == pytest.approx(21.8) and out["moments"][0]["start_s"] == 18.0


class _Rec:
    """A journal that keeps its lints and decisions."""

    def __init__(self):
        self.lints, self.decisions = [], []

    def lint(self, rule, passed, **kw):
        self.lints.append(dict(kw, rule=rule, passed=passed))

    def decision(self, stage, what, why, **kw):
        self.decisions.append(dict(kw, what=what, why=why))


def _noisy_human_rec():
    ln = {"id": "N1", "kind": "narration", "text": "one two three four five six"}
    noisy = R.human_session({"session": {"room_tone_dbfs": -55.0}, "lines": {"N1": {}}})
    _, _, rec = R.process_take(_take(-40), ln, None, None, human=noisy)
    assert not R.human_clean_verdict(rec["cleaned"], rec["level"])["ok"]
    return ln, rec


def test_a_founder_waiver_turns_voice_clean_into_a_journaled_warning():
    # founder ruling 2026-12-06 (The Next Village): five lines accepted "good enough for this draft"
    ln, rec = _noisy_human_rec()
    j = _Rec()
    unclean, _ = R.journal_take(j, ln, rec, draft=False)
    assert unclean and [x["severity"] for x in j.lints if x["rule"] == "voice-clean"] == ["block"]
    w = {"by": "founder", "date": "2026-12-06", "ruling": "good enough for this draft"}
    j = _Rec()
    unclean, _ = R.journal_take(j, dict(ln, voice_clean_waiver=w), rec, draft=False)
    vc = [x for x in j.lints if x["rule"] == "voice-clean"]
    assert unclean == [] and len(vc) == 1 and vc[0]["passed"] is False and vc[0]["severity"] == "warn"
    assert vc[0]["evidence"]["waiver"] == w and vc[0]["evidence"]["floor_after_level_dbfs"] is not None
    assert any("waived by the founder" in d["what"] for d in j.decisions)


def test_only_a_well_formed_founder_waiver_waives():
    ln, rec = _noisy_human_rec()
    for bad in ({"by": "cos", "date": "2026-12-06", "ruling": "fine"}, {"by": "founder", "date": "today", "ruling": "x"},
                {"by": "founder", "date": "2026-12-06", "ruling": " "}, "yes"):
        j = _Rec()
        unclean, _ = R.journal_take(j, dict(ln, voice_clean_waiver=bad), rec, draft=False)
        assert unclean, bad
        assert any(x["rule"] == "voice-clean-waiver" and x["severity"] == "block" for x in j.lints)
    assert R.voice_clean_waiver({"id": "x"}) == (None, None)
