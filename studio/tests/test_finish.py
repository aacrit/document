"""--finish (finish.py, founder ruling 2026-12-10): a Resolve export of the Resolve route's timeline, checked as a
final master and written as one. The fixture's "export" is what Resolve would render from loom's timeline: the
fixture master's picture (compose's frames, which the layers rebuild) with the stems' programme as 24-bit PCM."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest

from studio.engine import finish as F
from studio.engine import journal as J
from studio.engine import render as R
from conftest import HEIGHT, WORKERS


@pytest.fixture(scope="module")
def route(film_safe, tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("finish-route")
    R.render(film_safe, out, height=HEIGHT, workers=WORKERS, min_free_gb=1, write_layers=True, write_stems=True,
             no_master=True)
    return out


def _programme(route: Path) -> np.ndarray:
    sj = json.loads((route / "stems" / "stems.json").read_text(encoding="utf-8"))
    return F.stems_programme(route, sj).astype(np.float32)


def _export(tmp: Path, picture: Path, audio: np.ndarray, *, codec: str = "pcm_s24le", name: str = "export.mov") -> Path:
    import soundfile as sf
    wav = tmp / f"{name}.wav"
    sf.write(str(wav), audio, R.AUDIO_RATE, subtype="FLOAT")
    out = tmp / name
    r = subprocess.run([R.ffmpeg(), "-v", "error", "-y", "-i", str(picture), "-i", str(wav), "-map", "0:v:0",
                        "-map", "1:a:0", "-c:v", "copy", "-c:a", codec, "-ar", str(R.AUDIO_RATE), "-ac", "2",
                        str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return out


def test_a_clean_export_becomes_a_final_master_with_its_finish_record(route, rendered, film_safe, tmp_path):
    exp = _export(tmp_path, Path(rendered["master"]), _programme(route))
    s = F.finish(film_safe, route, exp, resolve_version="21.2.0.6")
    assert Path(s["master"]).is_file() and s["null"]["n_outside"] == 0 and s["picture_median_db"] >= 36
    doc = json.loads((route / "sources.json").read_text(encoding="utf-8"))
    assert doc["draft"] is False and doc["master_sha256"] == J.sha256_file(route / "master.mp4")
    fin = doc["finish"]
    assert fin["route"] == "resolve" and fin["resolve_version"] == "21.2.0.6" and fin["edits"] == []
    assert fin["layers_run"] and fin["stems_run"] and fin["export_sha256"] == J.sha256_file(exp)
    assert doc["audio"]["channels"] == 2
    # release step a (--sources-only) reads it as the final it is, and keeps the finish record
    R.sources_only(film_safe, route)
    again = json.loads((route / "sources.json").read_text(encoding="utf-8"))
    assert again["draft"] is False and again["finish"] == fin


def test_sound_moved_off_the_engines_mix_is_refused_unless_declared(route, rendered, film_safe, tmp_path):
    prog = _programme(route)
    edited = prog.copy()
    sec = R.AUDIO_RATE
    loud = int(np.argmax([np.sum(prog[k * sec:(k + 1) * sec] ** 2) for k in range(len(prog) // sec)]))
    a, b = loud * sec, (loud + 1) * sec
    assert np.any(prog[a:b])
    edited[a:b] *= 0.9                                      # the founder lowered its loudest second by 0.9 dB
    exp = _export(tmp_path, Path(rendered["master"]), edited)
    with pytest.raises(R.Refused, match="differs from the engine's mix outside the declared edits"):
        F.finish(film_safe, route, exp)
    fps = 24.0
    edits = {"spans": [{"start_frame": int(loud * fps), "end_frame": int((loud + 1) * fps), "what": "volume -0.9 dB"}]}
    s = F.finish(film_safe, route, exp, edits=edits)
    assert s["null"]["n_outside"] == 0 and s["null"]["over"] > 0
    assert json.loads((route / "sources.json").read_text(encoding="utf-8"))["finish"]["edits"] == edits["spans"]


def test_an_export_with_compressed_sound_is_refused(route, rendered, film_safe, tmp_path):
    exp = _export(tmp_path, Path(rendered["master"]), _programme(route), codec="aac", name="export-aac.mov")
    with pytest.raises(R.Refused, match="Linear PCM"):
        F.finish(film_safe, route, exp)


def test_a_wrong_picture_is_refused(route, rendered, film_safe, tmp_path):
    black = tmp_path / "black.mp4"
    m = json.loads((route / "layers" / "layers.json").read_text(encoding="utf-8"))
    r = subprocess.run([R.ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"color=c=black:s={m['width']}x{m['height']}:r={m['fps_rate']}", "-frames:v", str(m["frames"]),
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(black)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    exp = _export(tmp_path, black, _programme(route), name="export-black.mov")
    with pytest.raises(R.Refused, match="picture differs from its layers"):
        F.finish(film_safe, route, exp)


def test_a_route_from_a_draft_run_is_refused(route, tmp_path):
    import shutil
    copy = tmp_path / "route"
    shutil.copytree(route / "layers", copy / "layers", ignore=shutil.ignore_patterns("plates", "overlay"))
    (copy / "stems").mkdir()
    sj = json.loads((route / "stems" / "stems.json").read_text(encoding="utf-8"))
    (copy / "stems" / "stems.json").write_text(json.dumps(dict(sj, draft=True)), encoding="utf-8")
    with pytest.raises(R.Refused, match="the stems come from a draft run"):
        F.route_records(copy)
    (copy / "stems" / "stems.json").write_text(json.dumps(dict(sj, run="r-nonexistent")), encoding="utf-8")
    with pytest.raises(R.Refused, match="cannot be read"):
        F.route_records(copy)


def test_edited_windows_cover_each_span():
    assert F.edited_windows({"spans": [{"start_frame": 24, "end_frame": 48}]}, 24.0, 100) == set(range(10, 21))
    assert F.edited_windows(None, 24.0, 100) == set()


# the narration polish (founder, 2026-12-14): Voice Isolation and Dialogue Leveler on the founder's narration in Resolve

def _speechlike(seconds: float, seed: int = 0) -> np.ndarray:
    """Noise under a syllable-rate envelope with pauses: a stand-in for a read."""
    rng = np.random.default_rng(seed)
    n = int(seconds * R.AUDIO_RATE)
    t = np.arange(n) / R.AUDIO_RATE
    env = np.clip(np.sin(2 * np.pi * 3.1 * t) * np.sin(2 * np.pi * 0.37 * t + 0.4), 0, None)
    x = rng.standard_normal(n) * 0.1 * env
    return np.stack([x, x], axis=1)


def test_polish_line_accepts_the_take_levelled_and_delayed():
    take = _speechlike(4.0)
    hop = int(0.01 * R.AUDIO_RATE)
    gain = np.repeat(np.linspace(0.6, 1.6, len(take) // hop + 1), hop)[: len(take), None]   # a leveler's ride
    polished = np.roll(take * gain, int(0.03 * R.AUDIO_RATE), axis=0)                       # isolation's latency
    m = F.polish_line(polished, take)
    assert m["corr"] >= F.POLISH_CORR_MIN and abs(m["level_db"]) <= F.POLISH_LEVEL_DB and m["lag_ms"] in range(20, 41)


def test_polish_line_refuses_other_words_or_silence():
    take = _speechlike(4.0, seed=1)
    other = np.roll(_speechlike(4.0, seed=2), int(0.9 * R.AUDIO_RATE), axis=0)
    assert F.polish_line(other, take)["corr"] < F.POLISH_CORR_MIN
    m = F.polish_line(np.zeros_like(take), take)
    assert m["corr"] is None or m["corr"] < F.POLISH_CORR_MIN


def test_polished_lines_are_the_founders_human_narration_only():
    sj = {"lines": [{"id": "a", "kind": "narration", "class": "human"},
                    {"id": "b", "kind": "narration", "class": "clone"},
                    {"id": "c", "kind": "reading", "class": "human"},
                    {"id": "d", "kind": "narration", "class": "computer"}]}
    assert [r["id"] for r in F.polished_lines(sj)] == ["a"]


def test_line_windows_pad_each_line():
    lines = [{"start_sample": R.AUDIO_RATE, "samples": R.AUDIO_RATE}]
    assert F.line_windows(lines, 100, pad_s=0.2) == set(range(8, 23))


def _founder_route(route: Path, tmp: Path) -> tuple[Path, dict]:
    """The fixture route with its first narration line marked as the founder's read."""
    import shutil
    copy = tmp / "route-founder"
    shutil.copytree(route, copy, ignore=shutil.ignore_patterns("master.mp4", "sources.json"))
    p = copy / "stems" / "stems.json"
    sj = json.loads(p.read_text(encoding="utf-8"))
    rec = next(r for r in sj["lines"] if r.get("kind") == "narration")
    rec["class"] = "human"
    p.write_text(json.dumps(sj), encoding="utf-8")
    return copy, rec


