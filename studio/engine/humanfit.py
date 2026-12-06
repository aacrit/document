"""RH-11: fit a human narrator's read into a film, from its timing alone (the recording hub design, section 6).

The read leads and the picture follows. The founder's approved takes are known to the engine only by a timing
manifest (narrator.TIMING_SCHEMA: per line the take's sha256, the text sha256 it was read against, its length, its
voiced extent and its word times). Their audio never leaves the laptop: no take enters the repo, an Actions run or a
render's output folder from here.

    python -m studio.engine.humanfit timing <export.json> <film dir> [--screenplay <file>] [--out <file>] [--verify]
        the timing manifest from the hub's film export (rh-film-export/1), written to the film's
        audio/voice.founder.json by default; --verify re-hashes every take against the export
    python -m studio.engine.humanfit fit <film dir> [--screenplay <file>] [--timing <file>] --out <file> --report <file>
        the screenplay re-timed to the read: the narrator becomes the human voice (three-state credit), --fit-voices
        places every line at max(its start, the previous voice's end + 0.8 s) and grows the owning shot (render.fit_voices;
        audio is never trimmed or sped up), and each narration line's captions are re-timed to the founder's own words.
        Writes a NEW screenplay (never the film's screenplay.json) and a fit report: runtime before and after, the shots
        that grew, voice over black (the P0), the score cues and moments that moved, and the caption changes.

Nothing here renders, synthesises or loads a model.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path

from studio.engine import captions as CAP
from studio.engine import journal as J
from studio.engine import motion as M
from studio.engine import narrator as NR
from studio.engine import render as R

DEFAULT_TIMING = "audio/voice.founder.json"
HUMAN_WAV_DIR = "audio/narration/founder"       # where the laptop build places the takes (phase 2); never committed
DIP_HOLD_EXCEPTION_MAX_FRAMES = R.DIP_HOLD_EXCEPTION_MAX_FRAMES


class FitError(RuntimeError):
    """The read cannot be fitted as asked."""


# --------------------------------------------------------------------------
# The timing manifest from the hub's export
# --------------------------------------------------------------------------

def narration_lines(play: dict) -> list[dict]:
    return [ln for part in play.get("parts", []) for ln in part.get("lines", []) if ln.get("kind") == "narration"]


def room_tone(path: Path, highpass_hz: float = 80.0) -> dict:
    """A session's room tone (the hub's open tone): its main channel, high-passed at ``highpass_hz`` (the founder's
    ruling measures the room after the high-pass), the first and last half second left out. The room tone is the
    median power of its 20 ms frames (the steady floor: a chair or a breath in the tone is an event, not the room);
    the RMS and the p90 are kept beside it."""
    import numpy as np
    import soundfile as sf
    x, sr = sf.read(str(path), dtype="float64", always_2d=True)
    x = x[:, 0]
    x = x[int(0.5 * sr): max(int(0.5 * sr) + 1, len(x) - int(0.5 * sr))]
    X = np.fft.rfft(x)
    X[: int(highpass_hz * len(x) / sr) + 1] = 0
    y = np.fft.irfft(X, len(x))
    n = int(R.CLEAN_FRAME_S * sr)
    k = max(1, len(y) // n)
    db = 10 * np.log10(np.maximum((y[: k * n].reshape(k, n) ** 2).mean(axis=1), 1e-20))
    return {"median_dbfs": round(float(np.median(db)), 2), "p90_dbfs": round(float(np.percentile(db, 90)), 2),
            "rms_dbfs": round(float(10 * np.log10(max(float(np.mean(y ** 2)), 1e-20))), 2)}


def sessions_from(export_dir: Path) -> dict | None:
    """The session record for the timing manifest: each session's id and room tone (from the hub's tone files,
    ``tone.<session>.open.wav``), and the loudest of them as the session's room tone (the conservative one). Only
    numbers and ids leave: never a file name."""
    tones = sorted(Path(export_dir).glob("tone.*.open.wav"))
    if not tones:
        return None
    per = {}
    for t in tones:
        sid = t.name.split(".")[1]
        per[sid] = room_tone(t)
    worst = max(per, key=lambda k: per[k]["median_dbfs"])
    return {"id": worst if len(per) == 1 else ",".join(sorted(per)), "room_tone_dbfs": per[worst]["median_dbfs"],
            "room_tone_by_session": per,
            "measured": "the hub's open tone, main channel, high-passed at 80 Hz: the median power of its 20 ms frames "
                        "(RMS and p90 kept beside it); the loudest session's when there are several"}


def headers_from(export: dict, verify: bool = False) -> dict[str, dict]:
    """Each take's true length from its WAV header (read on the laptop only), and with ``verify`` its sha256 against
    the export's."""
    import soundfile as sf
    out = {}
    for r in export.get("lines") or []:
        p = Path(r["wav"])
        info = sf.info(str(p))
        out[r["id"]] = {"frames": int(info.frames), "sample_rate": int(info.samplerate), "channels": int(info.channels)}
        if verify and NR.sha256_path(p) != r["wav_sha256"]:
            raise FitError(f"{r['id']}: the take's sha256 is not the export's (it changed after approval)")
    return out


