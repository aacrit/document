"""GRAMMAR 6.2 refined, casting (founder ruling 2026-12-07): every reading line has its person's one registry voice,
of the person's gender, never shared within a film; the end credits' Voices list, Burns-style."""

from __future__ import annotations

import pytest

from studio.engine import casting as CA


def _reg(**people):
    return {"people": people}


def _person(name, gender, films, vid, presents=None, **kw):
    return {"name": name, "gender": gender, "films": films,
            "voice": {"id": vid, "engine": "qwen3-tts", "presents": presents or gender}, **kw}


def _play(lines, speakers=None, slug="film-a"):
    return {"slug": slug,
            "cast": {"speakers": speakers or [{"id": "sp-1", "name": "Renuka Ray", "gender": "f"},
                                              {"id": "sp-2", "name": "K. C. Neogy", "gender": "m"}]},
            "parts": [{"id": "ch-1", "lines": lines}]}


REG = _reg(ray=_person("Renuka Ray", "f", {"film-a": "sp-1"}, "q-ray"),
           neogy=_person("K. C. Neogy", "m", {"film-a": "sp-2"}, "q-neogy"))
LINES = [{"id": "T1", "kind": "testimony", "speaker": "sp-1", "read_by": "v-01"},
         {"id": "T2", "kind": "testimony", "speaker": "sp-2", "read_by": "v-02"},
         {"id": "T3", "kind": "testimony", "speaker": "sp-1", "read_by": "v-01"}]


def test_a_cast_film_passes():
    assert CA.applies(_play(LINES), REG)
    assert CA.problems(_play(LINES), REG) == []


def test_a_film_the_registry_does_not_cast_is_not_judged():
    assert not CA.applies(_play(LINES, slug="other"), REG)
    assert CA.problems(_play(LINES, slug="other"), REG) == []


def test_every_reading_line_has_a_registry_voice():
    lines = LINES + [{"id": "T4", "kind": "testimony", "speaker": "sp-9", "read_by": "v-09"}]
    probs = CA.problems(_play(lines), REG)
    assert [p["unit"] for p in probs] == ["T4"] and "no registry voice" in probs[0]["problem"]


def test_archival_audio_plays_as_itself_and_needs_no_voice():
    lines = LINES + [{"id": "A1", "kind": "testimony", "speaker": "sp-9", "archival_audio": True, "clip": "C1"}]
    assert CA.problems(_play(lines), REG) == []


def test_a_womans_words_are_never_read_by_a_mans_voice():
    reg = _reg(ray=_person("Renuka Ray", "f", {"film-a": "sp-1"}, "q-ray", presents="m"),
               neogy=REG["people"]["neogy"])
    probs = CA.problems(_play(LINES), reg)
    assert {p["unit"] for p in probs} == {"T1", "T3"} and all("woman's voice" in p["problem"] for p in probs)


def test_the_registry_gender_must_be_the_casts():
    reg = _reg(ray=_person("Renuka Ray", "m", {"film-a": "sp-1"}, "q-ray"), neogy=REG["people"]["neogy"])
    assert any("not the cast's" in p["problem"] for p in CA.problems(_play(LINES), reg))


def test_one_voice_belongs_to_one_person():
    reg = _reg(ray=_person("Renuka Ray", "f", {"film-a": "sp-1"}, "q-shared"),
               neogy=_person("K. C. Neogy", "m", {"film-x": "sp-2"}, "q-shared"))
    probs = CA.problems(_play(LINES[:1]), reg)
    assert any(p["unit"] == "registry" and "one voice belongs to one person" in p["problem"] for p in probs)


def test_one_synthetic_reference_belongs_to_one_person_across_films():
    a = _person("Renuka Ray", "f", {"film-a": "sp-1"}, "q-ray")
    b = _person("K. C. Neogy", "m", {"film-x": "sp-2"}, "q-neogy")
    a["voice"]["reference_sha256"] = b["voice"]["reference_sha256"] = "abc123"
    probs = CA.problems(_play(LINES[:1]), _reg(ray=a, neogy=b))
    assert any(p["unit"] == "registry" and "reference abc123" in p["problem"] for p in probs)


def test_a_voice_ruled_for_recast_reads_nothing():
    reg = _reg(ray=_person("Renuka Ray", "f", {"film-a": "sp-1"}, "q-ray"), neogy=REG["people"]["neogy"])
    reg["people"]["ray"]["voice"]["status"] = "recast-pending"
    probs = CA.problems(_play(LINES), reg)
    assert {p["unit"] for p in probs} == {"T1", "T3"} and all("recast" in p["problem"] for p in probs)


def test_a_speaker_keeps_one_read_by_in_a_film():
    lines = LINES + [{"id": "T5", "kind": "testimony", "speaker": "sp-1", "read_by": "v-07"}]
    probs = CA.problems(_play(lines), REG)
    assert [p["unit"] for p in probs] == ["T5"] and "one voice per person" in probs[0]["problem"]


def test_the_voices_credit_names_each_person_once_burns_style():
    assert CA.voices_credit(_play(LINES), REG) == [
        "Renuka Ray  AI voice; no recording of Renuka Ray was used.",
        "K. C. Neogy  AI voice; no recording of K. C. Neogy was used."]


def test_a_speaker_whose_own_recording_plays_is_never_credited_no_recording():
    lines = LINES + [{"id": "A1", "kind": "testimony", "speaker": "sp-2", "archival_audio": True, "clip": "C1"}]
    credit = CA.voices_credit(_play(lines), REG)
    assert credit[1] == "K. C. Neogy  AI voice. The recording listed under Recordings is K. C. Neogy's own."
    assert "no recording of K. C. Neogy" not in " ".join(credit)


def test_an_unnamed_speaker_is_credited_ai_voice_only():
    reg = _reg(ray=REG["people"]["ray"], neogy=_person("An Honourable Member", "m", {"film-a": "sp-2"}, "q-m", unnamed=True))
    assert CA.voices_credit(_play(LINES), reg)[1].endswith("  AI voice.")


def test_the_house_registry_is_one_voice_per_person_and_gendered():
    reg = CA.load()
    people = reg.get("people") or {}
    ids = [p["voice"]["id"] for p in people.values()]
    assert len(ids) == len(set(ids)), "a voice is cast for two people"
    refs = [p["voice"]["reference_sha256"] for p in people.values()
            if p["voice"].get("reference_sha256") and p["voice"].get("status") != "recast-pending"]
    assert len(refs) == len(set(refs)), "a synthetic reference carries two people"
    for key, p in people.items():
        assert p["gender"] in CA.GENDERS, key
        assert p["voice"]["presents"] == p["gender"], key
        assert p["voice"]["engine"] and p["voice"].get("licence") in ("Apache-2.0", "MIT", "BSD", "CC-BY-4.0"), key
        assert p["voice"].get("reference_audio") in (None, "synthetic"), f"{key}: no real person's audio is ever a reference"
    for slug in {f for p in people.values() for f in p["films"]}:
        cast = [p["voice"]["id"] for p in people.values() if slug in p["films"]]
        assert len(cast) == len(set(cast)), slug
