"""--layers (loom Phase 2b, reports/briefs/modular-engine/architecture.md section 8 Phase 2):
flag off, the master is unchanged; flag on, every shot's clean plate (H.264 4:2:0 x264 crf 12,
with handles), one full-length overlay pass (a PNG RGBA sequence) and layers.json are written
under <out>/layers; with --no-master (the Resolve route) only the layers and stems are. The plates at their record frames, with the timeline's dissolves and dips,
under the overlay rebuild the master's frames; the dot's probes pass on the overlay alone."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from studio.engine import journal as J
from studio.engine import layers as LY
from studio.engine import motion as M
from studio.engine import render as R
from conftest import HEIGHT, WORKERS

# PSNR floors, in dB over 8-bit RGB (stated in the PR), measured on the fixture at 360p (2026-11-06; layers v2
# 2026-12-10).
# 1. Rebuild from the decoded layers against compose's own frame (no encode on that side): the layers' own loss.
#    Layers v2 (x264 crf 12 4:2:0 plates, a lossless PNG overlay): measured min 35.6 dB, median 47.2, on the
#    fixture's saturated synthetic stills, nearly all of it the plates' 4:2:0 chroma, which is the master's own
#    format (compose's frames score 34.3 against the master). Floor 35. (v1, ProRes 422 HQ: min 39.5, floor 38.)
# 2. Rebuild against the decoded master. The master is itself lossy (x264 crf 12 4:4:4 segments, then crf 18
#    4:2:0): compose's own frames score only 34.3 dB against it on the testsrc clip. So the rebuild must score,
#    frame by frame, within 1 dB of what compose's frame scores against the master (measured: within 0.96 dB
#    on every frame where compose scores under 45 dB), and never under 33 dB (measured min 34.4).
PSNR_VS_COMPOSE_DB = 35.0
PSNR_VS_MASTER_DB = 33.0
MASTER_MARGIN_DB = 1.0
MASTER_NOISE_DB = 45.0              # above this both sides sit in the master's own noise: the margin is not judged
XSS = '"><img src=x onerror=alert(1)>'


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    mse = float(np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2))
    return 99.0 if mse == 0 else 10 * math.log10(255.0 ** 2 / mse)


# --------------------------------------------------------------------------
# Pure: what each plate holds, the estimate, the overlay's own clock
# --------------------------------------------------------------------------


def _shot(sid, kind, f0, f1, tr=None, mark="DRAWN", **kw):
    return dict({"id": sid, "kind": kind, "f0": f0, "f1": f1, "transition_in": tr or {"type": "cut"}, "mark": mark,
                 "_dur": (f1 - f0) / 24.0}, **kw)


def _plan(shots, frames=None, **kw):
    frames = frames if frames is not None else shots[-1]["f1"]
    return dict({"W": 640, "H": 360, "fps": 24.0, "fps_rate": "24", "frames": frames, "duration_s": frames / 24.0,
                 "shots": shots, "marks": [{"start": s["f0"] / 24.0, "cls": s["mark"], "label": "", "year": None}
                                           for s in shots],
                 "lower_thirds": [], "overlays": [], "subtitles": [], "wm_start": None, "card_spans": []}, **kw)


def test_a_still_extends_its_first_and_last_frame_by_a_second():
    plan = _plan([_shot("A", "archive_still", 0, 96), _shot("B", "archive_still", 96, 192)])
    sp = LY.plate_spec(plan, 0)
    assert (sp["head_frames"], sp["tail_frames"], sp["dissolve_out_frames"]) == (24, 24, 0)
    assert (sp["head_from"], sp["tail_from"]) == ("frozen", "frozen")
    assert (sp["plate_in"], sp["plate_out"], sp["frames"]) == (24, 120, 144)
    assert (sp["record_in"], sp["record_out"]) == (0, 96)


def test_a_master_at_2997_has_30_frame_handles():
    shots = [_shot("A", "card", 0, 90)]
    plan = _plan(shots, fps=30000 / 1001, fps_rate="30000/1001")
    assert LY.handle_frames(plan) == 30
    assert LY.plate_spec(plan, 0)["head_frames"] == 30


def test_the_tail_starts_with_the_frames_the_next_shots_dissolve_shows():
    a = _shot("A", "archive_still", 0, 96)
    b = _shot("B", "archive_still", 96, 192, tr={"type": "dissolve", "s": 0.75})
    plan = _plan([a, b])
    sp = LY.plate_spec(plan, 0)
    assert sp["dissolve_out_frames"] == 18                      # 0.75 s at 24
    assert sp["tail_frames"] == 24                              # the dissolve, then the rest of the second frozen
    long = _plan([a, dict(b, transition_in={"type": "dissolve", "s": 1.5})])
    assert LY.plate_spec(long, 0)["tail_frames"] == 36          # never shorter than the dissolve it carries


def test_a_clips_handles_are_as_long_as_its_source_allows():
    v = {"probe": {"duration_s": 4.0}}
    clip = _shot("C", "archive_video", 0, 72, in_s=0.5, out_s=3.5, _video=v)
    sp = LY.plate_spec(_plan([clip]), 0)
    assert (sp["head_frames"], sp["tail_frames"]) == (12, 12)    # half a second of reel either side
    assert (sp["head_from"], sp["tail_from"]) == ("source", "source")
    # long handles (founder 2026-12-11): as much reel as there is, to its own scene cut, at most 30 s a side
    roomy = dict(clip, in_s=10.0, out_s=13.0, _video={"probe": {"duration_s": 60.0}})
    assert LY.plate_spec(_plan([roomy]), 0)["head_frames"] == 240                     # the reel's 10 s before it
    deep = dict(clip, in_s=40.0, out_s=43.0, _video={"probe": {"duration_s": 120.0}})
    assert LY.plate_spec(_plan([deep]), 0)["head_frames"] == int(LY.HANDLE_CLIP_MAX_S * 24)
    at_zero = dict(clip, in_s=0.0, out_s=3.0)
    sp = LY.plate_spec(_plan([at_zero]), 0)
    assert sp["head_frames"] == 0 and sp["head_from"] == "none"
    unknown = dict(clip, _video={})
    sp = LY.plate_spec(_plan([unknown]), 0)
    assert (sp["head_frames"], sp["tail_frames"]) == (0, 0)


def test_a_clip_read_from_its_cached_span_has_only_the_spans_pad():
    span = {"offset_s": 99.0, "requested": [100.0, 103.0], "pad_s": 1.0, "file": "x.mkv"}
    clip = _shot("C", "archive_video", 0, 72, in_s=100.0, out_s=103.0, _video={"probe": {"duration_s": 3600.0}},
                 _span=span)
    assert LY.clip_room(clip) == (1.0, 1.0)
    edge = dict(clip, _span=dict(span, offset_s=99.6))
    assert LY.clip_room(edge)[0] == pytest.approx(0.4)


def test_the_estimate_counts_every_plate_frame_and_the_overlay():
    plan = _plan([_shot("A", "archive_still", 0, 96), _shot("B", "card", 96, 192)])
    specs = [LY.plate_spec(plan, i) for i in range(2)]
    px = 640 * 360
    plates = (144 + 144) * px * LY.PLATE_BPP / 8
    assert LY.layers_bytes(plan, specs) >= plates + 192 * px * LY.OVERLAY_BPP_QUIET / 8
    busy = dict(plan, lower_thirds=[{"start": 0.0, "end": 4.0, "lines": ["A"], "kind": "speaker", "flag": None}])
    assert LY.layers_bytes(busy, specs) > LY.layers_bytes(plan, specs)


def test_the_disk_floor_refuses_one_byte_short_and_passes_at_the_floor(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "DRIVE_FLOORS_GB", {})                  # the 10 GB floor, wherever the temp root sits

    class Usage:
        def __init__(self, free):
            self.free = free

    need = 5 * 1024 ** 3
    floor = 10 * 1024 ** 3
    with pytest.raises(R.Refused, match="under the 10 GB floor"):
        LY.check_disk(tmp_path, need, min_free_gb=10, disk_usage=lambda p: Usage(floor + need - 1))
    assert LY.check_disk(tmp_path, need, min_free_gb=10, disk_usage=lambda p: Usage(floor + need))["need_bytes"] == need


class _Usage:
    def __init__(self, free):
        self.free = free


def test_d_keeps_its_own_12_gb_floor_whatever_min_free_gb_says(monkeypatch):
    """The house floor is 12 GB on D: (10 elsewhere): check_disk raises min_free_gb to it there."""
    assert R.drive_floor_gb(Path("D:/document-media/out"), 10) == 12
    assert R.drive_floor_gb(Path("d:/x"), 15) == 15                 # a higher floor asked for still wins
    assert R.drive_floor_gb(Path("C:/work/out"), 10) == 10
    assert R.drive_floor_gb("/tmp/out", 10) == 10                   # a POSIX path has no drive: min_free_gb
    assert R.drive_floor_gb("\\\\?\\D:\\document-media\\out", 10) == 12   # an extended-length path is still D:
    assert R.drive_floor_gb("\\\\.\\D:\\out", 10) == 12                    # so is a device path
    monkeypatch.setattr(LY.R, "_existing", lambda p: Path(p))      # the drive need not exist on the test machine
    need = 1024 ** 3
    seen = []

    def usage(p):
        seen.append(p)
        return _Usage(11 * 1024 ** 3 + need)                       # 11 GB left after the layers: over 10, under 12

    with pytest.raises(LY.LayersRefused, match="under the 12 GB floor"):
        LY.check_disk(Path("D:/document-media/out"), need, min_free_gb=10, disk_usage=usage)
    assert LY.check_disk(Path("C:/work/out"), need, min_free_gb=10, disk_usage=usage)["floor_gb"] == 10
    ok = LY.check_disk(Path("D:/document-media/out"), need, min_free_gb=10,
                       disk_usage=lambda p: _Usage(12 * 1024 ** 3 + need))
    assert ok["floor_gb"] == 12 and seen


def test_the_cli_reports_a_layers_refusal_as_a_refusal(film_safe, tmp_path):
    """``python -m studio.engine.render`` runs render.py as __main__; layers.py's LayersRefused must still be
    the CLI's Refused: exit 2 and "render: refused" on stderr, never a traceback. The cheapest refusal that
    comes from layers.py: its scout disk check, before any frame, with the drive made to report 4 KB over
    its own floor (12 GB on D:, 10 elsewhere: preflight passes) and under it once the layers are counted."""
    import subprocess
    import sys
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(
        "import collections, ntpath, shutil\n"
        "_U = collections.namedtuple('usage', 'total used free')\n"
        "def _du(p):\n"
        "    floor = 12 if ntpath.splitdrive(str(p))[0].upper() == 'D:' else 10\n"
        "    return _U(10 ** 12, 0, floor * 1024 ** 3 + 4096)\n"
        "shutil.disk_usage = _du\n", encoding="utf-8")
    root = Path(__file__).resolve().parents[2]
    caches = {"DOCUMENT_SPANS_CACHE", "DOCUMENT_TAKES_CACHE", "DOCUMENT_BOUNDS_CACHE", "DOCUMENT_VOICE_CACHE"}
    env = {k: v for k, v in os.environ.items() if k not in caches}     # keeps the suite's journal and timings isolation
    env.update(PYTHONPATH=os.pathsep.join([str(site), str(root)]), OMP_NUM_THREADS="2")
    out = tmp_path / "out"
    p = subprocess.run([sys.executable, "-m", "studio.engine.render", str(film_safe), "--out", str(out),
                        "--res", "720", "--workers", "1", "--layers"],      # refused before any frame at either size
                       cwd=root, env=env, capture_output=True, text=True, timeout=900)
    assert p.returncode == 2, (p.returncode, p.stderr[-2000:])
    assert "render: refused: --layers: the layers need about" in p.stderr, p.stderr[-2000:]
    assert "Traceback" not in p.stderr
    assert not (out / "master.mp4").exists() and not (out / "layers").exists()


def test_stale_plate_removal_touches_only_the_files_the_pass_writes(tmp_path, monkeypatch):
    plan = _two_shot_plan()
    plates = tmp_path / "layers" / "plates"
    plates.mkdir(parents=True)
    stale = ["A.0123456789abcdef.mov", "A.0123456789abcdef.mov.json", "B.fedcba9876543210.mov.part"]
    mine = ["my-grade.mov", "A.notakey.mov", "notes.mov.json", "B.0123456789abcdef.mov.bak"]
    for n in stale + mine:
        (plates / n).write_bytes(b"x")
    assert [LY.is_plate_file(n) for n in stale] == [True] * 3
    assert not any(LY.is_plate_file(n) for n in mine + ["A.0123456789ABCDEF.mov", "../x.0123456789abcdef.mov"])
    _write_layers_fast(plan, tmp_path, monkeypatch)
    left = {p.name for p in plates.iterdir()}
    assert not (set(stale) & left) and set(mine) <= left


def test_a_locked_plate_to_re_render_refuses_before_the_pass(tmp_path, monkeypatch):
    """A plate whose sidecar is missing is re-rendered in place: if Resolve holds that .mov open, the pass
    refuses before anything is written, like the overlay and a stale plate."""
    plan = _two_shot_plan()
    _write_layers_fast(plan, tmp_path, monkeypatch)
    plates = tmp_path / "layers" / "plates"
    a = next(p for p in plates.iterdir() if p.name.startswith("A.") and p.name.endswith(".mov"))
    a.with_name(a.name + ".json").unlink()
    real = LY._assert_writable

    def locked(path, what, **kw):
        if Path(path).name == a.name:
            raise LY.LayersRefused(f"--layers: {what} ({a.name}) could not be opened (Resolve)")
        return real(path, what, **kw)

    monkeypatch.setattr(LY, "_assert_writable", locked)
    with pytest.raises(LY.LayersRefused, match="a plate to re-render"):
        _write_layers_fast(plan, tmp_path, monkeypatch)
    assert (tmp_path / "layers" / "layers.json").exists()          # nothing moved aside: refused before the pass


def test_the_serial_plate_path_retries_a_failed_encode_once(tmp_path, monkeypatch):
    plan = _two_shot_plan()
    calls = []

    def flaky(plan, i, path, spec, sink=None):
        calls.append(spec["shot"])
        if calls.count(spec["shot"]) == 1 and spec["shot"] == "A":
            raise R.EncodeError("ffmpeg exited 1 (test)")
        return _fake_render_plate(plan, i, path, spec, sink)

    monkeypatch.setattr(LY, "render_plate", flaky)
    monkeypatch.setattr(LY, "render_overlay", _fake_render_overlay)
    journal = J.Journal(film="serial-retry-test", out_dir=tmp_path)
    (tmp_path / "master.mp4").write_bytes(b"m")
    LY.write_layers(plan, tmp_path, tmp_path / "master.mp4", journal, asset_hash={}, env_key=None, workers=1, min_free_gb=0)
    assert calls == ["A", "A", "B"]

    def always(plan, i, path, spec, sink=None):
        raise R.EncodeError("ffmpeg exited 1 (test)")

    monkeypatch.setattr(LY, "render_plate", always)
    with pytest.raises(R.EncodeError):
        LY.write_layers(plan, tmp_path / "again", tmp_path / "master.mp4", journal, asset_hash={}, env_key={"v": 2},
                        workers=1, min_free_gb=0)


def test_a_folder_named_layers_that_is_not_ours_is_refused_and_left_alone(tmp_path):
    d = tmp_path / "layers"
    d.mkdir()
    (d / "notes.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(R.Refused, match="not an earlier render's layers"):
        LY._prepare_dir(d)
    assert (d / "notes.txt").read_text(encoding="utf-8") == "mine"
    ours = tmp_path / "ours" / "layers"
    (ours / "plates").mkdir(parents=True)
    LY._prepare_dir(ours)                                       # a run that stopped part way is resumed


# --------------------------------------------------------------------------
# write_layers' own bookkeeping: cache hits, staleness, locked files, the
# atomic manifest. render_plate and render_overlay are stubbed (no real
# encode), so these stay pure and in-memory.
# --------------------------------------------------------------------------


def _fake_render_plate(plan, i, path, spec, sink=None):
    p = Path(path)
    p.write_bytes(b"fake-plate")
    side = dict(spec, file=p.name, held_dropped=0, fps=R.fps_of(plan), fps_rate=LY._rate(plan),
                codec=LY.PLATE_CODEC["name"], wall_s=0.001)
    p.with_name(p.name + ".json").write_text(json.dumps(side), encoding="utf-8")
    return side


def _fake_render_overlay(plan, path, sink=None):
    Path(path).mkdir(parents=True, exist_ok=True)
    (Path(path) / LY.overlay_frame_name(0)).write_bytes(b"fake-overlay")
    (Path(path) / "index.json").write_text(json.dumps({"frames_sha256": "0" * 64}), encoding="utf-8")
    return {"glyph": {}, "label": {}, "fail_frames": [], "transparent_frames": 0, "bare_not_clear": 0,
            "frames": plan["frames"], "wall_s": 0.001, "bytes": 12}


def _two_shot_plan():
    return _plan([_shot("A", "card", 0, 48), _shot("B", "card", 48, 96)])


def _write_layers_fast(plan, run_dir, monkeypatch, *, env_key=None):
    monkeypatch.setattr(LY, "render_plate", _fake_render_plate)
    monkeypatch.setattr(LY, "render_overlay", _fake_render_overlay)
    journal = J.Journal(film="layers-fast-test", out_dir=run_dir)
    master = run_dir / "master.mp4"
    if not master.exists():
        master.write_bytes(b"m")
    return LY.write_layers(plan, run_dir, master, journal, asset_hash={}, env_key=env_key, workers=1,
                           min_free_gb=0), journal


def test_write_layers_reuses_a_cached_plate_on_a_second_pass(tmp_path, monkeypatch):
    plan = _two_shot_plan()
    calls = []

    def counting(plan, i, path, spec, sink=None):
        calls.append(spec["shot"])
        return _fake_render_plate(plan, i, path, spec, sink)

    monkeypatch.setattr(LY, "render_plate", counting)
    monkeypatch.setattr(LY, "render_overlay", _fake_render_overlay)
    journal = J.Journal(film="cache-hit-test", out_dir=tmp_path)
    master = tmp_path / "master.mp4"
    master.write_bytes(b"m")
    LY.write_layers(plan, tmp_path, master, journal, asset_hash={}, env_key=None, workers=1, min_free_gb=0)
    assert calls == ["A", "B"]
    calls.clear()
    LY.write_layers(plan, tmp_path, master, journal, asset_hash={}, env_key=None, workers=1, min_free_gb=0)
    assert calls == []                              # both plates matched their cache key: never rendered again


def test_write_layers_removes_a_plate_under_a_stale_key(tmp_path, monkeypatch):
    plan = _two_shot_plan()
    manifest1, _ = _write_layers_fast(plan, tmp_path, monkeypatch, env_key={"ffmpeg": "6.1"})
    plates_dir = tmp_path / "layers" / "plates"
    old_files = {p.name for p in plates_dir.iterdir()}
    assert old_files                                 # the first pass's plates are on disk

    manifest2, _ = _write_layers_fast(plan, tmp_path, monkeypatch, env_key={"ffmpeg": "7.0"})  # a new encoder: a miss
    new_files = {p.name for p in plates_dir.iterdir()}
    assert not (old_files & new_files)                # the old key's files are gone, not left alongside the new
    assert new_files                                  # and the new key's plates (and sidecars) are there


def test_a_clips_tail_handle_drops_the_frames_held_past_the_sources_end(monkeypatch):
    """plate_frames: when a clip's source ends inside the tail handle, the reader's own ``held``
    stops the tail at the last real frame (never shown past it), and reports how many were
    dropped, instead of freezing on whatever the reader last returned."""
    clip = _shot("C", "archive_video", 0, 72, in_s=0.5, out_s=3.5, _video={"probe": {"duration_s": 4.0}})
    plan = _plan([clip])
    spec = LY.plate_spec(plan, 0)
    assert spec["tail_frames"] == 12 and spec["dissolve_out_frames"] == 0   # all of it "extra" (no dissolve)

    class _StubReader:
        def __init__(self, hold_after):
            self.hold_after, self.n, self.held = hold_after, 0, 0

        def frame(self, t):
            if self.hold_after is not None and self.n >= self.hold_after:
                self.held += 1
            self.n += 1
            return Image.new("RGB", (plan["W"], plan["H"]), (10, 20, 30))

        def close(self):
            pass

    def fake_handle_reader(s, from_s, frames, fps):
        return _StubReader(hold_after=None if from_s < 0 else 5)

    monkeypatch.setattr(LY, "_handle_reader", fake_handle_reader)
    monkeypatch.setattr(R.Pictures, "shot", lambda self, i, t: Image.new("RGB", (plan["W"], plan["H"]), (1, 2, 3)))
    items = list(LY.plate_frames(plan, 0, spec))
    got = items[-1]
    assert got["tail_frames"] == 5 and got["held"] == 1          # stopped at the last real frame; one drop reported
    assert len(items) - 1 == got["head_frames"] + spec["record_frames"] + got["tail_frames"]


def test_a_lower_third_without_its_planned_wash_is_refused_before_any_layer_is_written(tmp_path, monkeypatch):
    """Without a planned wash, compose measures the wash from the picture under each frame
    (motion._wash_boost); the overlay pass has only a transparent canvas there and would draw a
    different one. So --layers refuses such a plan before any file is written, rather than
    write an overlay that is not compose's own drawing."""
    plan = _two_shot_plan()
    plan["lower_thirds"] = [{"id": "T1", "start": 0.5, "end": 3.0, "lines": ["Fixture speaker", "test stand-in, 1947"],
                             "kind": "speaker", "flag": None}]
    with pytest.raises(LY.LayersRefused, match="T1"):
        _write_layers_fast(plan, tmp_path, monkeypatch)
    assert not (tmp_path / "layers").exists()