def write_timing(export_path: Path, film: Path, screenplay: Path | None = None, out: Path | None = None,
                 verify: bool = False) -> tuple[Path, dict]:
    export = json.loads(Path(export_path).read_text(encoding="utf-8"))
    sp = Path(screenplay) if screenplay else Path(film) / "screenplay.json"
    play = json.loads(sp.read_text(encoding="utf-8"))
    freeze = export.get("freeze") or {}
    sha = hashlib.sha256(sp.read_bytes()).hexdigest()
    if freeze.get("script_sha256") and freeze["script_sha256"] != sha:
        raise FitError(f"the export was frozen on script {freeze['script_sha256'][:12]}; {sp.name} is {sha[:12]}")
    doc = NR.timing_from_export(export, narration_lines(play), headers=headers_from(export, verify),
                                session=sessions_from(Path(export_path).parent))
    target = Path(out) if out else Path(film) / DEFAULT_TIMING
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
    return target, doc


# --------------------------------------------------------------------------
# The timeline, measured
# --------------------------------------------------------------------------

def shot_spans(play: dict, film: Path) -> list[dict]:
    """Every shot's {id, kind, part, start, end, transition_in}, in film seconds, clip lengths derived as
    build_plan derives them (a clip with no out point takes its ledger's)."""
    assets = None
    out = []
    for part in play.get("parts", []):
        for sh in part.get("shots", []):
            a = float(sh["start_s"])
            if sh.get("kind") == "archive_video" and ("in_s" not in sh or "out_s" not in sh):
                if assets is None:
                    assets = R.load_ledgers(film, play)
                item = assets.get(sh.get("asset"), {})
                in_s = float(sh.get("in_s", item.get("in_s", 0.0)))
                out_s = float(sh.get("out_s", item.get("out_s", in_s + float(sh.get("dur_s", 0.0)))))
                d = out_s - in_s
            elif sh.get("kind") == "archive_video":
                d = float(sh["out_s"]) - float(sh["in_s"])
            else:
                d = float(sh.get("dur_s", 0.0))
            out.append({"id": sh["id"], "kind": sh.get("kind"), "part": part["id"], "start": a, "end": a + d,
                        "transition_in": sh.get("transition_in") or {}})
    return sorted(out, key=lambda s: s["start"])


def runtime_s(play: dict, film: Path) -> float:
    return round(max(s["end"] for s in shot_spans(play, film)), 4)


def voice_over_black(play: dict, film: Path, fps: float, lengths: dict | None = None) -> list[dict]:
    """A55 (P0, founder 2026-10-18), measured on the timeline alone: every voice line heard over a black or card shot
    (render.BLACK_KINDS), or over a dip's own black hold longer than a few frames, with the seconds."""
    voice = [(v["start"], v["start"] + v["dur"], v["id"]) for v in R.voice_lines(play, film, lengths)]
    out = []

    def hits(a, b):
        return [(i, round(min(b, y) - max(a, x), 3)) for x, y, i in voice if x < b - 1e-9 and y > a + 1e-9]

    for s in shot_spans(play, film):
        if s["kind"] in R.BLACK_KINDS:
            for i, d in hits(s["start"], s["end"]):
                if d > 1e-3:
                    out.append({"shot": s["id"], "kind": s["kind"], "line": i, "overlap_s": d})
        ti = s["transition_in"]
        if ti.get("type") == "dip":
            hold = M.dip_hold_s(float(ti.get("s", 0)), fps=fps)
            if round(hold * fps) > DIP_HOLD_EXCEPTION_MAX_FRAMES:
                for i, d in hits(s["start"] - hold / 2, s["start"] + hold / 2):
                    out.append({"shot": s["id"], "kind": "dip", "line": i, "overlap_s": d})
    return out


