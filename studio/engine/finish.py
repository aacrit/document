"""--finish: a DaVinci Resolve export checked as a final master and released like one (founder ruling 2026-12-10).

    python -m studio.engine.finish <film dir> --route <dir> --export <file.mov> [--edits <edits.json>] [--drp <file>]
                                    [--resolve-version 21.2.0.6]

``--route`` is the folder a ``render --no-master --layers --stems`` wrote (layers/, stems/); ``--export`` is what
Resolve rendered from loom's timeline: the picture at the master rate with **Linear PCM** stereo audio (a MOV), so the
sound can be checked to the sample. In order, stopping at the first refusal:

1. the route: layers v2 and the Resolve stems, both from runs that ended ok and were not drafts (their journals);
2. the plan: the film planned again as a final (no placeholder media), its frames and shots those of the layers;
3. the export: its frame count and rate the plan's, two channels of PCM at 48 kHz;
4. the sound: every 100 ms window of the export against the stems placed as the timeline places them (``null``),
   outside the spans ``--edits`` declares (loom's diff of the timeline: what the founder changed) and outside the
   founder's own narration, which Resolve polishes (step 4b); then the
   programme's loudness (-18 LUFS within 0.5) and true peak (at most -1.5 dBTP) and A58's per-section phase and mono
   fold, on the export;
4b. the narration polish (founder, 2026-12-14): the founder's narration track carries Resolve's Voice Isolation and
   Dialogue Leveler as a declared, standing step, so it is not nulled. Inside each founder narration line the export
   less every other stem must still be that line: its level envelope correlated with the take's (at most
   ``POLISH_LAG_S`` off) and its voiced level within ``POLISH_LEVEL_DB``. Readings and archival voices null as before.
5. the picture: one frame a shot (and the middle of every dissolve and dip) against its rebuild from the layers
   (``layers.compose_layers``), outside the edited spans: a wrong alpha mode, a missing overlay or a wrong transition
   shows here;
6. the master: the export's picture copied and its sound encoded as the house's AAC (``render.remux_master``), checked
   again (frames, two channels, true peak), then sources.json, written as a final's with a ``finish`` record (the
   route's runs, the export's and the .drp's sha256, the edits). release-film.mjs then releases it as any master.

A picture edit that changes the film's frames (a trim) is refused: the screenplay must change and the route re-run,
so sources.json, the captions and the transcript keep describing the film that plays.
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np

from studio.engine import render as R
from studio.engine import stereo as ST
from studio.engine.journal import Journal, sha256_file
from studio.engine import journal as J

WINDOW_S = 0.1
NULL_MAX_DBFS = -90.0                  # a window's residual RMS: 24-bit PCM through Resolve's 0 dB path nulls far below
LOUD_TOL_LU = 0.5
PSNR_MIN_DB = 30.0                     # one frame against its rebuild (the export is a lossy H.264)
PSNR_MEDIAN_MIN_DB = 36.0
POLISH_PAD_S = 0.2                     # the polish's own tail either side of a narration line
POLISH_CORR_MIN = 0.8                  # level envelope (dB, 10 ms) of the export's narration against the take's
POLISH_LAG_S = 0.06                    # Voice Isolation's latency allowance
POLISH_LEVEL_DB = 10.0                 # the leveler's room: voiced level within this of the take's
POLISH_VOICED_DB = 35.0                # a take's voiced frames: within this of its loudest


class FinishRefused(R.Refused):
    """--finish refused the export."""


def _need(ok: bool, msg: str) -> None:
    if not ok:
        raise FinishRefused(msg)


def run_ok(run: str | None) -> tuple[bool, str]:
    """Whether the journal of ``run`` ends ok (with --draft off, recorded beside it, every binding lint refuses)."""
    if not run:
        return False, "no run recorded"
    p = J.journal_dir() / f"{run}.jsonl"
    if not p.is_file():
        return False, f"its journal ({run}.jsonl) cannot be read"
    evs = J.read(p)
    end = [e for e in evs if e.get("lens") == "run.end"]
    if not end or end[-1].get("outcome") != "ok":
        return False, f"run {run} did not end ok ({end[-1].get('outcome') if end else 'no run.end'})"
    return True, "ok"           # a final run that ended ok refused on no binding lint (render raises on every one)


def route_records(route: Path) -> tuple[dict, dict]:
    lj = json.loads((route / "layers" / "layers.json").read_text(encoding="utf-8"))
    sj = json.loads((route / "stems" / "stems.json").read_text(encoding="utf-8"))
    _need(lj.get("version") == 2, f"layers.json version {lj.get('version')}: the Resolve route needs layers v2")
    _need(sj.get("layout") == "resolve", "stems.json is not the Resolve layout (render --no-master --stems)")
    for what, rec in (("layers", lj), ("stems", sj)):
        _need(rec.get("draft") is False, f"the {what} come from a draft run: render the route again without --draft")
        ok, why = run_ok(rec.get("run"))
        _need(ok, f"the {what}' run is not a clean final: {why}")
    return lj, sj


def polished_lines(sj: dict) -> list[dict]:
    """The founder's own narration lines (a human read, not a clone): the ones Resolve polishes (2026-12-14)."""
    return [r for r in sj.get("lines") or [] if r.get("kind") == "narration" and r.get("class") == "human"]