def test_a_locked_overlay_or_stale_plate_refuses_clearly_before_the_pass(tmp_path):
    locked = tmp_path / LY.overlay_frame_name(0)
    locked.write_bytes(b"x")

    def opener(path, mode):
        raise PermissionError(13, "The process cannot access the file because it is being used by another process")

    with pytest.raises(LY.LayersRefused, match="Resolve"):
        LY._assert_writable(locked, "the overlay", opener=opener)
    missing = tmp_path / "gone.mov"                    # a file that is not there yet is never refused
    LY._assert_writable(missing, "the overlay", opener=opener)


def test_layers_json_is_moved_aside_and_replaced_atomically(tmp_path, monkeypatch):
    plan = _two_shot_plan()
    _write_layers_fast(plan, tmp_path, monkeypatch)
    manifest_path = tmp_path / "layers" / "layers.json"
    stale_path = tmp_path / "layers" / "layers.json.stale"
    assert manifest_path.exists() and not stale_path.exists()

    recorded = []
    real_replace = os.replace

    def spy_replace(src, dst):
        recorded.append((Path(src).name, Path(dst).name))
        real_replace(src, dst)

    monkeypatch.setattr(LY.os, "replace", spy_replace)
    _write_layers_fast(plan, tmp_path, monkeypatch)
    assert ("layers.json", "layers.json.stale") in recorded     # moved aside the moment the pass started
    assert ("layers.json.part", "layers.json") in recorded      # and replaced atomically once the new one was ready
    assert manifest_path.exists() and not stale_path.exists()   # the pass succeeded: no stale copy left behind