# --------------------------------------------------------------------------
# The fit
# --------------------------------------------------------------------------

def human_screenplay(play: dict, timing_rel: str = DEFAULT_TIMING) -> dict:
    """The screenplay with its narrator the founder's read: the narrator cast voice becomes the human one (its
    three-state credit, its timing manifest), each narration line points at where the laptop build places its take,
    and a film narrator_eq is dropped (A38 is not applied to a human voice). Readings keep their computer voices."""
    play = copy.deepcopy(play)
    voices = (play.setdefault("cast", {})).setdefault("voices", [])
    nid = next((ln.get("read_by") for ln in narration_lines(play) if ln.get("read_by")), "v-narrator")
    human = dict(NR.HUMAN_NARRATOR, id=nid, timing=timing_rel)
    for i, v in enumerate(voices):
        if v.get("id") == nid:
            voices[i] = human
            break
    else:
        voices.insert(0, human)
    play.pop("narrator_eq", None)
    for ln in narration_lines(play):
        ln["read_by"] = nid
        ln["wav"] = f"{HUMAN_WAV_DIR}/{NR.safe_name(ln['id'])}.wav"
    return play


_NULL_PREFIX = re.compile(r"^null\s+")


def caption_groups(play: dict) -> dict[str, list[dict]]:
    """Each narration line's caption cues (``ref`` the line's id, then ``<id>-2``, ``<id>-3`` for a split), in order."""
    ids = {ln["id"] for ln in narration_lines(play)}
    all_ids = {x["id"] for p in play.get("parts", []) for x in p.get("lines", []) + p.get("text", []) if "id" in x}
    out: dict[str, list[dict]] = {}
    for c in play.get("subtitle_source", []):
        ref = str(c.get("ref") or "")
        base = ref if ref in ids else None
        if base is None and ref not in all_ids:
            m = re.fullmatch(r"(.+)-(\d+)", ref)
            if m and m.group(1) in ids:
                base = m.group(1)
        if base is not None:
            out.setdefault(base, []).append(c)
    for k in out:
        out[k].sort(key=lambda c: float(c["start_s"]))
    return out


_CLAUSE_END = re.compile(r"[.,;:?!]['\")\]]*$")


