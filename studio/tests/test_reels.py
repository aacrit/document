"""Muted reel tracks (founder 2026-12-12): each muted clip's own sound, cut to its plate, beside the stems, never in
the mix; an enabled one is a declared founder edit at finish."""
from __future__ import annotations

import json

import numpy as np
import soundfile as sf

from studio.engine import reels as RL
from studio.engine.journal import Journal

SR = 48000
FPS = 24.0


def _plan():
    def clip(sid, mode, audio=True):
        return {"id": sid, "kind": "archive_video", "sound": {"mode": mode}, "in_s": 10.0, "f0": 0, "f1": 48,
                "_video": {"probe": {"has_audio": audio}}, "_item": {"_path": f"{sid}.mp4"}}
    return {"fps": FPS, "fps_rate": "24", "shots": [clip("A", "mute"), clip("B", "own"), clip("C", "mute", audio=False),
                                                    {"id": "S", "kind": "archive_still"}]}


def _layers():
    def plate(sid, head):
        return {"shot": sid, "file": f"plates/{sid}.0123456789abcdef.mov", "frames": head + 48 + 24, "fps": FPS,
                "plate_in": head, "record_frames": 48, "source": {"plate_frame_0_s": 10.0 - head / FPS}}
    return {"plates": [plate("A", 240), plate("B", 24), plate("C", 24), {"shot": "S", "file": "plates/S.mov",
                                                                         "frames": 72, "plate_in": 24, "record_frames": 48}]}


def test_only_a_muted_clip_with_sound_gets_a_reel_cut_to_its_plate():
    recs = RL.reel_records(_plan(), _layers())
    assert [r["shot"] for r in recs] == ["A"]
    r = recs[0]
    assert r["from_s"] == 0.0 and r["frames"] == 312 and r["plate_in"] == 240


def test_the_reel_file_is_the_reel_at_each_plate_frame_and_stays_out_of_the_mix(tmp_path):
    (tmp_path / "layers").mkdir()
    (tmp_path / "layers" / "layers.json").write_text(json.dumps(_layers()), encoding="utf-8")
    (tmp_path / "stems").mkdir()
    sj0 = {"beds": [], "regions": [], "lines": [], "files": {}, "length_samples": 100}
    (tmp_path / "stems" / "stems.json").write_text(json.dumps(sj0), encoding="utf-8")

    def reel_audio(path, a, b, channels=2):                   # the reel's sound at time t is t / 100
        n = int(round((b - a) * SR))
        return np.repeat(((a + np.arange(n) / SR) / 100.0)[:, None], 2, axis=1).astype(np.float32)

    recs = RL.write(tmp_path, _plan(), Journal(film="reels-test", out_dir=tmp_path), gain_db=0.0,
                    reel_audio=reel_audio)
    x, sr = sf.read(str(tmp_path / "stems" / recs[0]["file"]), dtype="float32", always_2d=True)
    assert sr == SR and len(x) == int(312 * SR / FPS)
    k = 240                                                   # the plate frame shown at the record in: reel 10.0 s
    assert abs(x[int(k * SR / FPS), 0] - 0.10) < 1e-4
    sj = json.loads((tmp_path / "stems" / "stems.json").read_text(encoding="utf-8"))
    assert [r["shot"] for r in sj["reels"]] == ["A"] and sj["reels"][0]["enabled"] is False
    assert sj["beds"] == [] and sj["regions"] == [] and sj["lines"] == []          # never in the mix's own lists


def test_an_enabled_reel_is_a_declared_edit_and_a_disabled_one_is_not():
    sj = {"reels": [{"shot": "A", "file": "reels/reel-A.wav"}]}
    item = {"track": 9, "file": "C:/r/stems/reels/reel-A.wav", "record_in": 100, "duration": 48}
    on = {"timeline": {"audio": [item], "tracks": [{"kind": "audio", "index": 9, "enabled": True}]}}
    off = {"timeline": {"audio": [item], "tracks": [{"kind": "audio", "index": 9, "enabled": False}]}}
    assert RL.enabled_spans(on, sj) == [{"start_frame": 100, "end_frame": 148, "shot": "A",
                                         "what": "the founder enabled A's reel sound"}]
    assert RL.enabled_spans(off, sj) == []
    assert RL.enabled_spans({"timeline": {"audio": [dict(item, enabled=False)], "tracks": []}}, sj) == []