@pytest.mark.parametrize("sid", [XSS, "../../escape", "CON", "a" * 200, "S1"])
def test_untrusted_shot_ids_become_safe_plate_names(sid):
    name = R.stem_file_name(sid, set())
    assert set(name) <= set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
    assert "/" not in name and "\\" not in name and name.strip(".")
    assert len(name) <= R.STEM_NAME_MAX and name.split(".")[0].upper() != "CON"


def _long_plan(seconds=90):
    f1 = int(seconds * 24)
    s = _shot("A", "archive_still", 0, f1, mark="ARCHIVE")
    plan = _plan([s])
    plan["marks"] = [{"start": 0.0, "end": float(seconds), "cls": "ARCHIVE", "label": "Archive, 1947", "year": "1947"}]
    return plan


def test_the_overlay_carries_the_dots_own_40_s_clock():
    """A42 on the overlay alone: the label grows at the cut, folds away, and grows again 40 s on and 80 s on,
    exactly as mark_state says, with the glyph passing its shape probe on every frame sampled."""
    plan = _long_plan()
    assert M.label_times(plan["marks"])[0] == [0.0, 40.0, 80.0]
    pics = R.Pictures(plan)
    seen = {}
    for t in (1.5, 20.0, 41.5, 60.0, 81.5):
        f = int(t * 24)
        probe: dict = {}
        canvas = np.asarray(LY.overlay_canvas(plan, pics, f, 0, probe))
        res = LY.probe_overlay_frame(plan, canvas, f, 0, probe["bare_rgba"])
        assert res["glyph"] == "ok", (t, res)
        seen[t] = res["label"]
    assert seen == {1.5: "on", 20.0: "off", 41.5: "on", 60.0: "off", 81.5: "on"}


