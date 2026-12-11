"""A19 refined (founder ruling 2026-12-11, Not a Free Agent, "Waive 5, fix the 2"): a synthetic reading may carry the
founder's voice-clean waiver; voice-clean still measures it and journals a warning naming the ruling."""

from __future__ import annotations

import numpy as np

from studio.engine import render as R


class _Rec:
    def __init__(self):
        self.lints, self.decisions = [], []

    def lint(self, rule, passed, **kw):
        self.lints.append(dict(kw, rule=rule, passed=passed))

    def decision(self, stage, what, why, **kw):
        self.decisions.append(dict(kw, what=what, why=why))


def _noisy_reading():
    """A reading whose cleanup record fails voice-clean only (the floor after levelling over -80 dBFS)."""
    ln = {"id": "V:R-X", "kind": "testimony", "read_by": "v-01", "text": "one two three four five six"}
    rng = np.random.default_rng(5)
    n = int(3.0 * R.AUDIO_RATE)
    t = np.arange(n) / R.AUDIO_RATE
    x = rng.standard_normal(n) * 10 ** (-90 / 20)
    x = x + ((t % 1.0) < 0.6) * 0.2 * np.sin(2 * np.pi * 150 * t) * (1 + 0.3 * np.sin(2 * np.pi * 3 * t))
    _, _, rec = R.process_take(x.astype(np.float32), ln, None, None)
    a = rec["cleaned"]["after"]
    rec["cleaned"]["after"] = dict(a, floor_dbfs=-40.0 - (rec["level"] or 0.0))     # force the floor over the limit
    return ln, rec


W = {"by": "founder", "date": "2026-12-11", "ruling": "Waive 5, fix the 2"}


def test_an_unwaived_noisy_reading_is_refused():
    ln, rec = _noisy_reading()
    j = _Rec()
    unclean, _ = R.journal_take(j, ln, rec, draft=False)
    assert any("voice-clean" in u for u in unclean)
    assert any(x["rule"] == "voice-clean" and x["severity"] == "block" and not x["passed"] for x in j.lints)


def test_a_founder_waiver_on_a_reading_journals_a_warning_and_refuses_nothing():
    ln, rec = _noisy_reading()
    j = _Rec()
    unclean, _ = R.journal_take(j, dict(ln, voice_clean_waiver=W), rec, draft=False)
    vc = [x for x in j.lints if x["rule"] == "voice-clean"]
    assert vc and all(x["severity"] == "warn" for x in vc)
    assert not any("voice-clean" in u for u in unclean)          # voice-clean is waived; other lints still bind
    assert any("waived by the founder" in d["what"] for d in j.decisions)


def test_only_a_well_formed_founder_waiver_waives_a_reading():
    ln, rec = _noisy_reading()
    for bad in ({"by": "cos", "date": "2026-12-11", "ruling": "fine"}, {"by": "founder", "date": "today", "ruling": "x"}, "yes"):
        j = _Rec()
        unclean, _ = R.journal_take(j, dict(ln, voice_clean_waiver=bad), rec, draft=False)
        assert any("voice-clean" in u for u in unclean), bad
        assert any(x["rule"] == "voice-clean-waiver" and x["severity"] == "block" for x in j.lints)