def stems_programme(route: Path, sj: dict, *, without: set[str] | frozenset = frozenset()) -> np.ndarray:
    """Every stems file placed at its start sample, as loom's timeline places them: the programme (n, 2). Lines whose
    id is in ``without`` are left out."""
    import soundfile as sf
    n = int(sj["length_samples"])
    total = np.zeros((n, 2), np.float64)
    for rec in sj["beds"] + sj["regions"] + [r for r in sj["lines"] if r.get("id") not in without]:
        x, _ = sf.read(str(route / "stems" / rec["file"]), dtype="float64", always_2d=True)
        hd = rec.get("handles") or {}                  # a region's handles: placed from head_samples in, tail cut
        if hd:
            x = x[int(hd["head_samples"]): len(x) - int(hd["tail_samples"]) or None]
        a = int(rec["start_sample"])
        k = min(len(x), n - a)
        if k > 0:
            total[a:a + k] += x[:k]
    return total


def decode_audio(path: Path) -> tuple[np.ndarray, dict]:
    """The export's first audio stream as float (n, 2) at 48 kHz, and its codec record."""
    pr = subprocess.run([R.ffprobe(), "-v", "error", "-select_streams", "a:0", "-show_entries",
                         "stream=codec_name,channels,sample_rate", "-of", "json", str(path)], capture_output=True, text=True)
    st = (json.loads(pr.stdout or "{}").get("streams") or [{}])[0]
    r = subprocess.run([R.ffmpeg(), "-v", "error", "-i", str(path), "-map", "0:a:0", "-f", "f32le", "-ac", "2",
                        "-ar", str(R.AUDIO_RATE), "-"], capture_output=True)
    if r.returncode:
        raise FinishRefused(f"the export's sound cannot be decoded: {r.stderr.decode(errors='replace')[-300:]}")
    return np.frombuffer(r.stdout, np.float32).reshape(-1, 2), st


def edited_windows(edits: dict | None, fps: float, n_win: int) -> set[int]:
    """The 100 ms windows any declared edit span (frames, half-open) touches."""
    out: set[int] = set()
    for e in (edits or {}).get("spans") or []:
        a = int(math.floor(e["start_frame"] / fps / WINDOW_S))
        b = int(math.ceil(e["end_frame"] / fps / WINDOW_S))
        out.update(range(max(0, a), min(n_win, b + 1)))
    return out


