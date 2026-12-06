"""The web packet: sources.json readings carry their length and whose words
they are, --sources-only rewrites sources.json beside an existing master,
and studio/engine/publish.py ties the web encode and the poster to it."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import tone
from studio.engine import publish as P
from studio.engine import render as R
from studio.engine.journal import Journal, sha256_file


def _plan(film: Path, lines: list[dict]) -> dict:
    return {"film": str(film), "title": "T", "slug": "t", "W": 640, "H": 360, "frames": 240, "shots": [], "lines": lines,
            "speakers": {"sp-a": {"name": "A", "side": "india", "gender": "f"}, "sp-b": {"name": "B", "side": "britain", "gender": "m"}},
            "lower_thirds": [], "cues": [], "credits": []}


def test_reading_lengths_come_from_the_wav_and_are_null_without_one(tmp_path):
    tone(tmp_path / "audio" / "R1.wav", 1.5)
    tone(tmp_path / "recordings" / "nehru.wav", 2.25)
    lines = [
        {"id": "R1", "kind": "testimony", "speaker": "sp-a", "start_s": 1.0, "text": "a", "read_by": "v-01"},
        {"id": "R2", "kind": "testimony", "speaker": "sp-b", "start_s": 4.0, "text": "b", "read_by": "v-02"},
        {"id": "R3", "kind": "testimony", "speaker": "sp-b", "start_s": 6.0, "text": "c", "archival_audio": True,
         "wav": "recordings/nehru.wav"},
        {"id": "N1", "kind": "narration", "start_s": 0.0, "text": "n"},
    ]
    doc = R.sources_doc(_plan(tmp_path, lines), Journal(film="dur"), {})
    by = {r["id"]: r for r in doc["readings"]}
    assert set(by) == {"R1", "R2", "R3"}
    assert by["R1"]["dur_s"] == pytest.approx(1.5, abs=0.01) and by["R1"]["gender"] == "f"
    assert by["R2"]["dur_s"] is None and by["R2"]["gender"] == "m"          # no WAV: no length is claimed
    assert by["R3"]["dur_s"] == pytest.approx(2.25, abs=0.01)                # an archival recording: its own file's length
    assert by["R3"]["credit"] == "original recording"


def _copy_render(rendered: dict, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("master.mp4", "sources.json"):
        shutil.copy(Path(rendered["out"]) / name, dest / name)
    return dest


def test_a_full_render_records_the_master_hash(rendered):
    doc = json.loads((Path(rendered["out"]) / "sources.json").read_text(encoding="utf-8"))
    assert doc["master_sha256"] == sha256_file(Path(rendered["out"]) / "master.mp4")


def test_sources_only_rewrites_sources_json_without_rendering(film, rendered, tmp_path):
    out = _copy_render(rendered, tmp_path / "out")
    before = json.loads((out / "sources.json").read_text(encoding="utf-8"))
    r = R.sources_only(film, out)
    after = json.loads((out / "sources.json").read_text(encoding="utf-8"))
    assert after["master_sha256"] == sha256_file(out / "master.mp4") == r["master_sha256"]
    for key in ("shots", "marks", "share", "lower_thirds", "duration_s", "frames", "loudness"):
        assert after[key] == before[key], key
    assert [x["id"] for x in after["readings"]] == [x["id"] for x in before["readings"]]
    assert after["readings"][0]["dur_s"] == pytest.approx(1.2, abs=0.01)
    assert not (out / "segments").exists() and not (out / "work").exists()


def test_sources_only_refuses_without_a_master_or_with_a_stale_one(film, rendered, tmp_path):
    with pytest.raises(R.Refused, match="no master.mp4"):
        R.sources_only(film, tmp_path / "empty")
    out = _copy_render(rendered, tmp_path / "stale")
    short = tmp_path / "short.mp4"
    subprocess.run([R.ffmpeg(), "-v", "error", "-y", "-i", str(out / "master.mp4"), "-t", "2", "-c", "copy", str(short)], check=True)
    shutil.copy(short, out / "master.mp4")
    # the copied record's master_sha256 is the full master's, not this short one's: without --draft nothing says how
    # this master was rendered, so it is refused (review of #103); with --draft the frame count refuses it as stale
    with pytest.raises(R.Refused, match="another master"):
        R.sources_only(film, out)
    with pytest.raises(R.Refused, match="stale"):
        R.sources_only(film, out, draft=True)


def test_sources_only_refuses_a_description_it_cannot_publish_before_writing_either_file(film, rendered, tmp_path,
                                                                                          monkeypatch):
    from studio.engine import description as DSC
    out = _copy_render(rendered, tmp_path / "unpublishable")
    before = (out / "sources.json").read_bytes()
    monkeypatch.setattr(DSC, "release_problem", lambda doc, film: "fixture is not in films.json")
    with pytest.raises(R.Refused, match="description: fixture is not in films.json"):
        R.sources_only(film, out)
    assert (out / "sources.json").read_bytes() == before and not (out / "description.txt").exists()


def test_public_loudness_makes_every_absolute_path_relative_to_the_render_folder(tmp_path):
    # Market Street's live sources.json printed the limiter's file as a D: path (2026-11): sources.json is public
    run = tmp_path / "render"
    limited = run / "work" / "mix-norm-limited.wav"
    loud = {"normalised": True, "gain_db": 1.2,
            "limiter": {"file": str(limited), "ceiling_dbtp": -2.0},
            "steps": [{"what": "true-peak limiter", "why": "peaks", "evidence": {"file": str(limited)}}],
            "elsewhere": "D:\\document-media\\other-render\\work\\mix-norm-limited.wav"}
    pub = R.public_loudness(loud, run)
    assert pub["limiter"]["file"] == "work/mix-norm-limited.wav"
    assert pub["steps"][0]["evidence"]["file"] == "work/mix-norm-limited.wav"
    assert pub["elsewhere"] == "work/mix-norm-limited.wav"          # outside the render folder: its folder and name
    assert pub["gain_db"] == 1.2 and pub["steps"][0]["why"] == "peaks"
    assert loud["limiter"]["file"] == str(limited)                   # a copy: the journal keeps the real path


def test_sources_only_cleans_a_drive_path_an_earlier_render_wrote_into_loudness(film, rendered, tmp_path):
    out = _copy_render(rendered, tmp_path / "out")
    doc = json.loads((out / "sources.json").read_text(encoding="utf-8"))
    limited = str(out / "work" / "mix-norm-limited.wav")
    doc["loudness"] = dict(doc.get("loudness") or {}, limiter={"file": limited},
                           steps=[{"what": "limiter", "evidence": {"file": limited}}])
    (out / "sources.json").write_text(json.dumps(doc), encoding="utf-8")
    R.sources_only(film, out)
    after = json.loads((out / "sources.json").read_text(encoding="utf-8"))
    assert after["loudness"]["limiter"]["file"] == "work/mix-norm-limited.wav"
    assert after["loudness"]["steps"][0]["evidence"]["file"] == "work/mix-norm-limited.wav"
    assert str(tmp_path) not in json.dumps(after["loudness"])


def test_a_full_render_writes_no_absolute_path_into_loudness(rendered):
    doc = json.loads((Path(rendered["out"]) / "sources.json").read_text(encoding="utf-8"))

    def strings(v):
        if isinstance(v, dict):
            for x in v.values():
                yield from strings(x)
        elif isinstance(v, list):
            for x in v:
                yield from strings(x)
        elif isinstance(v, str):
            yield v

    for s in strings(doc.get("loudness")):
        assert not R._ABS_PATH.match(s), s


def _crowded_doc(n=40, slug="fixture"):
    return {"slug": slug, "title": "F", "readings": [], "shots": [
        {"id": f"S{i}", "ledger_id": f"CB-{i}", "mark": {"class": "ARCHIVE"}, "title": "y" * 200, "licence": "CC BY 2.0",
         "creator": f"P{i}", "item_url": f"https://c.org/{i}"} for i in range(n)]}


def test_the_pre_flight_reads_the_description_from_the_plans_own_sources_data_and_never_refuses(monkeypatch):
    crowded = _crowded_doc()
    monkeypatch.setattr(R, "sources_doc", lambda plan, journal, extra: crowded)
    fit = R.description_fit({}, Journal(film="pre"))                           # a report, never a Refused
    assert fit["fits"] is False and fit["external_publish_ready"] is False
    assert "CB-39 (" + "y" * 200 + ")" in fit["omitted"] and fit["chars"] <= fit["max_chars"]
    assert fit["problems"] and "before 4.0" in fit["problems"][0]
    monkeypatch.setattr(R, "sources_doc", lambda plan, journal, extra: dict(crowded, shots=crowded["shots"][:2]))
    fit = R.description_fit({}, Journal(film="pre"))
    assert fit["fits"] is True and fit["omitted"] == []


def test_published_notes_are_a_list_and_a_string_notes_is_refused():
    still = {"id": "S-102", "notes": "Crop above the caption bar (the caption is the filmstrip maker's, c. 1950)."}
    assert R.public_notes(still) == []                                       # never 75 one-letter notes
    assert R.public_notes({"notes": ["Streets after 2001 are not drawn.", "  ", 3]}) == ["Streets after 2001 are not drawn."]
    assert R.public_notes({}) == [] and R.public_notes(None) == []
    assert "work_notes" in R.notes_problem(still)                            # refused on every item, with the fix
    assert R.notes_problem({"notes": ["ok", 3]}) and R.notes_problem({"notes": {"a": 1}})
    assert R.notes_problem({"notes": ["A sentence."]}) is None
    assert R.notes_problem({"notes": None}) is None and R.notes_problem({"work_notes": "HOLD only."}) is None


def test_work_notes_are_never_published_in_sources_json(plan):
    secret = "WORK NOTE: crop above the caption, never under a recovery line"
    shots = [dict(s, _item=dict(s["_item"], work_notes=secret)) if s.get("_item") else s for s in plan["shots"]]
    assert any(s.get("_item") for s in shots)
    doc = R.sources_doc(dict(plan, shots=shots), Journal(film="work-notes"), {})
    text = json.dumps(doc, default=str)
    assert secret not in text and "work_notes" not in text
    from studio.engine import description as DSC
    assert secret not in DSC.description_text(doc, None)


def test_a_string_notes_refuses_the_plan(film, tmp_path):
    led = json.loads((Path(film) / "stills-ledger.json").read_text(encoding="utf-8"))
    copy = tmp_path / "film"
    shutil.copytree(film, copy)
    for item in led["items"]:                                                  # whichever the film cites
        item["notes"] = "HOLD only, no deep push."
    (copy / "stills-ledger.json").write_text(json.dumps(led), encoding="utf-8")
    j = Journal(film="notes", out_dir=tmp_path / "j")
    with pytest.raises(R.Refused, match="ledger-notes"):
        R.build_plan(copy, W=640, H=360, burn_subtitles=False, journal=j)


def test_the_plan_lints_ledger_notes_before_any_frame():
    src = Path(R.__file__).read_text(encoding="utf-8")
    at = src.index('lint("ledger-notes"')
    assert src.index("def build_plan(") < at < src.index("def render(")
    assert '"notes": public_notes(it)' in src                                # sources_doc reads only the list


def test_the_pre_flight_lint_is_a_warning_in_the_render():
    src = Path(R.__file__).read_text(encoding="utf-8")
    at = src.index('journal.lint("description-fits"')
    call = src[at:src.index(")", src.index("evidence=", at))]
    assert 'severity="warn"' in call and "advisory" not in call
    assert 'raise Refused(f"description (pre-flight)' not in src              # the render never refuses on it


def test_sources_only_writes_an_overflowing_description_and_its_sidecar_without_refusing(film, rendered, tmp_path,
                                                                                          monkeypatch):
    out = _copy_render(rendered, tmp_path / "overflow")
    crowded = _crowded_doc(slug="partition-of-india")                           # listed in films.json: its page is served
    real = R.sources_doc
    monkeypatch.setattr(R, "sources_doc", lambda plan, journal, extra: dict(real(plan, journal, extra), **crowded))
    j = Journal(film="overflow", out_dir=out)
    R.sources_only(film, out, journal=j)
    text = (out / "description.txt").read_text(encoding="utf-8")
    assert "This description is incomplete" in text
    side = json.loads((out / "description.attribution.json").read_text(encoding="utf-8"))
    assert side["external_publish_ready"] is False and side["omitted"]
    ev = [json.loads(x) for x in j.path.read_text(encoding="utf-8").splitlines()]
    ext = [e for e in ev if e.get("rule") == "description-external"]
    assert ext and ext[0]["status"] == "fail" and ext[0]["severity"] == "warn"


def test_cli_sources_only(film, rendered, tmp_path):
    out = _copy_render(rendered, tmp_path / "cli")
    assert R.main([str(film), "--out", str(out), "--sources-only"]) == 0
    assert json.loads((out / "sources.json").read_text(encoding="utf-8"))["master_sha256"]


def _ledger(tmp_path: Path) -> Path:
    p = tmp_path / "stills-ledger.json"
    p.write_text(json.dumps({"items": [
        {"id": "S-020", "title": "Indian Independence Day at the Red Fort", "date": "1947", "creator": "Unknown authorUnknown author",
         "archive": "Wikimedia Commons", "item_url": "https://commons.wikimedia.org/wiki/File:Indian_Independence_Day_at_the_Red_Fort.jpg",
         "licence": "Public domain", "seen": "A crowd before the Red Fort.", "shows_violence_or_bodies": False},
        {"id": "S-099", "title": "x", "licence": "Public domain", "shows_violence_or_bodies": True},
        {"id": "S-100", "title": "y", "licence": "Public domain", "shows_bodies": True, "shows_violence_or_bodies": False},
        {"id": "S-101", "title": "z", "licence": "Public domain"},
        {"id": "S-102", "title": "w", "licence": "Public domain", "shows_bodies": False},
    ]}), encoding="utf-8")
    return p


def test_publish_ties_the_web_encode_and_the_poster_to_sources_json(film, rendered, tmp_path):
    out = _copy_render(rendered, tmp_path / "render")
    R.sources_only(film, out)
    poster = tmp_path / "poster.jpg"
    poster.write_bytes(b"\xff\xd8not really a jpeg")
    (out / "screenplay.fitted.json").write_text((Path(film) / "screenplay.json").read_text(encoding="utf-8"), encoding="utf-8")
    r = P.packet(out, film=out / "master.mp4", poster=poster, poster_id="S-020", stills_ledger=_ledger(tmp_path), out=tmp_path / "packet")
    doc = json.loads((tmp_path / "packet" / "sources.json").read_text(encoding="utf-8"))
    assert doc["web"]["film_sha256"] == sha256_file(out / "master.mp4")
    data = (out / "master.mp4").read_bytes()
    import hashlib
    assert doc["web"]["film_sha256_size"] == len(data)
    assert doc["web"]["film_sha256_head"] == hashlib.sha256(data[: P.EDGE_BYTES]).hexdigest()
    assert doc["web"]["film_sha256_tail"] == hashlib.sha256(data[-P.EDGE_BYTES:]).hexdigest()
    assert abs(doc["web"]["film_duration_s"] - doc["duration_s"]) <= 1 / 24
    assert doc["poster"] == r["poster"]
    assert doc["poster"]["ledger_id"] == "S-020" and doc["poster"]["sha256"] == sha256_file(poster)
    assert doc["poster"]["creator"] == "Unknown author" and doc["poster"]["licence"] == "Public domain"
    assert (tmp_path / "packet" / "captions-en.vtt").read_text(encoding="utf-8").startswith("WEBVTT")
    assert "trailer" not in doc and r["trailer"] is None          # no --trailer: no trailer declared, the site shows none
    # With a trailer, sources.json declares its bytes (the contract checks them only when declared).
    r2 = P.packet(out, film=out / "master.mp4", poster=poster, poster_id="S-020", stills_ledger=_ledger(tmp_path),
                  out=tmp_path / "packet2", trailer=out / "master.mp4")
    doc2 = json.loads((tmp_path / "packet2" / "sources.json").read_text(encoding="utf-8"))
    assert doc2["trailer"] == r2["trailer"]
    assert doc2["trailer"]["file"] == "trailer.mp4" and doc2["trailer"]["sha256"] == sha256_file(out / "master.mp4")
    assert doc2["trailer"]["sha256_size"] == len(data) and doc2["trailer"]["duration_s"] > 0


def test_publish_refuses_a_mismatched_encode_an_unhashed_render_and_a_violent_poster(film, rendered, tmp_path):
    out = _copy_render(rendered, tmp_path / "render")
    poster = tmp_path / "poster.jpg"
    poster.write_bytes(b"x")
    ledger = _ledger(tmp_path)
    doc = json.loads((out / "sources.json").read_text(encoding="utf-8"))
    doc.pop("master_sha256", None)                  # a render from before the engine recorded it
    (out / "sources.json").write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(R.Refused, match="master_sha256"):
        P.packet(out, film=out / "master.mp4", poster=poster, poster_id="S-020", stills_ledger=ledger, out=tmp_path / "p0")
    R.sources_only(film, out)
    short = tmp_path / "short.mp4"
    subprocess.run([R.ffmpeg(), "-v", "error", "-y", "-i", str(out / "master.mp4"), "-t", "2", "-c", "copy", str(short)], check=True)
    with pytest.raises(R.Refused, match="more than one frame apart"):
        P.packet(out, film=short, poster=poster, poster_id="S-020", stills_ledger=ledger, out=tmp_path / "p1")
    with pytest.raises(R.Refused, match="never a poster"):
        P.packet(out, film=out / "master.mp4", poster=poster, poster_id="S-099", stills_ledger=ledger, out=tmp_path / "p2")
    # shows_bodies is the ledger's field and wins over the older one; a still with neither field is refused.
    with pytest.raises(R.Refused, match="shows_bodies: True"):
        P.packet(out, film=out / "master.mp4", poster=poster, poster_id="S-100", stills_ledger=ledger, out=tmp_path / "p4")
    with pytest.raises(R.Refused, match="shows_bodies: None"):
        P.packet(out, film=out / "master.mp4", poster=poster, poster_id="S-101", stills_ledger=ledger, out=tmp_path / "p5")
    assert P.poster_record(ledger, "S-102", poster)["ledger_id"] == "S-102"
    with pytest.raises(R.Refused, match="not in"):
        P.packet(out, film=out / "master.mp4", poster=poster, poster_id="S-404", stills_ledger=ledger, out=tmp_path / "p3")
    # No master beside sources.json: refused.
    (out / "master.mp4").rename(out / "moved.mp4")
    with pytest.raises(R.Refused, match="no master.mp4"):
        P.packet(out, film=out / "moved.mp4", poster=poster, poster_id="S-020", stills_ledger=ledger, out=tmp_path / "p6")


def test_the_narration_and_the_narrators_credit_are_recorded_for_the_site(tmp_path):
    lines = [
        {"id": "N1", "kind": "narration", "start_s": 0.5, "text": "In the summer of 1947.", "read_by": "v-narrator"},
        {"id": "R1", "kind": "testimony", "speaker": "sp-a", "start_s": 4.0, "text": "a", "read_by": "v-01"},
        {"id": "N2", "kind": "narration", "start_s": 9.0, "text": ""},
    ]
    plan = {**_plan(tmp_path, lines), "narrator_voice": {"id": "v-narrator", "engine": "orpheus", "voice": "tara",
                                                         "credit": "Narrated by a computer voice"}}
    doc = R.sources_doc(plan, Journal(film="narr"), {})
    assert doc["narration"] == [{"id": "N1", "start_s": 0.5, "text": "In the summer of 1947."}]   # an empty line is not a word spoken
    assert doc["narrator"] == {"credit": "Narrated by a computer voice", "engine": "orpheus", "voice": "tara",
                               "class": "computer"}
    no_narr = R.sources_doc(_plan(tmp_path, lines[1:2]), Journal(film="none"), {})
    assert no_narr["narration"] == [] and no_narr["narrator"] is None                            # no narration: no narrator credited


# ---- the poster's crop (Market Street, 2026-11-02: --poster-crop 3200x1800+100+120) ----------------------------------

def test_a_poster_crop_is_parsed_and_must_be_16_by_9():
    assert P.parse_crop("3200x1800+100+120") == {"w": 3200, "h": 1800, "x": 100, "y": 120}
    assert P.parse_crop("1918x1080+0+0")["w"] == 1918              # 0.1% off 16:9: within 1%
    for bad in ("3200x1800", "3200x1800+100", "3200x1800-1+0", "0x0+0+0", "3200 x 1800+1+1", "a", "",
                "1800x1800+0+0",                                    # square
                "1940x1080+0+0",                                    # 1940/1080 is 1.04% off 16:9
                '"><img src=x onerror=alert(1)>'):
        with pytest.raises(R.Refused, match="poster crop"):
            P.parse_crop(bad)


def test_the_poster_record_states_its_crop_and_keeps_the_ledger_description(tmp_path):
    poster = tmp_path / "poster.jpg"
    poster.write_bytes(b"x")
    rec = P.poster_record(_ledger(tmp_path), "S-020", poster, crop=P.parse_crop("3200x1800+100+120"))
    assert rec["crop"] == {"w": 3200, "h": 1800, "x": 100, "y": 120, "aspect": "16:9"}
    assert rec["description"] == "A crowd before the Red Fort."   # the alt text: the crop lives in `crop` only
    plain = P.poster_record(_ledger(tmp_path), "S-020", poster)
    assert "crop" not in plain and plain["description"] == "A crowd before the Red Fort."
    # a still the ledger does not describe gets no description made of the crop alone (its alt text is then its title)
    assert P.poster_record(_ledger(tmp_path), "S-102", poster, crop=P.parse_crop("1920x1080+0+0"))["description"] is None


def test_the_cli_passes_the_crop_to_the_packet_and_refuses_a_bad_one(monkeypatch, tmp_path, capsys):
    seen = {}

    def fake(render_dir, **k):
        seen.update(k)
        return {"sources": "s", "captions": "c", "web": {"film_sha256": "a", "film_duration_s": 1}, "poster": {"sha256": "b"},
                "trailer": None}

    monkeypatch.setattr(P, "packet", fake)
    base = [str(tmp_path), "--film", "f.mp4", "--poster", "p.jpg", "--poster-id", "S-020", "--stills-ledger", "l.json",
            "--out", str(tmp_path / "o")]
    assert P.main(base + ["--poster-crop", "3200x1800+100+120"]) == 0
    assert seen["poster_crop"] == {"w": 3200, "h": 1800, "x": 100, "y": 120}
    assert P.main(base) == 0 and seen["poster_crop"] is None
    assert P.main(base + ["--poster-crop", "1800x1800+0+0"]) == 2
    assert "poster crop" in capsys.readouterr().err


def test_sources_only_plans_as_its_master_was_rendered(film, rendered, tmp_path, monkeypatch):
    """Ruling 19 (2026-11-07): --sources-only re-plans with the master's own draft-ness (its run's journal, run.start
    settings), unless told: a draft master's sources are not refused by final-only checks, a final's are."""
    out = _copy_render(rendered, tmp_path / "out")
    seen = []
    real = R.build_plan

    def spy(*a, **k):
        seen.append(k.get("draft"))
        return real(*a, **k)
    monkeypatch.setattr(R, "build_plan", spy)
    recorded = R.master_was_draft(out)
    assert recorded is False                         # the fixture's master is a final render, read from its file
    R.sources_only(film, out)
    monkeypatch.setattr(R, "master_was_draft", lambda o, **kw: True)
    R.sources_only(film, out)                         # a master recorded as a draft plans as one
    monkeypatch.setattr(R, "master_was_draft", lambda o, **kw: None)
    R.sources_only(film, out, draft=True)             # unreadable: --draft fills in
    with pytest.raises(R.Refused, match="cannot tell whether this master was rendered with --draft"):
        R.sources_only(film, out)                     # unreadable and no flag: never assumed final (review of #103)
    assert seen == [False, True, True]


def test_sources_only_draft_never_turns_a_final_master_into_a_draft(film, rendered, tmp_path):
    """Review of PR #96: --draft once overwrote a final master's sources.json with draft: true (the override written,
    not the master's value), letting a final skip the final-only checks for good. The master's recorded value wins:
    --draft on a master recorded final is refused, naming the fix, and the file still says final."""
    out = _copy_render(rendered, tmp_path / "out")
    assert R.master_was_draft(out) is False
    with pytest.raises(R.Refused, match="--draft on a final master"):
        R.sources_only(film, out, draft=True)
    assert json.loads((out / "sources.json").read_text(encoding="utf-8"))["draft"] is False
    R.sources_only(film, out)
    assert json.loads((out / "sources.json").read_text(encoding="utf-8"))["draft"] is False


def test_sources_only_on_a_draft_master_stays_a_draft_however_often_it_runs(film, rendered, tmp_path):
    """Review of PR #96: a --sources-only rewrite stamps its own run (which has no run.start) into sources.json, so a
    second rewrite once lost the master's draft-ness and planned it as a final. The master's run and its draft-ness are
    carried forward: two plain calls on a draft master (no flag, no patch) both plan as a draft and pass."""
    from studio.engine.journal import journal_dir
    out = _copy_render(rendered, tmp_path / "out")
    doc = json.loads((out / "sources.json").read_text(encoding="utf-8"))
    # the master as a draft render left it: its own run, whose journal says draft (a file written before the fix
    # carries only "run")
    run = "r-20261107-draft-master"
    for k in ("draft", "master_run"):
        doc.pop(k, None)
    doc["run"] = run
    (out / "sources.json").write_text(json.dumps(doc), encoding="utf-8")
    journal_dir().mkdir(parents=True, exist_ok=True)
    (journal_dir() / f"{run}.jsonl").write_text(json.dumps({"kind": "stage", "lens": "run.start", "status": "start",
                                                            "settings": {"draft": True}}) + "\n", encoding="utf-8")
    assert R.master_was_draft(out) is True
    for _ in range(2):
        R.sources_only(film, out)
        after = json.loads((out / "sources.json").read_text(encoding="utf-8"))
        assert after["draft"] is True and after["master_run"] == run and after["run"] != run
        assert R.master_was_draft(out) is True
