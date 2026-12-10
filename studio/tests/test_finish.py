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