def cut_words(tokens: list[str], words: list[dict], S: float, a: float, b: float) -> list[dict]:
    """One human line's captions cut from its words (GRAMMAR 10; design section 3): the printed tokens, timed by the
    founder's own word times (a token and its word share an index), grouped greedily into cues of at most two lines
    of captions.LINE_CHARS and at most captions.MAX_CUE_S, a cue breaking after a clause's last word when one is
    among its last four. The first cue starts with the line (``S``, the placed take's start), each later one at its
    first word; each ends where the next starts (never past MAX_CUE_S), the last with the placed take (``b``)."""
    at = lambda t: round(S + float(t) - a, 4)                       # noqa: E731
    fits = lambda toks: len(CAP.wrap(" ".join(toks))) <= CAP.MAX_LINES   # noqa: E731
    groups, cur = [], []
    for i, tok in enumerate(tokens):
        cand = cur + [i]
        too_long = cur and at(words[i]["end_s"]) - (S if not groups else at(words[cur[0]]["start_s"])) > CAP.MAX_CUE_S
        if cur and (not fits([tokens[j] for j in cand]) or too_long):
            cut = len(cur)
            for k in range(len(cur) - 1, max(0, len(cur) - 4) - 1, -1):
                if k + 1 < len(cur) and _CLAUSE_END.search(tokens[cur[k]]):
                    cut = k + 1
                    break
            groups.append(cur[:cut])
            cur = cur[cut:] + [i]
        else:
            cur = cand
    if cur:
        groups.append(cur)

    def span(gs, k):                                                 # a group's time as cut: its start to the next's
        s0 = S if k == 0 else at(words[gs[k][0]]["start_s"])
        s1 = at(words[gs[k + 1][0]]["start_s"]) if k + 1 < len(gs) else round(S + (b - a), 4)
        return s0, s1

    # a cue under captions.MIN_CUE_S joins a neighbour when the two still fit two lines and MAX_CUE_S
    k = 0
    while len(groups) > 1 and k < len(groups):
        s0, s1 = span(groups, k)
        if s1 - s0 >= CAP.MIN_CUE_S:
            k += 1
            continue
        for j in (k - 1, k + 1):
            if 0 <= j < len(groups):
                lo, hi = min(j, k), max(j, k)
                merged = groups[lo] + groups[hi]
                trial = groups[:lo] + [merged] + groups[hi + 1:]
                m0, m1 = span(trial, lo)
                if fits([tokens[i] for i in merged]) and m1 - m0 <= CAP.MAX_CUE_S:
                    groups = trial
                    k = 0
                    break
        else:
            # no merge fits: move the boundary instead, a few of the neighbour's words into the short cue, when both
            # then hold at least MIN_CUE_S and fit
            moved = False
            for m in range(1, 5):
                for j in (k - 1, k + 1):
                    if not 0 <= j < len(groups) or len(groups[j]) <= m:
                        continue
                    trial = list(groups)
                    if j < k:
                        trial[j], trial[k] = groups[j][:-m], groups[j][-m:] + groups[k]
                    else:
                        trial[k], trial[j] = groups[k] + groups[j][:m], groups[j][m:]
                    spans_ = [span(trial, i) for i in (j, k)]
                    if all(CAP.MIN_CUE_S <= y - x <= CAP.MAX_CUE_S for x, y in spans_) and                             all(fits([tokens[i] for i in trial[i2]]) for i2 in (j, k)):
                        groups, moved = trial, True
                        break
                if moved:
                    break
            k = 0 if moved else k + 1
    starts = [S] + [at(words[g[0]]["start_s"]) for g in groups[1:]]
    out = []
    for k, g in enumerate(groups):
        # the last cue holds to the end of the take, and at least MIN_CUE_S (retime_captions ends it before any next cue)
        end = starts[k + 1] if k + 1 < len(groups) else max(round(S + (b - a), 4), round(starts[k] + CAP.MIN_CUE_S, 4))
        end = min(end, round(starts[k] + CAP.MAX_CUE_S, 4))
        out.append({"start_s": starts[k], "end_s": end, "en": "\n".join(CAP.wrap(" ".join(tokens[j] for j in g)))})
    return out


def retime_captions(play: dict, timing: dict) -> list[dict]:
    """Each human narration line's captions cut again from the founder's own words (cut_words), so the caption says
    what was said when it was said (design section 3). The line's old cues (``<id>``, ``<id>-2``, ...) are replaced in
    place by the new ones, named the same way. A line whose printed words do not match its take's word for word keeps
    its cues, moved with it, and is reported. A stray "null " that began an old cue's text (a screenplay build defect)
    is gone with it. Returns the changes, one per line."""
    rows = timing.get("lines") or {}
    lines = {ln["id"]: ln for ln in narration_lines(play)}
    changes = []
    replace: dict[int, list[dict]] = {}
    drop: set[int] = set()
    for lid, cues in caption_groups(play).items():
        rec = rows.get(lid)
        if not rec or not rec.get("words"):
            continue
        ln = lines[lid]
        tokens = str(ln.get("text") or "").split()
        words = rec["words"]
        before = [{"ref": c.get("ref"), "start_s": c["start_s"], "end_s": c["end_s"], "en": c.get("en")} for c in cues]
        nulls = [c.get("ref") for c in cues if _NULL_PREFIX.match(str(c.get("en") or ""))]
        if len(tokens) != len(words):
            changes.append({"line": lid, "words_matched": False, "printed_words": len(tokens), "take_words": len(words),
                            "before": before, "after": before, "null_prefix_fixed": []})
            continue
        a, b = NR.placed_span(rec)
        new = cut_words(tokens, words, float(ln["start_s"]), a, b)
        for k, c in enumerate(new):
            c["ref"] = lid if k == 0 else f"{lid}-{k + 1}"
        idx = [play["subtitle_source"].index(c) for c in cues]
        replace[idx[0]] = [{"ref": c["ref"], "start_s": c["start_s"], "end_s": c["end_s"], "en": c["en"]} for c in new]
        drop |= set(idx[1:])
        changes.append({"line": lid, "words_matched": True, "before": before, "after": replace[idx[0]],
                        "null_prefix_fixed": nulls})
    subs = []
    for i, c in enumerate(play.get("subtitle_source", [])):
        if i in replace:
            subs += replace[i]
        elif i not in drop:
            subs.append(c)
    play["subtitle_source"] = subs
    # nothing may overlap: a cue ends before the next cue of any kind starts
    order = sorted(subs, key=lambda c: (float(c["start_s"]), str(c.get("ref"))))
    for x, y in zip(order, order[1:]):
        if float(x["end_s"]) > float(y["start_s"]):
            x["end_s"] = round(float(y["start_s"]), 4)
    return changes