def test_a_polished_founder_line_passes_finish_and_a_replaced_one_is_refused(route, rendered, film_safe, tmp_path):
    import soundfile as sf
    froute, rec = _founder_route(route, tmp_path)
    sj = json.loads((froute / "stems" / "stems.json").read_text(encoding="utf-8"))
    prog = F.stems_programme(froute, sj)
    take, _ = sf.read(str(froute / "stems" / rec["file"]), dtype="float64", always_2d=True)
    a = int(rec["start_sample"])
    b = min(a + len(take), len(prog))
    polished = prog.copy()
    seg = take[: b - a]
    ride = np.linspace(10 ** (1 / 20), 10 ** (-1 / 20), len(seg))[:, None]    # a leveler's ride, +1 dB to -1 dB
    lagged = np.roll(seg * ride, int(0.02 * R.AUDIO_RATE), axis=0)           # isolation's 20 ms latency
    polished[a:b] += lagged - seg                                            # the programme keeps its loudness
    exp = _export(tmp_path, Path(rendered["master"]), polished.astype(np.float32), name="export-polished.mov")
    s = F.finish(film_safe, froute, exp)
    fin = json.loads((froute / "sources.json").read_text(encoding="utf-8"))["finish"]
    assert s["null"]["n_outside"] == 0 and fin["narration_polish"]["judged"] == 1
    assert fin["narration_polish"]["min_corr"] >= F.POLISH_CORR_MIN
    swapped = prog.copy()
    swapped[a:b] -= take[: b - a]                                        # the line gone: not the take any more
    exp2 = _export(tmp_path, Path(rendered["master"]), swapped.astype(np.float32), name="export-swapped.mov")
    with pytest.raises(R.Refused, match="narration polish"):
        F.finish(film_safe, froute, exp2)
