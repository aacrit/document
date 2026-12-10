"""Founder waivers of named score and A60 lints (score_waivers, rulings of 2026-12-10 for RW and MS): a matching
waiver turns a binding failure into a warning with a decision; anything unmatched or malformed still refuses."""

from studio.engine import journal as J
from studio.engine import render as R

W = {"by": "founder", "date": "2026-12-10", "ruling": "Waive all 5"}


def _plan(*ws):
    return {"score_waivers": [dict(W, **w) for w in ws]}


def test_a_waiver_names_its_rule_and_unit_exactly():
    plan = _plan({"rule": "bed-breathing", "unit": "bed-s8c-lima"}, {"rule": "gap-lift", "unit": "gap@367.2"})
    assert R.score_waiver(plan, "bed-breathing", "bed-s8c-lima", {})[0]["unit"] == "bed-s8c-lima"
    assert R.score_waiver(plan, "bed-breathing", "bed-n4-the-charter", {}) == (None, None)
    assert R.score_waiver(plan, "gap-lift", "gap@367.2", {})[0] is not None
    assert R.score_waiver(plan, "gap-lift", "gap@367.3", {})[0] is None
    assert R.score_waiver(plan, "bed-low-end", "bed-s8c-lima", {})[0] is None


def test_a_waiver_without_the_founders_ruling_waives_nothing():
    plan = {"score_waivers": [{"rule": "bed-breathing", "unit": "x", "by": "cos", "ruling": "ok"},
                              {"rule": "bed-breathing", "unit": "x", "by": "founder"}]}
    w, near = R.score_waiver(plan, "bed-breathing", "x", {})
    assert w is None and "by: founder" in near


def test_a_silence_tail_waiver_covers_only_the_cuts_it_lists_and_no_shorter():
    plan = _plan({"rule": "silence-tail", "unit": "music@360.3,909.8,1075.9", "measured_s": [0.7, 1.1, 1.1]})
    cuts = [{"at_s": 360.1, "tail_s": 0.7}, {"at_s": 909.9, "tail_s": 1.0}, {"at_s": 1075.9, "tail_s": 1.1}]
    assert R.score_waiver(plan, "silence-tail", "music", {"cuts": cuts})[0] is not None
    w, near = R.score_waiver(plan, "silence-tail", "music", {"cuts": cuts + [{"at_s": 40.0, "tail_s": 1.0}]})
    assert w is None and "40.0" in near
    w, near = R.score_waiver(plan, "silence-tail", "music", {"cuts": [{"at_s": 360.3, "tail_s": 0.3}]})
    assert w is None and "shorter" in near
    one = _plan({"rule": "silence-tail", "unit": "music@38.4", "measured_s": 1.2})
    assert R.score_waiver(one, "silence-tail", "music", {"cuts": [{"at_s": 38.4, "tail_s": 1.2}]})[0] is not None


def test_a_waived_lint_is_a_warning_with_a_decision_and_an_unwaived_one_is_not(tmp_path):
    j = J.Journal(film="waiver-test", out_dir=tmp_path)
    plan = _plan({"rule": "bed-low-end", "unit": "tail-a60-the-last-g"})
    c = {"rule": "bed-low-end", "ok": False, "unit": "tail-a60-the-last-g", "evidence": {"share": 0.79}}
    assert R._waived_lint(j, plan, c, "8.5")
    assert not R._waived_lint(j, plan, dict(c, unit="other"), "8.5")
    evs = J.read(j.path)
    lint = [e for e in evs if e["kind"] == "lint"]
    assert len(lint) == 1 and lint[0]["severity"] == "warn" and lint[0]["evidence"]["waiver"]["ruling"] == "Waive all 5"
    assert any(e["kind"] == "decision" and e.get("who") == "founder" for e in evs)