def line_windows(lines: list[dict], n_win: int, pad_s: float = POLISH_PAD_S) -> set[int]:
    """The 100 ms windows each line (start_sample, samples) touches, padded either side."""
    out: set[int] = set()
    for r in lines:
        a = (int(r["start_sample"]) / R.AUDIO_RATE - pad_s) / WINDOW_S
        b = ((int(r["start_sample"]) + int(r["samples"])) / R.AUDIO_RATE + pad_s) / WINDOW_S
        out.update(range(max(0, int(math.floor(a))), min(n_win, int(math.ceil(b)) + 1)))
    return out


def _env_db(x: np.ndarray, hop: int) -> np.ndarray:
    m = x.mean(axis=1) if x.ndim == 2 else x
    k = len(m) // hop
    return 10 * np.log10(np.mean(m[: k * hop].reshape(k, hop) ** 2, axis=1) + 1e-12)


def polish_line(residual: np.ndarray, take: np.ndarray) -> dict:
    """The export's narration (the export less every other stem) against the take it must still be: the best
    correlation of their 10 ms level envelopes over the take's voiced frames within +-POLISH_LAG_S, and the voiced
    level difference (dB)."""
    hop = int(0.01 * R.AUDIO_RATE)
    e_t, e_r = _env_db(take, hop), np.maximum(_env_db(residual, hop), -120.0)
    n = min(len(e_t), len(e_r))
    e_t, e_r = e_t[:n], e_r[:n]
    voiced = e_t > (e_t.max() - POLISH_VOICED_DB if n else 0)
    if n == 0 or voiced.sum() < 10:
        return {"corr": None, "lag_ms": None, "level_db": None, "voiced_frames": int(voiced.sum()) if n else 0}
    best, lag = -1.0, 0
    L = int(round(POLISH_LAG_S / 0.01))
    idx = np.flatnonzero(voiced)
    for d in range(-L, L + 1):
        j = idx + d
        ok = (j >= 0) & (j < n)
        a, b = e_t[idx[ok]], e_r[j[ok]]
        if len(a) < 10 or a.std() < 1e-9 or b.std() < 1e-9:
            continue
        c = float(np.corrcoef(a, b)[0, 1])
        if c > best:
            best, lag = c, d
    j = idx + lag
    ok = (j >= 0) & (j < n)
    level = float(10 * np.log10(np.mean(10 ** (e_r[j[ok]] / 10)) / np.mean(10 ** (e_t[idx[ok]] / 10))))
    return {"corr": round(best, 3), "lag_ms": lag * 10, "level_db": round(level, 2), "voiced_frames": int(voiced.sum())}


