"""Surgical first, for sound (CoS 2026-12-12): a route run whose sound inputs are unchanged reuses its stems and skips
the sound stage; a route written before the cache can be adopted only when its stems fit the plan exactly."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from studio.engine import journal as J
from studio.engine import render as R
from studio.engine import soundcache as SC
from conftest import HEIGHT, WORKERS


def _plan():
    return {"lines": [{"id": "N:1", "kind": "narration", "text": "x", "start_s": 1.0}], "cues": [], "frames": 240,
            "fps": 24.0, "fps_rate": "24", "duration_s": 10.0,
            "shots": [{"id": "S1", "kind": "archive_still", "f0": 0, "f1": 240, "_cam": {"z": 1.0}, "focus": [0.5, 0.5]}]}


def test_the_key_moves_with_the_sound_and_never_with_the_picture(tmp_path):
    (tmp_path / "audio").mkdir()
    wav = tmp_path / "audio" / "N_1.wav"
    wav.write_bytes(b"RIFF0000")
    k0 = SC.sound_key(_plan(), tmp_path)
    pic = _plan()
    pic["shots"][0].update(_cam={"z": 1.4}, focus=[0.2, 0.8], lower_third="x")
    pic["footers"] = [{"id": "T1.footer1"}]
    assert SC.sound_key(pic, tmp_path) == k0                       # camera, text, footer: picture only
    moved = _plan()
    moved["lines"][0]["start_s"] = 1.5
    assert SC.sound_key(moved, tmp_path) != k0                     # a line moved
    cut = _plan()
    cut["shots"][0]["f1"] = 230
    assert SC.sound_key(cut, tmp_path) != k0                       # timing
    wav.write_bytes(b"RIFF00000000")
    assert SC.sound_key(_plan(), tmp_path) != k0                   # a new take


@pytest.fixture(scope="module")
def route(film_safe, tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("sound-route")
    R.render(film_safe, out, height=HEIGHT, workers=WORKERS, min_free_gb=1, write_layers=True, write_stems=True,
             no_master=True)
    return out


def _decisions(run_dir: Path) -> list[str]:
    jp = sorted(J.journal_dir().glob("*.jsonl"), key=lambda p: p.stat().st_mtime)[-1]
    return [json.loads(l).get("what", "") for l in jp.read_text(encoding="utf-8").splitlines()
            if json.loads(l).get("kind") == "decision"]


def test_a_route_run_again_with_the_same_sound_reuses_its_stems(route, film_safe):
    assert (route / "stems" / SC.SOUND_CACHE).is_file()
    before = {p.name: p.stat().st_mtime_ns for p in (route / "stems").rglob("*.wav")}
    mix_t = (route / "work" / "mix.wav").stat().st_mtime_ns
    s = R.render(film_safe, route, height=HEIGHT, workers=WORKERS, min_free_gb=1, write_layers=True, write_stems=True,
                 no_master=True)
    assert {p.name: p.stat().st_mtime_ns for p in (route / "stems").rglob("*.wav")} == before   # untouched
    assert (route / "work" / "mix.wav").stat().st_mtime_ns == mix_t                            # no mix
    assert any(d.startswith("SURGICAL: the sound is reused") for d in _decisions(route))
    assert s["loudness"]["output_i"] == pytest.approx(json.loads(
        (route / "stems" / SC.SOUND_CACHE).read_text(encoding="utf-8"))["loud"]["output_i"])


def test_a_route_without_a_cache_is_adopted_only_when_its_stems_fit_the_plan(route, film_safe, tmp_path):
    r2 = tmp_path / "r2"
    shutil.copytree(route, r2)
    (r2 / "stems" / SC.SOUND_CACHE).unlink()
    plan = R.build_plan(film_safe, W=640, H=360, burn_subtitles=False, journal=J.Journal(film="sc", out_dir=tmp_path),
                        voice_lints="off", draft=True)
    sj = json.loads((r2 / "stems" / "stems.json").read_text(encoding="utf-8"))
    doc, why = SC.adopt(r2, plan, film_safe, J.journal_dir())
    assert doc is not None and doc["run"] == f"adopted:{sj['run']}", why
    assert SC.reuse(r2, plan, film_safe)[0] is not None
    longer = dict(plan, frames=plan["frames"] + 5)
    (r2 / "stems" / SC.SOUND_CACHE).unlink()
    doc, why = SC.adopt(r2, longer, film_safe, J.journal_dir())
    assert doc is None and "plan is" in why


def test_changed_stems_are_never_reused(route, film_safe, tmp_path):
    r3 = tmp_path / "r3"
    shutil.copytree(route, r3)
    plan = R.build_plan(film_safe, W=640, H=360, burn_subtitles=False, journal=J.Journal(film="sc", out_dir=tmp_path),
                        voice_lints="off", draft=True)
    sjp = r3 / "stems" / "stems.json"
    sj = json.loads(sjp.read_text(encoding="utf-8"))
    sj["length_samples"] = int(sj["length_samples"]) + 1                 # a different mix
    sjp.write_text(json.dumps(sj), encoding="utf-8")
    doc, why = SC.reuse(r3, plan, film_safe)
    assert doc is None and "stems.json changed" in why
