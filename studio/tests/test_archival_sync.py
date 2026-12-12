"""archival-sync (CoS 2026-12-12): an archival line and the picture of its own reel share the reel's time."""
from studio.engine import render as R


def _shot(**k):
    return dict({"id": "4.3", "kind": "archive_video", "asset": "R", "start_s": 846.1534, "in_s": 10.05,
                 "out_s": 18.38}, **k)


def _line(**k):
    return dict({"id": "V-02", "archival_audio": True, "clip": "R", "start_s": 846.0134, "in_s": 9.91,
                 "out_s": 18.05}, **k)


def _lints(shots, lines):
    got = []
    R.archival_sync_lint(lambda rule, ok, **k: got.append((rule, ok, k.get("evidence"))), shots, lines, 29.97)
    return [(r, ok, e) for r, ok, e in got if r == "archival-sync"]


def test_a_pre_lap_on_the_same_reel_time_is_in_sync():
    (r,) = _lints([_shot()], [_line()])                  # RW 4.3: the line starts 0.14 s early with the reel 0.14 s earlier
    assert r[1] and r[2]["mismatch_frames"] == 0


def test_a_picture_trim_that_left_the_line_behind_is_refused():
    (r,) = _lints([_shot(in_s=10.25)], [_line()])        # the picture moved 0.2 s, the line did not
    assert not r[1] and abs(r[2]["mismatch_frames"] - 5.99) < 0.05


def test_a_declared_founder_nudge_is_allowed_exactly():
    (r,) = _lints([_shot()], [_line(start_s=846.0134 + 6 / 29.97, sync_nudge_frames=6)])
    assert r[1]
    (r,) = _lints([_shot()], [_line(start_s=846.0134 + 6 / 29.97)])
    assert not r[1]


def test_another_reel_or_no_overlap_is_not_judged():
    assert _lints([_shot(asset="OTHER")], [_line()]) == []
    assert _lints([_shot(start_s=900.0)], [_line()]) == []
