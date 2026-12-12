"""Spare footage (founder ruling 2026-12-12): the most generous handles the disk allows; an existing route keeps its
plates' handles (surgical first) and only steps down."""
import json
from collections import namedtuple

from studio.engine import layers as LY

Usage = namedtuple("Usage", "total used free")
GB = 1024 ** 3


def _fake(monkeypatch, free_gb):
    # the plates' size grows with the handles: 1 GB base, +0.1 GB per clip second, +0.2 GB per still second
    monkeypatch.setattr(LY, "plate_spec", lambda plan, i: None)
    monkeypatch.setattr(LY, "remaining_layers_bytes", lambda *a, **k: (
        int((1 + 0.1 * LY.HANDLE_CLIP_MAX_S + 0.2 * LY.HANDLE_STILL_S) * GB), {}))
    return lambda p: Usage(0, 0, int(free_gb * GB))


def test_a_new_route_takes_the_most_generous_rung_that_fits(monkeypatch, tmp_path):
    plan = {"shots": [{}]}
    got = LY.fit_handles(plan, tmp_path, {}, None, min_free_gb=10, disk_usage=_fake(monkeypatch, 17))
    assert (got["clip_s"], got["still_s"], got["fits"]) == (30.0, 10.0, True)        # 6 GB fits in 7
    got = LY.fit_handles(plan, tmp_path, {}, None, min_free_gb=10, disk_usage=_fake(monkeypatch, 14.6))
    assert (got["clip_s"], got["still_s"]) == (15.0, 10.0)                            # 4.5 GB
    got = LY.fit_handles(plan, tmp_path, {}, None, min_free_gb=10, reserve=1 * GB,
                         disk_usage=_fake(monkeypatch, 14.6))
    assert (got["clip_s"], got["still_s"]) == (15.0, 1.0)                             # the sound stage kept aside
    got = LY.fit_handles(plan, tmp_path, {}, None, min_free_gb=10, disk_usage=_fake(monkeypatch, 10.5))
    assert not got["fits"] and (got["clip_s"], got["still_s"]) == (1.0, 1.0)         # check_disk will refuse


def test_an_existing_route_keeps_its_handles_and_only_steps_down(monkeypatch, tmp_path):
    (tmp_path / "layers").mkdir()
    lj = {"fps": 24.0, "plates": [{"kind": "archive_still", "head_frames": 24, "tail_frames": 24},
                                  {"kind": "archive_video", "head_frames": 600, "tail_frames": 120}]}
    (tmp_path / "layers" / "layers.json").write_text(json.dumps(lj), encoding="utf-8")
    assert LY.route_handles(tmp_path) == (30.0, 1.0)                                  # RW: clips 25 s, stills 1 s
    got = LY.fit_handles({"shots": [{}]}, tmp_path, {}, None, min_free_gb=10, disk_usage=_fake(monkeypatch, 40))
    assert (got["clip_s"], got["still_s"]) == (30.0, 1.0)                             # room for more: kept (no re-render)
    lj["handles"] = {"clip_s": 1.0, "still_s": 1.0}
    (tmp_path / "layers" / "layers.json").write_text(json.dumps(lj), encoding="utf-8")
    assert LY.route_handles(tmp_path) == (1.0, 1.0)                                   # its own record wins
