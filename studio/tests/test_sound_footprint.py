"""The sound stage's footprint is judged before it runs (CoS 2026-12-12): its RAM against a cap, its work files and
the page file its RAM would grow against the out drive's floor."""
from collections import namedtuple

import pytest

from studio.engine import render as R
from studio.engine.journal import Journal

Usage = namedtuple("Usage", "total used free")
GB = 1024 ** 3
PLAN = {"frames": 2620 * 24, "fps": 24.0, "fps_rate": "24", "shots": []}       # NFA-sized: 126 M samples


def _run(tmp_path, free_disk_gb, free_ram_gb, cap=12.0):
    return R.sound_preflight(tmp_path, PLAN, Journal(film="fp", out_dir=tmp_path), min_free_gb=10,
                             disk_usage=lambda p: Usage(0, 0, int(free_disk_gb * GB)), free_ram=int(free_ram_gb * GB),
                             cap_gb=cap)


def test_nfa_sized_sound_needs_about_9_gb_of_ram_and_6_of_disk():
    need = R.sound_stage_need(PLAN, free_ram=4 * GB)
    assert 8.0 < need["ram"] / GB < 9.5 and 5.5 < need["disk"] / GB < 6.5 and need["pagefile"] > 4 * GB


def test_it_refuses_at_the_start_what_would_cross_the_floor_part_way(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "drive_letter", lambda p: "C:")
    with pytest.raises(R.Refused, match="under its 10 GB floor"):
        _run(tmp_path, free_disk_gb=16.5, free_ram_gb=3.3)           # NFA at 07:19: 5.9 work + 5.2 page file
    ev = _run(tmp_path, free_disk_gb=16.5, free_ram_gb=12.0)          # enough RAM: no page file growth
    assert ev["pagefile_gb"] == 0


def test_a_sound_stage_over_the_ram_cap_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "drive_letter", lambda p: "C:")
    monkeypatch.delenv("DOCUMENT_SOUND_RAM_CAP_GB", raising=False)
    with pytest.raises(R.Refused, match="over the 6 GB cap"):
        _run(tmp_path, free_disk_gb=100, free_ram_gb=30, cap=6.0)
