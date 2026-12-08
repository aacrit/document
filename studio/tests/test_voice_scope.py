"""GRAMMAR 6.2 refined (founder ruling 2026-12-07): the narrator's timbre never reads a quote, and no voice of the
founder's (his real read or a clone) ever does. voice-scope, both ways, and the readings' credit states (computer,
archival, and converted: the conversion pilot's third state, unused until its blind test passes)."""

from __future__ import annotations

import json
import shutil

import pytest

from conftest import HEIGHT
from studio.engine import journal as J
from studio.engine import render as R
from studio.engine import voicescope as VS


def _play(voices, lines, speakers=None):
    return {"cast": {"voices": voices, "speakers": speakers or [{"id": "sp-1", "name": "A Member", "gender": "m"},
                                                               {"id": "sp-2", "name": "A Member", "gender": "f"}]},
            "parts": [{"id": "ch-1", "lines": lines}]}


NARR = {"id": "v-narrator", "engine": "human", "voice": "founder", "class": "human"}
READER = {"id": "v-01", "engine": "kokoro", "voice": "bm_george"}


def test_a_computer_reader_on_a_quote_and_the_narrator_on_narration_pass():
    play = _play([NARR, READER], [{"id": "N1", "kind": "narration", "read_by": "v-narrator"},
                                  {"id": "T1", "kind": "testimony", "read_by": "v-01", "speaker": "sp-1"},
                                  {"id": "T2", "kind": "testimony", "speaker": "sp-1", "archival_audio": True}])
    assert VS.scope_problems(play) == []


@pytest.mark.parametrize("kind", ["testimony", "reading", "quote", "transcript"])
def test_the_narrators_voice_never_reads_a_quote(kind):
    play = _play([NARR, READER], [{"id": "N1", "kind": "narration", "read_by": "v-narrator"},
                                  {"id": "Q1", "kind": kind, "read_by": "v-narrator", "speaker": "sp-1"}])
    probs = VS.scope_problems(play)
    assert [p["unit"] for p in probs] == ["Q1"] and "never a witness" in probs[0]["problem"]


def test_a_line_marked_quote_is_a_quote_whatever_its_kind():
    play = _play([NARR], [{"id": "N1", "kind": "narration", "read_by": "v-narrator", "quote": True}])
    assert [p["unit"] for p in VS.scope_problems(play)] == ["N1"]


@pytest.mark.parametrize("voice", [
    {"id": "v-founder", "engine": "human", "voice": "founder"},                  # his real read, as a reader
    {"id": "v-02", "engine": "qwen3-tts", "voice": "h07", "class": "clone"},    # the clone
    {"id": "v-voids-voice", "engine": "qwen3-tts", "voice": "h07"},            # Void's voice, named
    {"id": "v-03", "engine": "chatterbox", "voice": "founder-clone-v2"},       # a clone, by its voice name
])
def test_no_voice_of_the_founders_reads_a_quote_even_when_it_does_not_narrate(voice):
    narr = {"id": "v-narrator", "engine": "kokoro", "voice": "af_aoede"}
    play = _play([narr, voice], [{"id": "N1", "kind": "narration", "read_by": "v-narrator"},
                                 {"id": "T1", "kind": "testimony", "read_by": voice["id"], "speaker": "sp-1"}])
    probs = VS.scope_problems(play)
    assert [p["unit"] for p in probs] == ["T1"] and "founder" in probs[0]["problem"]


def test_a_computer_narrator_reading_a_quote_fails_too():
    narr = {"id": "v-n", "engine": "kokoro", "voice": "af_aoede"}
    play = _play([narr, READER], [{"id": "N1", "kind": "narration", "read_by": "v-n"},
                                  {"id": "T1", "kind": "testimony", "read_by": "v-n", "speaker": "sp-1"}])
    assert [p["unit"] for p in VS.scope_problems(play)] == ["T1"]


CONVERTED = {"id": "cv-1", "engine": "rvc", "voice": "british-m-1", "kind": "converted", "performer": "founder",
             "blind_test": {"listeners": 5, "same_as_narrator": 1, "passed": True}}


def test_a_converted_voice_reads_a_mans_words_only_after_its_blind_test():
    ok = _play([NARR, CONVERTED], [{"id": "T1", "kind": "testimony", "read_by": "cv-1", "speaker": "sp-1"}])
    assert VS.scope_problems(ok) == []
    untested = dict(CONVERTED, blind_test=None)
    assert "blind test" in VS.scope_problems(_play([NARR, untested], ok["parts"][0]["lines"]))[0]["problem"]
    heard = dict(CONVERTED, blind_test={"listeners": 5, "same_as_narrator": 2, "passed": True})
    assert "heard the narrator" in VS.scope_problems(_play([NARR, heard], ok["parts"][0]["lines"]))[0]["problem"]
    woman = _play([NARR, CONVERTED], [{"id": "T2", "kind": "testimony", "read_by": "cv-1", "speaker": "sp-2"}])
    assert "man's words only" in VS.scope_problems(woman)[0]["problem"]


def test_the_credit_states():
    assert VS.reading_credit("computer", "Jawaharlal Nehru") == \
        "Read by a computer voice. No recording of Jawaharlal Nehru was used."
    assert VS.reading_credit("computer", "Jawaharlal Nehru", recorded=True) == "Read by a computer voice."
    assert VS.reading_credit("archival", "x") == "original recording"
    conv = VS.reading_credit("converted", "Jawaharlal Nehru")
    assert conv == ("Performed by void's founder in a synthetic voice. No recording of Jawaharlal Nehru was used "
                    "and no likeness was attempted.")
    assert "computer voice" not in conv and "synthetic voice" in conv
    play = _play([NARR, READER, CONVERTED], [{"id": "T1", "kind": "testimony", "read_by": "v-01"},
                                             {"id": "T2", "kind": "testimony", "read_by": "cv-1"},
                                             {"id": "T3", "kind": "testimony", "archival_audio": True}])
    assert VS.read_kinds(play) == {"T1": "computer", "T2": "converted", "T3": "archival"}


def test_build_plan_refuses_the_narrator_reading_a_quote_even_in_a_draft(film, tmp_path):
    dest = tmp_path / "fixture"
    shutil.copytree(film, dest)
    play = json.loads((dest / "screenplay.json").read_text(encoding="utf-8"))
    ln = next(x for p in play["parts"] for x in p.get("lines", []) if x["id"] == "L2")
    assert ln["kind"] == "testimony"
    ln["read_by"] = "v-narrator"
    (dest / "screenplay.json").write_text(json.dumps(play), encoding="utf-8")
    W, H = R.frame_size(HEIGHT)
    with pytest.raises(R.Refused, match="voice-scope"):
        R.build_plan(dest, W=W, H=H, burn_subtitles=False, journal=J.Journal(film="scope"), draft=True)


def test_the_fixture_film_passes_voice_scope(plan):
    assert plan["read_kinds"] == {"L2": "computer"}
