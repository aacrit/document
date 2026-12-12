"""D: is failing and never read (founder 2026-12-05): another film's score registry may still name D: files; the
reuse check skips them without a stat()."""
from pathlib import Path

from studio.engine import score as SC


def test_a_path_on_d_is_never_read_unless_the_drive_is_switched_on(monkeypatch):
    monkeypatch.delenv("VOID_D_DRIVE", raising=False)
    assert not SC._off_d(Path("D:/document-media/x.wav")) and not SC._off_d("d:/x.wav")
    assert SC._off_d(Path("C:/x.wav"))
    monkeypatch.setenv("VOID_D_DRIVE", "on")
    assert SC._off_d("D:/x.wav")


def test_reuse_check_never_stats_a_d_path(monkeypatch, tmp_path):
    monkeypatch.delenv("VOID_D_DRIVE", raising=False)
    seen = []
    real = Path.exists

    def exists(self, *a, **k):
        seen.append(str(self))
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "exists", exists)
    reg = [{"slug": "other", "screenplay": Path("D:/document-work/other/screenplay.json"), "from": "test"}]
    SC.reuse_check(tmp_path, {"slug": "me"}, reg, mine=[])
    assert not [p for p in seen if p.upper().startswith("D:")]