def unheard(play: dict, film: Path, lengths: dict | None = None) -> list[str]:
    """The voice lines the fit cannot measure: no human timing, no WAV on this machine, no stand-in length. A fit
    that left them out would place other voices over them, so it refuses."""
    timing = R.human_timing(play, film)
    out = []
    for p in play.get("parts", []):
        for ln in p.get("lines", []):
            if ln.get("kind") not in R.VOICE_KINDS or R.archival_span(ln):
                continue
            if R.human_line_seconds(timing, ln) is None and not R.voice_wav(film, ln).exists() \
                    and ln["id"] not in (lengths or {}):
                out.append(ln["id"])
    return out


def fit(film: Path, *, screenplay: Path | None = None, timing: Path | None = None, journal_dir: Path | None = None,
        lengths: dict[str, float] | None = None, lengths_source: str | None = None) -> tuple[dict, dict]:
    """The film's screenplay re-timed to the human read, and the fit report. ``film`` is the film's folder (its
    ledgers, its testimony WAVs); the screenplay read is ``screenplay`` or its screenplay.json; the timing manifest
    is ``timing`` or the film's audio/voice.founder.json."""
    film = Path(film)
    sp = Path(screenplay) if screenplay else film / "screenplay.json"
    src = json.loads(sp.read_text(encoding="utf-8"))
    tpath = Path(timing) if timing else film / DEFAULT_TIMING
    try:
        rel = tpath.resolve().relative_to(film.resolve()).as_posix()
    except ValueError:
        raise FitError(f"the timing manifest must sit inside the film folder ({tpath})")
    tdoc = json.loads(tpath.read_text(encoding="utf-8"))
    play = human_screenplay(src, rel)
    nv = R.narrator_voice(play)
    problems = NR.narrator_problems(nv) + NR.disclosure_problems(nv) + NR.timing_problems(tdoc, narration_lines(play))
    if problems:
        raise FitError("; ".join(problems[:10]))

    lengths = {k: float(v) for k, v in (lengths or {}).items()}
    gone = unheard(play, film, lengths)
    if gone:
        raise FitError(f"{len(gone)} voice lines have no WAV on this machine and no stand-in length "
                       f"({', '.join(gone[:8])}): mount the media drive, or pass --lengths")
    by_id = {ln["id"]: ln for p in play["parts"] for ln in p.get("lines", [])}
    stood_in = sorted(k for k in lengths if k in by_id and k not in (tdoc.get("lines") or {})
                      and not R.voice_wav(film, by_id[k]).exists())
    jdir = Path(journal_dir) if journal_dir else Path(tempfile.mkdtemp(prefix="humanfit-"))
    j = J.Journal(film=film.name, kind="fit", directory=jdir, timings=jdir / "timings.jsonl")
    fitted = R.fit_voices(play, film, j, lengths=lengths)
    # A55 (P0): a line that now runs into a black or card shot holds the picture before it, keeping the film's own
    # lead-out before that cut (measured on the screenplay as it was)
    fitted, holds = R.hold_before_black(fitted, film, j, lead=lead_outs(src, film, lengths), lengths=lengths)
    captions = retime_captions(fitted, tdoc)
    report = fit_report(src, play, fitted, film, tdoc, J.read(j.path), captions, lengths)
    report["holds_before_black"] = holds
    report["stand_in_lengths"] = {"lines": stood_in, "source": lengths_source,
                                  "why": "these voice lines' WAVs are not on this machine; their lengths stood in, "
                                         "and the fit is re-run with the WAVs before phase 2"} if stood_in else None
    report["journal"] = j.path.name
    return fitted, report