def polish_check(route: Path, audio: np.ndarray, other: np.ndarray, lines: list[dict], skip: set[int]) -> dict:
    """Step 4b over every founder narration line; a line inside a declared edit is reported, not judged."""
    import soundfile as sf
    w = int(WINDOW_S * R.AUDIO_RATE)
    rows, bad = [], []
    for r in lines:
        a, n = int(r["start_sample"]), int(r["samples"])
        if any(k in skip for k in range(a // w, (a + n) // w + 1)):
            rows.append({"id": r["id"], "edited": True})
            continue
        take, _ = sf.read(str(route / "stems" / r["file"]), dtype="float64", always_2d=True)
        b = min(a + len(take), len(audio), len(other))
        res = audio[a:b].astype(np.float64) - other[a:b]
        m = dict(polish_line(res, take[: b - a]), id=r["id"])
        rows.append(m)
        if m["corr"] is None or m["corr"] < POLISH_CORR_MIN or abs(m["level_db"]) > POLISH_LEVEL_DB:
            bad.append(m)
    corrs = [x["corr"] for x in rows if x.get("corr") is not None]
    return {"lines": len(lines), "judged": len(corrs), "min_corr": min(corrs) if corrs else None, "rows": rows,
            "bad": bad}


def null_test(export: np.ndarray, want: np.ndarray, skip: set[int]) -> dict:
    """Each 100 ms window's residual RMS (dBFS) of the export against the stems' programme; the windows over
    NULL_MAX_DBFS outside ``skip``. Lengths must agree to the sample."""
    w = int(WINDOW_S * R.AUDIO_RATE)
    n = min(len(export), len(want))
    nw = n // w
    d = (export[: nw * w].astype(np.float64) - want[: nw * w]).reshape(nw, w, 2)
    rms = np.sqrt(np.mean(d ** 2, axis=(1, 2)))
    db = 20 * np.log10(np.maximum(rms, 1e-12))
    over = [int(k) for k in np.flatnonzero(db > NULL_MAX_DBFS)]
    loud = [k for k in over if k not in skip]
    return {"windows": nw, "worst_dbfs": round(float(db.max()), 1) if nw else None, "over": len(over),
            "over_outside_edits": [{"at_s": round(k * WINDOW_S, 1), "residual_dbfs": round(float(db[k]), 1)}
                                   for k in loud[:20]],
            "n_outside": len(loud), "edited_windows": len(skip), "length_export": len(export), "length_stems": len(want)}


def sample_frames(lj: dict) -> list[int]:
    """One frame a shot (its middle), and the middle of every dissolve and every dip's run of levels."""
    tl = lj["timeline"]
    keep = {(r["record_in"] + r["record_out"]) // 2 for r in tl["runs"]}
    keep.update((d["record_in"] + d["record_out"]) // 2 for d in tl.get("dissolves") or [])
    lv = sorted(x["record"] for x in tl.get("levels") or [])
    keep.update(lv[i] for i in range(0, len(lv), 12))
    return sorted(keep)


def rebuild(route: Path, lj: dict, f: int) -> np.ndarray:
    """Record frame f from the layers, as compose drew it (layers.compose_layers)."""
    from studio.engine import layers as LY
    W, H = lj["width"], lj["height"]
    tl = lj["timeline"]
    plates = {p["shot"]: p for p in lj["plates"]}
    run = next(r for r in tl["runs"] if r["record_in"] <= f < r["record_out"])

    def plate_frame(shot: str, k: int) -> np.ndarray:
        return next(LY.read_frames(route / "layers" / plates[shot]["file"], W, H, start=k, count=1))

    cur = plate_frame(run["plate"], run["plate_in"] + f - run["record_in"])
    prev = weight = None
    for d in tl.get("dissolves") or []:
        for fr in d["frames"]:
            if fr["record"] == f:
                prev, weight = plate_frame(d["from"], fr["from_plate_frame"]), fr["weight"]
    level = next((x["level"] for x in tl.get("levels") or [] if x["record"] == f), 1.0)
    ov = next(LY.read_overlay(route / "layers" / "overlay", start=f, count=1))
    return LY.compose_layers(cur, ov, prev=prev, weight=weight, level=level)


def export_frames(path: Path, frames: list[int], W: int, H: int) -> dict[int, np.ndarray]:
    sel = "+".join(f"eq(n\\,{f})" for f in frames)
    r = subprocess.Popen([R.ffmpeg(), "-v", "error", "-threads", "1", "-i", str(path), "-vf",
                          f"select='{sel}',scale=in_color_matrix=bt709:in_range=tv,format=rgb24", "-fps_mode",
                          "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL)
    out, n = {}, W * H * 3
    for f in frames:
        buf = r.stdout.read(n)
        if len(buf) < n:
            break
        out[f] = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
    r.stdout.close()
    r.wait()
    return out


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    mse = float(np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2))
    return 99.0 if mse == 0 else 10 * math.log10(255.0 ** 2 / mse)


def finish(film: Path, route: Path, export: Path, *, edits: dict | None = None, drp: Path | None = None,
           resolve_version: str | None = None, journal: Journal | None = None) -> dict:
    film, route, export = Path(film).resolve(), Path(route).resolve(), Path(export).resolve()
    journal = journal or Journal(film=film.name, out_dir=route)
    journal.event("stage", "run", None, lens="run.start", status="start", film=film.name, run_kind="finish",
                  stages=["finish"], settings={"route": str(route), "export": str(export), "draft": False})
    try:
        out = _finish(film, route, export, edits, drp, resolve_version, journal)
    except BaseException as exc:
        journal.error("finish", None, exc, fix="see the refusal")
        journal.event("stage", "run", None, lens="run.end", status="fail",
                      outcome="refused" if isinstance(exc, R.Refused) else "failed", message=str(exc))
        raise
    journal.event("stage", "run", None, lens="run.end", status="done", outcome="ok", master=out["master"])
    return out


def _finish(film, route, export, edits, drp, resolve_version, journal) -> dict:
    _need(export.is_file(), f"--export {export} is not a file")
    master = route / "master.mp4"
    _need(export != master, "--export must not be <route>/master.mp4: the master is written from it")
    lj, sj = route_records(route)
    fitted = route / "screenplay.fitted.json"
    play = json.loads((fitted if fitted.exists() else film / "screenplay.json").read_text(encoding="utf-8"))
    plan = R.build_plan(film, W=lj["width"], H=lj["height"], burn_subtitles=False, journal=journal, play=play,
                        voice_lints="off", draft=False)
    _need(not plan.get("placeholder_media"), f"placeholder media in the plan: {plan.get('placeholder_media')}")
    _need(plan["frames"] == lj["frames"], f"the plan has {plan['frames']} frames, the layers {lj['frames']}: the "
                                          "screenplay changed since the route was rendered; render the route again")
    _need([s["f0"] for s in plan["shots"]] == [r["record_in"] for r in lj["timeline"]["runs"]],
          "the plan's shots no longer start where the layers' runs do: render the route again")
    # the export: frames, rate, PCM stereo
    pr = R.probe_video(export)
    frames = R.count_frames(export)
    rate_ok = R.CAD.probe_rate(pr.get("r_frame_rate")) == R.master_rate_of(plan)
    journal.lint("finish-export-frames", frames == plan["frames"] and rate_ok, stage="finish", phase="post-render",
                 grammar="7.5, A44", evidence={"frames": frames, "plan_frames": plan["frames"],
                                               "r_frame_rate": pr.get("r_frame_rate")})
    _need(frames == plan["frames"] and rate_ok,
          f"the export has {frames} frames at {pr.get('r_frame_rate')}; the film is {plan['frames']} at "
          f"{R.CAD.rate_str(R.master_rate_of(plan))} (a trim changes the film: change the screenplay and render the "
          "route again)")
    audio, ast = decode_audio(export)
    _need(ast.get("codec_name", "").startswith("pcm_") and int(ast.get("channels") or 0) == 2
          and int(ast.get("sample_rate") or 0) == R.AUDIO_RATE,
          f"the export's sound is {ast}: render it from Resolve with Linear PCM, stereo, 48 kHz (a MOV)")
    # the sound against the stems; the founder's narration is polished in Resolve (step 4b), not nulled
    polished = polished_lines(sj)
    want = stems_programme(route, sj, without={r["id"] for r in polished})
    fps = R.fps_of(plan)
    nw = min(len(audio), len(want)) // int(WINDOW_S * R.AUDIO_RATE)
    from studio.engine import reels as RL
    reel_spans = RL.enabled_spans(edits, sj)            # an enabled reel track is a declared founder edit (2026-12-12)
    skip = edited_windows({"spans": ((edits or {}).get("spans") or []) + reel_spans}, fps, nw)
    for sp in reel_spans:
        a_, b_ = int(sp["start_frame"] / fps * R.AUDIO_RATE), int(sp["end_frame"] / fps * R.AUDIO_RATE)
        seg = audio[a_:b_]
        rms = float(np.sqrt(np.mean(seg.astype(np.float64) ** 2))) if len(seg) else 0.0
        journal.lint("reel-enabled", True, stage="finish", phase="post-render", severity="warn", unit=sp["shot"],
                     grammar="A60 (archival), founder 2026-12-12",
                     evidence=dict(sp, export_rms_dbfs=round(20 * math.log10(max(rms, 1e-12)), 1),
                                   note="the founder enabled this reel's own sound: its span is not nulled; the score "
                                        "stays as placed (A60's archival windows are the founder's to judge here)"))
    nt = null_test(audio, want, skip | line_windows(polished, nw))
    len_ok = abs(len(audio) - len(want)) <= int(R.AUDIO_RATE / fps)
    ok = len_ok and nt["n_outside"] == 0
    journal.lint("finish-null", ok, stage="finish", phase="post-render", grammar="A58, A60",
                 evidence=dict(nt, threshold_dbfs=NULL_MAX_DBFS, edits=(edits or {}).get("spans")))
    _need(ok, f"the export's sound differs from the engine's mix outside the declared edits: {nt['n_outside']} windows "
              f"(first {nt['over_outside_edits'][:3]}); lengths {len(audio)} and {len(want)} samples")
    pc = polish_check(route, audio, want, polished, skip)
    journal.lint("finish-narration-polish", not pc["bad"], stage="finish", phase="post-render",
                 grammar="founder 2026-12-14 (narration polish), A58",
                 evidence=dict(pc, corr_min=POLISH_CORR_MIN, lag_s=POLISH_LAG_S, level_db=POLISH_LEVEL_DB,
                               note="Voice Isolation and Dialogue Leveler on the founder's narration: a declared, "
                                    "standing step; each line must still be the take"))
    _need(not pc["bad"], f"the founder's narration in the export is not the take it should be (narration polish): "
                         f"{pc['bad'][:3]}")
    del want
    loud = R._measure(audio)
    lok = abs(loud["input_i"] - R.TARGET_LUFS) <= LOUD_TOL_LU and loud["input_tp"] <= R.TARGET_TP
    journal.lint("finish-loudness", lok, stage="finish", phase="post-render", grammar="8.5, A58",
                 evidence=dict(loud, target_lufs=R.TARGET_LUFS, tolerance_lu=LOUD_TOL_LU, ceiling_dbtp=R.TARGET_TP))
    _need(lok, f"the export measures {loud['input_i']:.2f} LUFS, {loud['input_tp']:.2f} dBTP; the house is "
               f"{R.TARGET_LUFS:g} within {LOUD_TOL_LU:g} and at most {R.TARGET_TP:g}")
    rows, bad = ST.sections_ok(audio, R.stereo_sections(plan))
    journal.lint("finish-stereo", not bad, stage="finish", phase="post-render", grammar="A58",
                 evidence={"sections": rows, "problems": bad})
    _need(not bad, f"stereo (A58) on the export: {'; '.join(bad[:3])}")
    del audio
    # the picture against its layers
    W, H = lj["width"], lj["height"]
    picks = [f for f in sample_frames(lj) if not any(e["start_frame"] <= f < e["end_frame"]
                                                     for e in (edits or {}).get("spans") or [])]
    got = export_frames(export, picks, W, H)
    scores = {f: psnr(got[f], rebuild(route, lj, f)) for f in picks if f in got}
    low = {f: round(v, 2) for f, v in scores.items() if v < PSNR_MIN_DB}
    med = float(np.median(list(scores.values()))) if scores else 0.0
    pok = len(scores) == len(picks) and not low and med >= PSNR_MEDIAN_MIN_DB
    journal.lint("finish-picture", pok, stage="finish", phase="post-render", grammar="A16, A42",
                 evidence={"frames": len(picks), "decoded": len(scores), "median_db": round(med, 2), "low": low,
                           "min_db": PSNR_MIN_DB, "median_min_db": PSNR_MEDIAN_MIN_DB})
    _need(pok, f"the export's picture differs from its layers: median {med:.1f} dB, under {PSNR_MIN_DB:g} at "
               f"{sorted(low)[:5]} ({len(scores)} of {len(picks)} frames decoded)")
    # the master and its record
    rm = R.remux_master(export, export, master, plan, journal)
    mloud = R._measure(master)
    tp_ok = mloud["input_tp"] <= R.TARGET_TP + 0.5
    journal.lint("finish-master-peak", tp_ok, stage="finish", phase="post-render", grammar="8.5",
                 evidence=dict(mloud, ceiling_dbtp=R.TARGET_TP + 0.5, note="after the AAC encode"))
    _need(tp_ok, f"the AAC master peaks at {mloud['input_tp']:.2f} dBTP")
    # the post-render truth checks a master gets, on this one (as --remix does): archival sound in sync with its
    # picture (A33(1c)), the series titles heard (A40); after free trims these judge the film as the founder cut it
    sync = R.CL.rendered_sync_lints(journal, plan, master, draft=False)
    _need(not sync, f"archival sync (post-render, A33) on the master: {'; '.join(sync)}")
    titles = R.title_audio_rendered(journal, plan, master, span=None, draft=False)
    _need(not titles, f"title-audio (post-render, A40) on the master: {'; '.join(titles)}")
    fin = {"route": "resolve", "resolve_version": resolve_version, "export_sha256": sha256_file(export),
           "drp_sha256": sha256_file(drp) if drp and Path(drp).is_file() else None,
           "layers_run": lj.get("run"), "stems_run": sj.get("run"),
           "retimed": json.loads((route / "retime.json").read_text(encoding="utf-8")).get("changes")
           if (route / "retime.json").is_file() and lj.get("retimed") else None,
           "narration_polish": {k: pc[k] for k in ("lines", "judged", "min_corr")},
           "edits": (edits or {}).get("spans") or [], "null": {k: nt[k] for k in ("windows", "worst_dbfs", "over")},
           "picture": {"frames": len(scores), "median_psnr_db": round(med, 2)}}
    extra = {"loudness": {"output_i": mloud["input_i"], "output_tp": mloud["input_tp"], "output_lra": mloud["input_lra"],
                          "measured_on": "the master (the Resolve export, AAC)", "normalised": True, "linear": True},
             "master": master.name, "master_sha256": sha256_file(master),
             "audio": {"channels": 2, "layout": "stereo", "codec": f"aac {R.MASTER_AUDIO_KBPS}k 48 kHz stereo"},
             "master_run": journal.run, "draft": False, "finish": fin}
    sources_path = route / "sources.json"
    sources_path.write_text(json.dumps(R.sources_doc(plan, journal, extra), indent=2, ensure_ascii=False),
                            encoding="utf-8")
    desc = R.DSC.write_description(sources_path, R.DSC.REPO_FILMS)
    journal.artifact("finish", master, role="master")
    journal.artifact("finish", sources_path, role="sources")
    journal.artifact("finish", desc, role="description")
    return {"master": str(master), "sources": str(sources_path), "frames": rm["frames"], "loudness": mloud,
            "null": nt, "picture_median_db": round(med, 2), "journal": str(journal.path)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m studio.engine.finish", description=__doc__.split("\n\n")[0])
    ap.add_argument("film", type=Path)
    ap.add_argument("--route", type=Path, required=True, help="the --no-master --layers --stems render folder")
    ap.add_argument("--export", type=Path, required=True, help="Resolve's render: the picture with Linear PCM stereo (MOV)")
    ap.add_argument("--edits", type=Path, default=None, help="loom's edits.json: the spans the founder changed")
    ap.add_argument("--drp", type=Path, default=None, help="the Resolve project the export came from (hashed)")
    ap.add_argument("--resolve-version", default=None)
    a = ap.parse_args(argv)
    edits = json.loads(a.edits.read_text(encoding="utf-8")) if a.edits else None
    try:
        s = finish(a.film, a.route, a.export, edits=edits, drp=a.drp, resolve_version=a.resolve_version)
    except R.Refused as e:
        print(f"finish: refused: {e}", file=sys.stderr)
        return 2
    lo = s["loudness"]
    print(f"finish: {s['frames']} frames -> {s['master']} ({lo['input_i']:.2f} LUFS, {lo['input_tp']:.2f} dBTP; "
          f"picture median {s['picture_median_db']} dB); sources {s['sources']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