def test_a_dips_black_hold_is_transparent_on_the_overlay():
    a = _shot("A", "archive_still", 0, 96)
    b = _shot("B", "archive_still", 96, 192, tr={"type": "dip", "s": 0.5})
    plan = _plan([a, b])
    hold = next(f for f in range(84, 108) if R.picture_level(plan, f, 0 if f < 96 else 1) <= 0.0)
    i = 0 if hold < 96 else 1
    pics = R.Pictures(plan)
    probe: dict = {}
    canvas = np.asarray(LY.overlay_canvas(plan, pics, hold, i, probe))
    assert not canvas[..., 3].any()
    assert LY.probe_overlay_frame(plan, canvas, hold, i, probe["bare_rgba"]) == {"glyph": "dip", "label": "dip", "ink": 0}


def test_the_overlay_is_what_compose_draws_over_the_picture():
    """Over any picture, the overlay composited by straight alpha is compose's own drawing to within
    one 8-bit step (PIL rounds each composite): a lower third, a text overlay and the label are up.
    The lower third's wash is planned once from the picture under it, as every render's plan does
    (``render._plan_lower_third_washes``, founder ruling 2026-11-07): a bright picture boosts it past
    the kit's constant, and the overlay pass draws that same wash on its transparent canvas."""
    plan = _long_plan(20)
    lt = {"start": 0.5, "end": 4.5, "lines": ["Fixture speaker", "test stand-in, 1947"], "kind": "speaker", "flag": None}
    plan.update(lower_thirds=[lt], overlays=[{"start": 1.0, "end": 4.0, "text": "29.97 fps, 1947"}], wm_start=0.0)
    pics = R.Pictures(plan)
    rng = np.random.default_rng(7)
    picture = Image.fromarray(rng.integers(0, 256, (360, 640, 3), dtype=np.uint8))
    els, top = M.lower_third_layout(pics.L, lt["lines"], pics.fonts, lt["kind"], lt["flag"])
    lt["wash"] = M.lower_third_wash_plan(pics.L, els, [picture], top)
    assert lt["wash"][0] > M.LT["wash"]          # the random picture is bright enough to boost it (#95's wash)
    for f in (36, 60, 90):
        want = np.asarray(R.draw_overlays(picture.convert("RGBA"), plan, pics, f, 0).convert("RGB")).astype(int)
        got = LY.compose_layers(np.asarray(picture), np.asarray(LY.overlay_canvas(plan, pics, f, 0))).astype(int)
        assert int(np.abs(want - got).max()) <= 1, f


# --------------------------------------------------------------------------
# The fixture film, in memory: plates and overlay as drawn, before any encode
# --------------------------------------------------------------------------


def test_the_layers_as_drawn_rebuild_compose_frame_for_frame(plan):
    """Every frame of the fixture, from the plates' frames as plate_frames yields them and the overlay as
    drawn, through the timeline's dissolves and dips: compose's frame to within one 8-bit step."""
    specs = [LY.plate_spec(plan, i) for i in range(len(plan["shots"]))]
    plates = {}
    for i, sp in enumerate(specs):
        items = list(LY.plate_frames(plan, i, sp))
        got, frames = items[-1], [np.asarray(x) for x in items[:-1]]
        assert len(frames) == got["head_frames"] + sp["record_frames"] + got["tail_frames"]
        assert got["tail_frames"] >= sp["dissolve_out_frames"]
        plates[sp["shot"]] = frames
    tl = LY.timeline(plan, specs)
    dis = {fr["record"]: (d["from"], fr) for d in tl["dissolves"] for fr in d["frames"]}
    lv = {x["record"]: x["level"] for x in tl["levels"]}
    pics, opics = R.Pictures(plan), R.Pictures(plan)
    worst = 0
    try:
        for run in tl["runs"]:
            i = next(k for k, s in enumerate(plan["shots"]) if s["id"] == run["plate"])
            for f in range(run["record_in"], run["record_out"]):
                plate = plates[run["plate"]][run["plate_in"] + f - run["record_in"]]
                prev = weight = None
                if f in dis:
                    src, fr = dis[f]
                    prev, weight = plates[src][fr["from_plate_frame"]], fr["weight"]
                got = LY.compose_layers(plate, np.asarray(LY.overlay_canvas(plan, opics, f, i)), prev=prev,
                                        weight=weight, level=lv.get(f, 1.0))
                want = np.asarray(R.compose(plan, pics, f, i))
                worst = max(worst, int(np.abs(got.astype(int) - want.astype(int)).max()))
    finally:
        pics.close()
        opics.close()
    assert worst <= 1