def lead_outs(play: dict, film: Path, lengths: dict | None = None) -> dict[str, float]:
    """Each black or card shot's lead-out as the film has it: from the end of the last voice heard before the cut
    to the cut."""
    vl = R.voice_lines(play, film, lengths)
    out = {}
    for s in shot_spans(play, film):
        if s["kind"] in R.BLACK_KINDS:
            ends = [v["start"] + v["dur"] for v in vl if v["start"] + v["dur"] <= s["start"] + 1e-6]
            if ends:
                out[s["id"]] = round(s["start"] - max(ends), 4)
    return out


# --------------------------------------------------------------------------
# The report
# --------------------------------------------------------------------------

def _cues(play: dict) -> list[dict]:
    out = [dict(c, _where="music") for c in play.get("music", [])]
    for p in play.get("parts", []):
        out += [dict(c, _where=p["id"]) for c in p.get("cues", [])]
    return out


def fit_report(src: dict, play: dict, fitted: dict, film: Path, timing: dict, events: list[dict],
               captions: list[dict], lengths: dict | None = None) -> dict:
    assets = R.load_ledgers(film, src)
    fps = float(R.master_rate(src, assets)["fps"])
    rt0, rt1 = runtime_s(src, film), runtime_s(fitted, film)
    decisions = [e for e in events if e.get("kind") == "decision" and ("voice-overlap" in str(e.get("why", ""))
                                                                       or e.get("mode") == "hold-before-black")]
    moved = [e for e in decisions if e.get("lengthened_s") is not None]
    unmoved = [e for e in decisions if e.get("lengthened_s") is None]
    grew: dict[str, dict] = {}
    s0 = {s["id"]: s for s in shot_spans(src, film)}
    s1 = {s["id"]: s for s in shot_spans(fitted, film)}
    for e in moved:
        sid = e.get("lengthened") or e.get("shot")
        g = grew.setdefault(sid, {"shot": sid, "kind": (s0.get(sid) or {}).get("kind"), "part": (s0.get(sid) or {}).get("part"),
                                  "grew_s": 0.0, "for_lines": [], "mode": e.get("mode") or "grow"})
        g["grew_s"] = round(g["grew_s"] + float(e["lengthened_s"]), 4)
        g["for_lines"] += list(e.get("lines") or [e.get("unit")])
    for sid, g in grew.items():
        g["for_lines"] = list(dict.fromkeys(g["for_lines"]))
        g["before_s"] = round(s0[sid]["end"] - s0[sid]["start"], 3)
        g["after_s"] = round(s1[sid]["end"] - s1[sid]["start"], 3)

    # the voice lines, before (the film's own takes) and after (the founder's read, as fitted)
    v0 = {v["id"]: v for v in R.voice_lines(src, film, lengths)}
    v1 = {v["id"]: v for v in R.voice_lines(fitted, film, lengths)}
    narr = [ln["id"] for ln in narration_lines(fitted)]
    per_line = []
    for lid in narr:
        a, b = v0.get(lid), v1.get(lid)
        rec = (timing.get("lines") or {}).get(lid) or {}
        per_line.append({"line": lid, "before_start_s": a and round(a["start"], 3), "before_dur_s": a and round(a["dur"], 3),
                         "after_start_s": b and round(b["start"], 3), "after_dur_s": b and round(b["dur"], 3),
                         "longer_by_s": None if not (a and b) else round(b["dur"] - a["dur"], 3),
                         "moved_s": None if not (a and b) else round(b["start"] - a["start"], 3),
                         "raw_floor_dbfs": (rec.get("extent") or {}).get("floor_dbfs")})
    collisions = R.voice_collisions(R.voice_lines(fitted, film, lengths))

    vob0, vob1 = voice_over_black(src, film, fps, lengths), voice_over_black(fitted, film, fps, lengths)

    # the score: every cue and moment whose start or end moved, and how the voice under it moved against it
    c0 = {c["id"]: c for c in _cues(src)}
    lines1 = {x["id"]: x for p in fitted["parts"] for x in p.get("lines", [])}
    lines0 = {x["id"]: x for p in src["parts"] for x in p.get("lines", [])}
    score = []
    for c in _cues(fitted):
        b = c0.get(c["id"])
        if not b:
            continue
        ds, de = round(float(c["start_s"]) - float(b["start_s"]), 4), round(float(c["end_s"]) - float(b["end_s"]), 4)
        if not ds and not de:
            continue
        under = []
        for lid, ln in lines1.items():
            if ln.get("kind") not in R.VOICE_KINDS or lid not in lines0:
                continue
            if float(b["start_s"]) - 1e-6 <= float(lines0[lid]["start_s"]) < float(b["end_s"]):
                drift = round((float(ln["start_s"]) - float(c["start_s"])) - (float(lines0[lid]["start_s"]) - float(b["start_s"])), 3)
                if abs(drift) > 1e-3:
                    under.append({"line": lid, "drift_s": drift})
        score.append({"cue": c["id"], "where": c["_where"], "kind": c.get("kind"), "score_role": c.get("score_role"),
                      "start_before_s": b["start_s"], "start_after_s": c["start_s"], "start_moved_s": ds,
                      "end_before_s": b["end_s"], "end_after_s": c["end_s"], "end_moved_s": de,
                      "stretched_s": round(de - ds, 4),
                      "marks_moment": c.get("marks_moment"),
                      "lines_drifted": under,
                      "needs_refit": abs(de - ds) > 1e-3 or bool(under)})
    m0 = {m["id"]: m for m in src.get("moments", [])}
    moments = [{"moment": m["id"], "start_moved_s": round(float(m["start_s"]) - float(m0[m["id"]]["start_s"]), 4),
                "stretched_s": round((float(m["end_s"]) - float(m["start_s"])) - (float(m0[m["id"]]["end_s"]) - float(m0[m["id"]]["start_s"])), 4)}
               for m in fitted.get("moments", []) if m["id"] in m0
               and (m["start_s"] != m0[m["id"]]["start_s"] or m["end_s"] != m0[m["id"]]["end_s"])]

    # captions: the narration cues cut again from the words; every other cue moved with its own line
    sub0 = {c.get("ref"): c for c in src.get("subtitle_source", [])}
    retimed = {c["line"] for c in captions if c["words_matched"]}
    other = []
    for c in fitted.get("subtitle_source", []):
        r = str(c.get("ref"))
        if r in retimed or re.sub(r"-\d+$", "", r) in retimed or r not in sub0:
            continue
        d = round(float(c["start_s"]) - float(sub0[r]["start_s"]), 4)
        if d:
            other.append({"ref": r, "moved_s": d})
    new_cues = [x for c in captions for x in c["after"]]
    short = [x["ref"] for x in new_cues if x["end_s"] - x["start_s"] < CAP.MIN_CUE_S]
    longest = sorted(grew.values(), key=lambda g: -g["grew_s"])
    heads = timing.get("lines") or {}
    return {
        "schema": "rh11-fit-report/1", "film": src.get("slug") or film.name, "title": src.get("title"),
        "screenplay_in_sha256": hashlib.sha256(json.dumps(src, sort_keys=True).encode()).hexdigest(),
        "timing": {"schema": timing.get("schema"), "takes": len(heads), "complete": timing.get("complete"),
                   "freeze": timing.get("freeze"), "session": timing.get("session"),
                   "placement": timing.get("placement")},
        "narrator": {"before": R.narrator_voice(src), "after": R.narrator_voice(fitted),
                     "class": NR.voice_class(R.narrator_voice(fitted))},
        "gap_s": R.VOICE_GAP_S, "fps": fps,
        "runtime": {"before_s": rt0, "after_s": rt1, "added_s": round(rt1 - rt0, 3),
                    "before": _clock(rt0), "after": _clock(rt1)},
        "narration": {"lines": len(narr), "before_voiced_s": round(sum((x["before_dur_s"] or 0) for x in per_line), 2),
                      "after_voiced_s": round(sum((x["after_dur_s"] or 0) for x in per_line), 2),
                      "raw_floor_over_72": [x["line"] for x in per_line
                                            if x["raw_floor_dbfs"] is not None and x["raw_floor_dbfs"] > R.CLEAN_AUDIBLE_DBFS],
                      "per_line": per_line},
        "shots_grew": longest, "shots_grew_count": len(grew), "insertions": len(moved),
        "lines_not_moved": [{"line": e.get("unit"), "short_by_s": e.get("short_by_s"), "why": e.get("why")} for e in unmoved],
        "collisions_after": collisions,
        "voice_over_black": {"before": vob0, "after": vob1, "after_count": len(vob1),
                             "rule": "A55 P0: no voice over a black or card shot, or a dip's hold longer than "
                                     f"{DIP_HOLD_EXCEPTION_MAX_FRAMES} frames"},
        "score": {"cues_moved": len(score), "needs_refit": [s["cue"] for s in score if s["needs_refit"]],
                  "marks_moment_moved": [s["cue"] for s in score if s["marks_moment"]], "cues": score,
                  "moments_moved": moments,
                  "note": "the cue WAVs are unchanged: a cue that spans an insertion (stretched_s) plays on into the "
                          "longer picture, and a bed's phrases written into the gaps between lines (lines_drifted) no "
                          "longer land in them; the music director reviews every needs_refit cue"},
        "captions": {"lines_recut": len(retimed), "cues_before": sum(len(c["before"]) for c in captions),
                     "cues_after": len(new_cues),
                     "null_prefix_fixed": [r for c in captions for r in c["null_prefix_fixed"]],
                     "word_count_mismatch": [c["line"] for c in captions if not c["words_matched"]],
                     "under_1s": short, "other_cues_moved_with_their_line": len(other),
                     "other_cues_max_move_s": max([o["moved_s"] for o in other], default=0.0),
                     "changes": captions},
    }