# --------------------------------------------------------------------------
# The fixture film, rendered with --layers
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def layered(film_safe, tmp_path_factory) -> dict:
    out = tmp_path_factory.mktemp("layers-out")
    summary = R.render(film_safe, out, height=HEIGHT, workers=WORKERS, min_free_gb=1, encode_preset="veryfast",
                       write_layers=True)
    summary["out"] = out
    summary["manifest"] = json.loads((out / "layers" / "layers.json").read_text(encoding="utf-8"))
    return summary


def test_layers_off_is_unchanged(rendered, layered):
    """Flag off (the shared ``rendered`` fixture, the same film_safe and settings), the master is
    byte-identical to the render with the flag on: --layers adds a folder after the master."""
    assert Path(rendered["master"]).read_bytes() == Path(layered["master"]).read_bytes()
    assert not (Path(rendered["out"]) / "layers").exists()
    assert layered["manifest"]["master"]["sha256"] == J.sha256_file(Path(layered["master"]))


def test_layers_manifest_hashes_every_file(layered):
    """layers.json hashes every file but the overlay's frames, which overlay/index.json hashes one by one
    (a hard-linked repeat under its original's hash), with the sha256 of that list in layers.json."""
    import hashlib
    d = Path(layered["out"]) / "layers"
    files = layered["manifest"]["files"]
    frames = {p.relative_to(d).as_posix() for p in (d / "overlay").glob("*.png")}
    on_disk = {p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file()} - {"layers.json"} - frames
    assert set(files) == on_disk
    for rel, h in files.items():
        assert J.sha256_file(d / rel) == h, rel
    idx = json.loads((d / "overlay" / "index.json").read_text(encoding="utf-8"))
    assert len(idx["sha256"]) == len(frames) == layered["manifest"]["frames"]
    for f, h in enumerate(idx["sha256"]):
        assert J.sha256_file(d / "overlay" / LY.overlay_frame_name(f)) == h, f
    assert hashlib.sha256("\n".join(idx["sha256"]).encode()).hexdigest() == idx["frames_sha256"] \
        == layered["manifest"]["overlay"]["frames_sha256"]


def test_every_plate_holds_its_frames_with_handles_and_a_sidecar(layered):
    m, d = layered["manifest"], Path(layered["out"]) / "layers"
    shots = [p["shot"] for p in m["plates"]]
    assert shots == ["S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9"]
    for p in m["plates"]:
        side = json.loads((d / (p["file"] + ".json")).read_text(encoding="utf-8"))
        assert side["shot"] == p["shot"] and side["file"] == Path(p["file"]).name
        assert R.count_frames(d / p["file"]) == side["frames"] == side["head_frames"] + side["record_frames"] + side["tail_frames"]
        assert side["plate_in"] == side["head_frames"] and side["plate_out"] - side["plate_in"] == side["record_frames"]
        assert side["record_out"] - side["record_in"] == side["record_frames"]
    by = {p["shot"]: p for p in m["plates"]}
    assert (by["S6"]["head_frames"], by["S6"]["tail_frames"], by["S6"]["head_from"]) == (12, 12, "source")
    assert by["S6"]["source"]["plate_frame_0_s"] == pytest.approx(0.0)
    still = int(LY.HANDLE_STILL_S * 24)                       # a still's 10 s handles, its move carried on (2026-12-11)
    assert by["S3"]["dissolve_out_frames"] == 18 and by["S3"]["tail_frames"] == still
    assert {s: by[s]["head_frames"] for s in ("S1", "S3", "S5", "S9")} == {"S1": 24, "S3": still, "S5": still,
                                                                           "S9": 24}     # cards keep a frozen second


def test_the_plates_are_x264_and_the_overlay_a_png_sequence_at_the_master_rate(layered):
    d = Path(layered["out"]) / "layers"
    m = layered["manifest"]

    def stream(p):
        import subprocess
        r = subprocess.run([R.ffprobe(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=codec_name,profile,pix_fmt,r_frame_rate,width,height", "-of", "json", str(p)],
                           capture_output=True, text=True)
        return json.loads(r.stdout)["streams"][0]

    plate = stream(d / m["plates"][0]["file"])
    assert (plate["codec_name"], plate["pix_fmt"], plate["r_frame_rate"]) == ("h264", "yuv420p", "24/1")
    assert plate["profile"] == "High"
    assert m["version"] == LY.LAYERS_VERSION == 2 and m["overlay"]["pattern"] == "overlay/%06d.png"
    assert LY.overlay_frames_on_disk(d / "overlay") == m["frames"] == layered["frames"]
    with Image.open(d / "overlay" / LY.overlay_frame_name(0)) as im:
        assert (im.format, im.mode, im.size) == ("PNG", "RGBA", (m["width"], m["height"]))


def _sample(m):
    """Every 6th frame, and every frame of each dissolve and dip, and each shot's first and last."""
    keep = set(range(0, m["frames"], 6))
    for d in m["timeline"]["dissolves"]:
        keep.update(fr["record"] for fr in d["frames"])
    keep.update(x["record"] for x in m["timeline"]["levels"])
    for r in m["timeline"]["runs"]:
        keep.update((r["record_in"], r["record_out"] - 1))
    return sorted(keep)


def _needed_plate_frames(m, sample: set[int]) -> dict[str, set[int]]:
    """Which of each plate's own frames the sampled record frames need: the frame each sampled
    run shows, and the outgoing plate's frame each sampled dissolve blends from."""
    tl = m["timeline"]
    need: dict[str, set[int]] = {p["shot"]: set() for p in m["plates"]}
    for r in tl["runs"]:
        for f in range(r["record_in"], r["record_out"]):
            if f in sample:
                need[r["plate"]].add(r["plate_in"] + f - r["record_in"])
    for d in tl["dissolves"]:
        for fr in d["frames"]:
            if fr["record"] in sample:
                need[d["from"]].add(fr["from_plate_frame"])
    return need


def _stream_needed(path, W, H, wanted: set[int], *, alpha: bool = False) -> dict[int, np.ndarray]:
    """Decode ``path`` frame by frame, keeping only the frames in ``wanted`` (never the whole
    file in memory at once)."""
    out: dict[int, np.ndarray] = {}
    if not wanted:
        return out
    last = max(wanted)
    gen = LY.read_frames(path, W, H, alpha=alpha)
    try:
        for k, arr in enumerate(gen):
            if k in wanted:
                out[k] = arr
            if k >= last:
                break
    finally:
        gen.close()
    return out


@pytest.fixture(scope="module")
def safe_plan(film_safe, layered):
    """The plan the layered render drew from: film_safe re-planned at the same size (it has no placeholders,
    so no card is filled after the mix)."""
    m = layered["manifest"]
    plan = R.build_plan(film_safe, W=m["width"], H=m["height"], burn_subtitles=False,
                        journal=J.Journal(film="layers-plan"))
    assert not R.plan_has_placeholders(plan)
    assert [s["f0"] for s in plan["shots"]] == [r["record_in"] for r in m["timeline"]["runs"]]
    return plan


@pytest.fixture(scope="module")
def rebuilt(layered, safe_plan):
    """Every sampled record frame rebuilt from the decoded layers through layers.json's timeline,
    and the overlay's own probes (A16/A42) run on every frame as it streams through once: neither
    the plates nor the overlay are held in memory beyond the frames the sample and the probes need."""
    m = layered["manifest"]
    d = Path(layered["out"]) / "layers"
    W, H = m["width"], m["height"]
    sample = set(_sample(m))
    need = _needed_plate_frames(m, sample)
    plates = {p["shot"]: _stream_needed(d / p["file"], W, H, need[p["shot"]]) for p in m["plates"]}

    plan = safe_plan
    clear = [(0, 0, 0, 0)] * len(M.glyph_shape_probes(M.Layout(W, H)))
    shots = plan["shots"]
    glyph, label, bad = {}, {}, []
    overlay_kept: dict[int, np.ndarray] = {}
    si, frames_seen = 0, 0
    gen = LY.read_overlay(d / "overlay")
    try:
        for f, arr in enumerate(gen):
            frames_seen += 1
            while shots[si]["f1"] <= f:
                si += 1
            res = LY.probe_overlay_frame(plan, arr, f, si, clear)
            glyph[res["glyph"]] = glyph.get(res["glyph"], 0) + 1
            label[res["label"]] = label.get(res["label"], 0) + 1
            if res["glyph"] in ("fail", "shape") or res["label"] == "fail":
                bad.append((f, res))
            if f in sample:
                overlay_kept[f] = arr
    finally:
        gen.close()

    tl = m["timeline"]
    dis = {fr["record"]: (dd["from"], fr) for dd in tl["dissolves"] for fr in dd["frames"]}
    lv = {x["record"]: x["level"] for x in tl["levels"]}
    out = {}
    for run in tl["runs"]:
        for f in range(run["record_in"], run["record_out"]):
            if f not in sample:
                continue
            prev = weight = None
            if f in dis:
                src, fr = dis[f]
                prev, weight = plates[src][fr["from_plate_frame"]], fr["weight"]
            out[f] = LY.compose_layers(plates[run["plate"]][run["plate_in"] + f - run["record_in"]], overlay_kept[f],
                                       prev=prev, weight=weight, level=lv.get(f, 1.0))
    return {"frames": out, "glyph": glyph, "label": label, "bad": bad, "frames_seen": frames_seen, "manifest": m}


def test_plates_under_the_overlay_reproduce_the_master(layered, rebuilt, safe_plan):
    """The acceptance test's second half, measured: PSNR of the rebuild against compose's own frames
    (re-planned from the same film) and against the decoded master, on sampled frames, each over its floor
    (see the constants). An exact frame scores 99."""
    m = rebuilt["manifest"]
    frames = _sample(m)
    master = {}
    for k, arr in enumerate(LY.read_frames(layered["master"], m["width"], m["height"])):
        if k in frames:
            master[k] = arr
    assert len(master) == len(frames)
    plan = safe_plan
    pics = R.Pictures(plan)
    vs_master, vs_compose, compose_vs_master, short = [], [], [], []
    try:
        for f in frames:
            i = max(k for k, s in enumerate(plan["shots"]) if s["f0"] <= f)
            want = np.asarray(R.compose(plan, pics, f, i))
            got = rebuilt["frames"][f]
            vs_compose.append(psnr(got, want))
            vs_master.append(psnr(got, master[f]))
            compose_vs_master.append(psnr(want, master[f]))
            if compose_vs_master[-1] < MASTER_NOISE_DB and vs_master[-1] < compose_vs_master[-1] - MASTER_MARGIN_DB:
                short.append((f, round(vs_master[-1], 2), round(compose_vs_master[-1], 2)))
    finally:
        pics.close()
    report = {"frames": len(frames), "vs_compose_min": round(min(vs_compose), 2),
              "vs_compose_median": round(float(np.median(vs_compose)), 2),
              "vs_master_min": round(min(vs_master), 2), "vs_master_median": round(float(np.median(vs_master)), 2),
              "compose_vs_master_min": round(min(compose_vs_master), 2),
              "compose_vs_master_median": round(float(np.median(compose_vs_master)), 2)}
    print("layers PSNR", json.dumps(report))
    (Path(layered["out"]) / "layers-psnr.json").write_text(json.dumps(report), encoding="utf-8")
    assert report["vs_compose_min"] >= PSNR_VS_COMPOSE_DB, report
    assert report["vs_master_min"] >= PSNR_VS_MASTER_DB, report
    assert not short, short


def test_the_dots_probes_pass_on_the_decoded_overlay_alone(rebuilt):
    """Every frame of the overlay, decoded and laid over black (streamed once, not held in memory):
    the glyph's shape and hue pass the mark-coverage check with nothing under them, and the label
    is up exactly when mark_state says, as the fixture streams the file."""
    m = rebuilt["manifest"]
    assert rebuilt["frames_seen"] == m["frames"]
    glyph, label, bad = rebuilt["glyph"], rebuilt["label"], rebuilt["bad"]
    assert not bad, bad[:5]
    assert glyph.get("ok", 0) > 0 and label.get("on", 0) > 0 and label.get("off", 0) > 0
    assert m["overlay"]["probes"]["glyph"].get("fail", 0) == 0 and m["overlay"]["probes"]["label"].get("fail", 0) == 0


def test_layers_are_journaled(layered):
    evs = J.read(layered["journal"])
    lint = [e for e in evs if e["kind"] == "lint" and e.get("rule") == "layers-overlay-mark"]
    assert lint and lint[0]["status"] == "pass"
    roles = {e.get("role") for e in evs if e["kind"] == "artifact"}
    assert {"layers/overlay", "layers/layers.json"} <= roles
    assert any(e["kind"] == "human" and e.get("override") == "--layers" for e in evs)


def test_layers_refuse_a_span_or_a_check_render(film_safe, tmp_path):
    for kw in ({"shots": "S3..S4"}, {"until_s": 10.0}, {"audio_only": True}):
        with pytest.raises(R.Refused, match="--layers with --shots, --until or --audio-only"):
            R.render(film_safe, tmp_path / "o", height=HEIGHT, workers=1, min_free_gb=1, write_layers=True, **kw)


# --------------------------------------------------------------------------
# The overlay as a PNG sequence: repeats are hard links, LINK_MAX caps them
# --------------------------------------------------------------------------


def _overlay_stubbed(monkeypatch, canvases):
    """render_overlay with its drawing and probes stubbed: frame f's canvas is canvases[f]."""
    class _Pics:
        def __init__(self, plan):
            pass

        def close(self):
            pass

    monkeypatch.setattr(R, "Pictures", _Pics)
    monkeypatch.setattr(LY, "overlay_canvas", lambda plan, pics, f, i, probe=None: canvases[f])
    monkeypatch.setattr(LY, "probe_overlay_frame", lambda plan, arr, f, i, bare: {"glyph": "ok", "label": "off"})


def _canvas(v):
    return Image.new("RGBA", (64, 36), (v, 0, 0, 255 if v else 0))


def test_an_overlay_frame_like_the_one_before_is_a_hard_link(tmp_path, monkeypatch):
    plan = _plan([_shot("A", "card", 0, 6)])
    canvases = [_canvas(0), _canvas(0), _canvas(0), _canvas(9), _canvas(9), _canvas(0)]
    _overlay_stubbed(monkeypatch, canvases)
    stats = LY.render_overlay(plan, tmp_path / "overlay")
    d = tmp_path / "overlay"
    assert (stats["written"], stats["linked"]) == (3, 3)
    assert not (tmp_path / "overlay.part").exists()
    ino = [os.stat(d / LY.overlay_frame_name(f)).st_ino for f in range(6)]
    assert ino[0] == ino[1] == ino[2] != ino[3] == ino[4] != ino[5]
    got = list(LY.read_overlay(d))
    assert len(got) == 6 and all(np.array_equal(g, np.asarray(c)) for g, c in zip(got, canvases))   # lossless
    idx = json.loads((d / "index.json").read_text(encoding="utf-8"))
    assert idx["sha256"][0] == idx["sha256"][2] != idx["sha256"][3] and len(idx["sha256"]) == 6


def test_a_long_repeat_starts_a_fresh_copy_at_link_max_and_when_a_link_fails(tmp_path, monkeypatch):
    plan = _plan([_shot("A", "card", 0, 7)])
    _overlay_stubbed(monkeypatch, [_canvas(5)] * 7)
    monkeypatch.setattr(LY, "LINK_MAX", 2)
    stats = LY.render_overlay(plan, tmp_path / "a")
    assert (stats["written"], stats["linked"]) == (3, 4)          # 1 + 2 links, 1 + 2 links, 1
    calls = []

    def refuse(src, dst):
        calls.append(dst)
        raise OSError(1142, "too many links")

    stats = LY.render_overlay(plan, tmp_path / "b", link=refuse)
    assert (stats["written"], stats["linked"]) == (7, 0) and len(calls) == 6
    assert LY.overlay_frames_on_disk(tmp_path / "b") == 7


def test_a_stopped_overlay_pass_leaves_no_frames_behind(tmp_path, monkeypatch):
    plan = _plan([_shot("A", "card", 0, 3)])

    def boom(plan, pics, f, i, probe=None):
        if f == 2:
            raise RuntimeError("stopped")
        return _canvas(1)

    _overlay_stubbed(monkeypatch, [])
    monkeypatch.setattr(LY, "overlay_canvas", boom)
    with pytest.raises(RuntimeError):
        LY.render_overlay(plan, tmp_path / "overlay")
    assert not (tmp_path / "overlay").exists() and not (tmp_path / "overlay.part").exists()


def test_the_plate_encoder_is_x264_crf_12_with_a_one_second_gop():
    plan = dict(_plan([_shot("A", "card", 0, 48)]), fps=30000 / 1001, fps_rate="30000/1001")
    cmd = LY.plate_encoder_cmd(plan, Path("x.mov"))
    at = {k: cmd[cmd.index(k) + 1] for k in ("-c:v", "-crf", "-g", "-keyint_min", "-preset", "-threads", "-profile:v")}
    assert at == {"-c:v": "libx264", "-crf": "12", "-g": "30", "-keyint_min": "30", "-preset": "veryfast",
                  "-threads": "1", "-profile:v": "high"}
    assert "format=yuv420p" in cmd[cmd.index("-vf") + 1]


def test_write_layers_with_no_master_records_none(tmp_path, monkeypatch):
    plan = _two_shot_plan()
    monkeypatch.setattr(LY, "render_plate", _fake_render_plate)
    monkeypatch.setattr(LY, "render_overlay", _fake_render_overlay)
    journal = J.Journal(film="layers-no-master", out_dir=tmp_path)
    path = LY.write_layers(plan, tmp_path, None, journal, asset_hash={}, env_key=None, workers=1, min_free_gb=0)
    m = json.loads(Path(path).read_text(encoding="utf-8"))
    assert m["master"] is None and m["overlay"]["file"] == "overlay" and m["overlay"]["frames_sha256"] == "0" * 64
    assert not (tmp_path / "master.mp4").exists()


def test_no_master_needs_layers_or_stems_and_the_whole_fitted_film(film_safe, tmp_path):
    with pytest.raises(R.Refused, match="--no-master needs --layers and/or --stems"):
        R.render(film_safe, tmp_path / "o", height=HEIGHT, workers=1, min_free_gb=1, no_master=True)
    for kw in ({"shots": "S3..S4"}, {"until_s": 10.0}, {"mono": True}, {"fit_voices_opt": True}):
        with pytest.raises(R.Refused, match="--no-master with --shots, --until, --remix, --mono or --fit-voices"):
            R.render(film_safe, tmp_path / "o", height=HEIGHT, workers=1, min_free_gb=1, no_master=True,
                     write_stems=True, **kw)


def test_no_master_writes_the_layers_and_stems_and_no_master(film_safe, tmp_path_factory, layered):
    """The Resolve route: the same layers as a full render's (plates byte for byte, the overlay frame for frame),
    the stems, and no segments, no master and no sources.json; its lints bind as a final's."""
    out = tmp_path_factory.mktemp("no-master-out")
    s = R.render(film_safe, out, height=HEIGHT, workers=WORKERS, min_free_gb=1, write_layers=True, write_stems=True,
                 no_master=True)
    assert s["no_master"] and not s["draft"] and s["frames"] == 0
    assert not (out / "master.mp4").exists() and not (out / "sources.json").exists()
    assert not list(out.rglob("*.mp4"))                                # no segment either
    m = json.loads((out / "layers" / "layers.json").read_text(encoding="utf-8"))
    full = layered["manifest"]
    assert m["master"] is None and m["frames"] == full["frames"]
    assert m["overlay"]["frames_sha256"] == full["overlay"]["frames_sha256"]
    assert [p["sha256"] for p in m["plates"]] == [p["sha256"] for p in full["plates"]]
    # the stems are the Resolve layout: read back from disk (24-bit), every file placed at its start sample sums to
    # work/mix.wav times the programme gain, and every file starts on a frame that falls on a whole sample
    import soundfile as sf
    sj = json.loads((out / "stems" / "stems.json").read_text(encoding="utf-8"))
    assert sj["layout"] == "resolve" and sj["sum_check"]["max_abs_error"] <= 2e-5
    mix, sr = sf.read(str(out / "work" / "mix.wav"), dtype="float64", always_2d=True)
    total = np.zeros_like(mix)
    recs = sj["beds"] + sj["regions"] + sj["lines"]
    for rec in recs:
        x, _ = sf.read(str(out / "stems" / rec["file"]), dtype="float64", always_2d=True)
        a = rec["start_sample"]
        assert a % sj["grid_samples"] == 0, rec
        total[a:a + len(x)] += x[: len(mix) - a]
        assert J.sha256_file(out / "stems" / rec["file"]) == sj["files"][rec["file"]]
    assert sj["programme"]["limiter"] is None
    g = 10 ** (sj["programme"]["post_gain_db"] / 20)
    assert np.max(np.abs(total - mix * g)) < len(recs) * 2.0 ** -22
    assert {ln["kind"] for ln in sj["lines"]} >= {"narration"} and all("speaker" in ln for ln in sj["lines"])
    lint = [e for e in J.read(s["journal"]) if e["kind"] == "lint" and e.get("rule") == "resolve-stems-sum"]
    assert lint and lint[0]["status"] == "pass"
    evs = J.read(s["journal"])
    start = next(e for e in evs if e.get("lens") == "run.start")
    assert start["settings"]["no_master"] is True and start["settings"]["draft"] is False
    assert any(e["kind"] == "decision" and "--no-master" in e.get("what", e.get("title", "")) for e in evs) or \
        any(e["kind"] == "decision" and "--no-master" in json.dumps(e) for e in evs)


def test_the_overlay_key_follows_what_the_overlay_draws_and_never_the_sound():
    plan = _plan([_shot("A", "card", 0, 48)], lines=[{"id": "N1"}], cues=[{"id": "c1"}])
    k = LY.overlay_key(plan)
    assert LY.overlay_key(dict(plan, lines=[{"id": "N2"}], cues=[])) == k             # a sound change keeps it
    lt = [{"start": 0.0, "end": 1.0, "lines": ["A"], "kind": "speaker", "flag": None}]
    assert LY.overlay_key(dict(plan, lower_thirds=lt)) != k
    shots = [dict(plan["shots"][0], _cam=np.zeros(3))]
    shots2 = [dict(plan["shots"][0], _cam=np.ones(3))]
    assert LY.overlay_key(dict(plan, shots=shots)) != LY.overlay_key(dict(plan, shots=shots2))   # arrays by bytes


def test_an_overlay_drawn_for_this_plan_is_reused(tmp_path, monkeypatch):
    plan = _plan([_shot("A", "card", 0, 4)])
    _overlay_stubbed(monkeypatch, [_canvas(0), _canvas(3), _canvas(3), _canvas(0)])
    stats = LY.render_overlay(plan, tmp_path / "overlay")
    got = LY.cached_overlay(plan, tmp_path / "overlay")
    assert got["cached"] and got["frames"] == 4 and got["glyph"] == stats["glyph"]
    lt = [{"start": 0.0, "end": 0.1, "lines": ["A"], "kind": "speaker", "flag": None}]
    assert LY.cached_overlay(dict(plan, lower_thirds=lt), tmp_path / "overlay") is None
    (tmp_path / "overlay" / LY.overlay_frame_name(3)).unlink()
    assert LY.cached_overlay(plan, tmp_path / "overlay") is None                       # a frame missing: drawn again


# --------------------------------------------------------------------------
# Surgical re-renders (CoS 2026-12-11): a plate keyed on its own recipe; long handles (founder 2026-12-11)
# --------------------------------------------------------------------------


def _still_plan():
    from studio.engine import overlays as OV  # noqa: F401
    cam = {"path": [{"z": 1.5, "x": 0.3, "y": 0.5}, {"z": 1.5, "x": 0.7, "y": 0.5}], "open_s": 0.0, "move_s": 4.0,
           "clamp": "image", "fit_scale": 1.0, "z_max": 1.5}
    s = _shot("A", "archive_still", 0, 96, asset="SL-1", _cam=cam, _item={"_path": "x.jpg", "id": "SL-1"})
    return _plan([s, _shot("B", "card", 96, 192, text=["A card"])])


def test_an_unrelated_engine_edit_keeps_every_plate_key(monkeypatch):
    plan = _still_plan()
    specs = [LY.plate_spec(plan, i) for i in range(2)]
    keys = [LY.plate_key(plan, i, specs[i], {"SL-1": "ab" * 32}, {"ffmpeg": "x"}) for i in range(2)]
    monkeypatch.setattr(R, "ENGINE_HASH", "a-different-engine")
    assert [LY.plate_key(plan, i, specs[i], {"SL-1": "ab" * 32}, {"ffmpeg": "x"}) for i in range(2)] == keys
    moved = dict(plan, shots=[dict(s) for s in plan["shots"]])
    moved["shots"][0]["_cam"] = dict(moved["shots"][0]["_cam"], path=[{"z": 1.5, "x": 0.3, "y": 0.5},
                                                                      {"z": 1.5, "x": 0.6, "y": 0.5}])
    assert LY.plate_key(moved, 0, specs[0], {"SL-1": "ab" * 32}, {"ffmpeg": "x"}) != keys[0]     # its camera changed
    assert LY.plate_key(moved, 1, specs[1], {"SL-1": "ab" * 32}, {"ffmpeg": "x"}) == keys[1]     # the card did not
    retimed = dict(plan, shots=[dict(plan["shots"][0], start_s=9.0), plan["shots"][1]])
    assert LY.plate_key(retimed, 0, specs[0], {"SL-1": "ab" * 32}, {"ffmpeg": "x"}) == keys[0]  # where it sits: no


def test_a_still_has_ten_second_handles_and_its_move_carries_on_through_them():
    from studio.engine import overlays as OV
    plan = _still_plan()
    sp = LY.plate_spec(plan, 0)
    assert sp["head_frames"] == 240 and sp["head_from"] == "camera" and sp["tail_from"] == "camera"
    cam = plan["shots"][0]["_cam"]
    f0, f1 = OV.framing_at(cam, 0.0, 4.0, 24.0), OV.framing_at(cam, 1 / 24, 4.0, 24.0)
    before = OV.framing_at(cam, -1.0, 4.0, 24.0)
    after = OV.framing_at(cam, 5.0, 4.0, 24.0)
    assert before["x"] < f0["x"] < f1["x"] and after["x"] > OV.framing_at(cam, 4.0 - 1 / 24, 4.0, 24.0)["x"]
    step = f1["x"] - f0["x"]
    assert (f0["x"] - OV.framing_at(cam, -1 / 24, 4.0, 24.0)["x"]) == pytest.approx(step, rel=0.05)   # at speed
    assert before["z"] == pytest.approx(1.5)                                    # its zoom held inside the plan's
    assert LY.plate_spec(plan, 1)["head_frames"] == 24                         # a card keeps its 1 s


def test_scene_room_runs_to_the_reels_own_cut(tmp_path):
    import subprocess
    reel = tmp_path / "reel.mp4"
    r = subprocess.run([R.ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=160x90:r=24:d=3",
                        "-f", "lavfi", "-i", "color=c=blue:s=160x90:r=24:d=3", "-filter_complex",
                        "[0:v][1:v]concat=n=2:v=1[v]", "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        str(reel)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    head, tail = LY.scene_room(reel, 4.0, 5.0, 6.0, cap=30.0)
    assert head == pytest.approx(1.0, abs=0.1) and tail == pytest.approx(1.0, abs=0.05)   # to the cut at 3 s, the end
    head, tail = LY.scene_room(reel, 1.0, 2.0, 6.0, cap=30.0)
    assert head == pytest.approx(1.0, abs=0.05) and tail == pytest.approx(1.0, abs=0.1)   # the reel's start, the cut
    assert LY.scene_room(reel, 4.0, 5.0, 6.0, cap=0.5) == (0.5, 0.5)                    # the cap