def _clock(s: float) -> str:
    s = int(round(s))
    return f"{s // 60}:{s % 60:02d}"


# --------------------------------------------------------------------------
# The command line
# --------------------------------------------------------------------------

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m studio.engine.humanfit", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("timing")
    t.add_argument("export")
    t.add_argument("film")
    t.add_argument("--screenplay")
    t.add_argument("--out")
    t.add_argument("--verify", action="store_true")
    f = sub.add_parser("fit")
    f.add_argument("film")
    f.add_argument("--screenplay")
    f.add_argument("--timing")
    f.add_argument("--out", required=True)
    f.add_argument("--report", required=True)
    f.add_argument("--lengths", help="JSON {line id: seconds} for voice lines whose WAVs are not on this machine")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "timing":
            p, doc = write_timing(Path(a.export), Path(a.film), Path(a.screenplay) if a.screenplay else None,
                                  Path(a.out) if a.out else None, verify=a.verify)
            print(f"timing: {p} ({len(doc['lines'])} takes, complete={doc['complete']})")
            return 0
        film = Path(a.film)
        out = Path(a.out)
        if out.resolve() == (film / "screenplay.json").resolve() or (a.screenplay and out.resolve() == Path(a.screenplay).resolve()):
            raise FitError("the fit writes a new screenplay; it never overwrites the one it reads")
        lengths = json.loads(Path(a.lengths).read_text(encoding="utf-8")) if a.lengths else None
        if isinstance(lengths, dict) and isinstance(lengths.get("lengths"), dict):
            src_note, lengths = lengths.get("source"), lengths["lengths"]
        else:
            src_note = a.lengths
        fitted, report = fit(film, screenplay=Path(a.screenplay) if a.screenplay else None,
                             timing=Path(a.timing) if a.timing else None, lengths=lengths, lengths_source=src_note)
        out.write_text(json.dumps(fitted, indent=2, ensure_ascii=False), encoding="utf-8")
        Path(a.report).write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        r = report
        print(json.dumps({"runtime": r["runtime"], "shots_grew": r["shots_grew_count"],
                          "voice_over_black_after": r["voice_over_black"]["after_count"],
                          "collisions_after": len(r["collisions_after"]), "score_cues_moved": r["score"]["cues_moved"],
                          "caption_lines_recut": r["captions"]["lines_recut"]}, indent=1))
        return 0
    except (FitError, NR.NarratorError) as e:
        print(f"humanfit: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
