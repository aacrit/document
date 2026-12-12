"""--no-master --stems: the Resolve layout (founder ruling 2026-12-10: every unstarted film finishes in DaVinci Resolve).

The engine's FINAL mix as files a Resolve timeline places whole, every fader at 0 dB, so the timeline opens ready to
render and its sum is the engine's programme sample for sample:

- ``music.wav`` and ``amb.wav``: the two beds, full length, stereo, with everything the mix did to them (A60's level
  automation, the dialogue carve, the duck) and the programme gain (and the limiter's gain, when it ran) in them;
- ``own/<shot>.wav``: each source's own sound (a clip's reel with its A36 edges and fade_out_s, the radio and film
  speakers live), one region a stretch of sound, named for the shot it plays under; ``title/<shot>.wav`` the same for
  the series titles' sound;
- ``lines/<id>.wav``: every voice line exactly as it went into the voice bus (narration, readings, archival voices),
  times the programme gain, centred as two equal channels (x stereo.G each, the constant-power law; no pan law
  of Resolve's is involved);
- ``stems.json``: the layout, the programme gain and limiter, and every file with its start sample.

Resolve places audio on frame boundaries. At 30000/1001 only every fifth frame starts on a whole sample (8008 at
48 kHz), so every region and line file starts and ends on such a boundary (``grid_samples``), padded with silence;
``content_start_sample`` says where its sound begins. The files are 24-bit PCM, or 32-bit float for a file whose
peak would clip 24-bit. Before anything is written the reconstruction is checked: every file placed at its start
sums to work/mix.wav times the programme gain (``check_sum``); after, every file is hashed into stems.json.

A voice replaced in Resolve must be a take processed the same way (a later --line-take); --finish checks that every
clip on the timeline is one of these files or such a take.
"""
from __future__ import annotations

import json
import math
import re
import shutil
from fractions import Fraction
from pathlib import Path

import numpy as np

from studio.engine import render as R
from studio.engine import stereo as ST
from studio.engine.journal import Journal, sha256_file

LAYOUT = "resolve"
VERSION = 1
SUBTYPE = "PCM_24"
CLIP_24 = 0.9999                     # a file whose peak reaches this is written as float, never clipped
REGION_JOIN_S = 1.0                  # two stretches of a bus's sound closer than this are one region
SUM_TOLERANCE = 2e-5                 # the reconstruction against work/mix.wav x gain, before quantisation (float32 sums)
LIMIT_LOOK_S = 0.005                 # the resolve limiter's block: a look-ahead and hold of one block each side
LIMIT_RELEASE_S = 0.08
LIMIT_EXTRA_MARGIN_DB = 0.5          # under the master limiter's ceiling: the sample-peak envelope's room for true peak
WAV_HEADER = 80


def grid_samples(rate: Fraction, sr: int = R.AUDIO_RATE) -> int:
    """The smallest stretch of samples that is a whole number of frames: frames start on a whole sample only at its
    multiples (2000 at 24 fps, 8008 at 30000/1001, both at 48 kHz)."""
    per = Fraction(sr) / rate                            # samples a frame
    return int(per * per.denominator)                    # per.denominator frames, a whole number of samples


def align_down(sample: int, g: int) -> int:
    return (sample // g) * g


def align_up(sample: int, g: int) -> int:
    return -(-sample // g) * g


def regions(x: np.ndarray, join: int) -> list[tuple[int, int]]:
    """The half-open stretches [a, b) where ``x`` (n,) or (n, 2) is not exactly zero, stretches less than ``join``
    samples apart joined into one."""
    nz = np.flatnonzero(np.any(x != 0, axis=1) if x.ndim == 2 else x != 0)
    if not len(nz):
        return []
    breaks = np.flatnonzero(np.diff(nz) > join)
    starts = np.r_[nz[0], nz[breaks + 1]]
    ends = np.r_[nz[breaks], nz[-1]] + 1
    return [(int(a), int(b)) for a, b in zip(starts, ends)]


def limiter_env(prog: np.ndarray, ceiling: float, sr: int = R.AUDIO_RATE, *, look_s: float = LIMIT_LOOK_S,
                release_s: float = LIMIT_RELEASE_S) -> np.ndarray:
    """A linked gain envelope (n,) that keeps the stereo programme ``prog`` (n, 2) at or under ``ceiling`` (sample peak):
    each block's need, held over its neighbours (look-ahead and hold), recovering towards 1 at ``release_s``, then
    interpolated between block centres (never above either neighbour, so never above any sample's need). Deterministic,
    so every stem takes exactly the same gain and the stems still sum to the limited programme."""
    n = len(prog)
    blk = max(1, int(round(look_s * sr)))
    nb = -(-n // blk)
    peak = np.zeros(nb * blk, np.float32)
    peak[:n] = np.max(np.abs(prog), axis=1)
    bmax = peak.reshape(nb, blk).max(axis=1)
    need = np.minimum(1.0, ceiling / np.maximum(bmax, 1e-12))
    g = np.minimum(need, np.minimum(np.r_[need[1:], 1.0], np.r_[1.0, need[:-1]]))
    a = math.exp(-blk / (release_s * sr))
    for k in range(1, nb):                               # one value a block: about 300k for 25 minutes
        g[k] = min(g[k], 1.0 - (1.0 - g[k - 1]) * a)
    centres = (np.arange(nb) + 0.5) * blk
    return np.interp(np.arange(n), centres, g).astype(np.float32)


def programme_gain(loud: dict, mix_lr: np.ndarray | None) -> tuple[np.ndarray | float, dict]:
    """The gain from work/mix.wav to the programme: one number when the master limiter did not run (loudnorm's linear
    gain, exact), else the pre-gain times the resolve limiter's envelope times the post-gain (an array)."""
    gain_db, lim = R.stems_post_gain(loud)
    if lim is None:
        return float(10 ** (gain_db / 20)), {"post_gain_db": round(gain_db, 4), "limiter": None}
    pre = 10 ** (lim["pre_gain_db"] / 20)
    ceiling = 10 ** ((R.TARGET_TP - R.LIMIT_MARGIN_DB - LIMIT_EXTRA_MARGIN_DB) / 20)
    env = limiter_env(mix_lr * np.float32(pre), ceiling)
    g = env * np.float32(pre * 10 ** (lim["post_gain_db"] / 20))
    return g, {"post_gain_db": round(gain_db, 4),
               "limiter": dict(lim, resolve_envelope={"ceiling_dbfs": round(20 * math.log10(ceiling), 3),
                                                      "look_s": LIMIT_LOOK_S, "release_s": LIMIT_RELEASE_S,
                                                      "max_reduction_db": round(float(-20 * np.log10(env.min())), 3)})}


def _gain(g, a: int, b: int):
    return g if isinstance(g, float) else g[a:b, None]


def shot_at(plan: dict, a: int, b: int, sr: int = R.AUDIO_RATE, kinds: tuple | None = None) -> str | None:
    """The shot a region [a, b) of samples overlaps most (of ``kinds``, when given)."""
    fps = R.fps_of(plan)
    best, over = None, 0
    for s in plan["shots"]:
        if kinds and not (s["kind"] in kinds or ("title" in kinds and R.TS.is_title(s))):
            continue
        s0, s1 = int(round(s["f0"] / fps * sr)), int(round(s["f1"] / fps * sr))
        o = min(b, s1) - max(a, s0)
        if o > over:
            best, over = s["id"], o
    return best


def line_records(plan: dict) -> dict[str, dict]:
    """Each line's speaker, voice, disclosure class and text, from the plan, for the timeline's tracks and markers."""
    nv = plan.get("narrator_voice") or {}
    readers = plan.get("reader_voices") or {}
    out = {}
    for ln in plan["lines"]:
        if ln.get("kind") == "narration":
            rec = {"speaker": "narrator", "voice": nv.get("voice") or nv.get("engine"), "class": R.NR.voice_class(nv)}
        elif ln.get("archival_audio") or ln.get("clip"):
            rec = {"speaker": ln.get("speaker"), "voice": None, "class": "archival"}
        else:
            rec = {"speaker": ln.get("speaker"), "voice": readers.get(ln["id"]), "class": "computer"}
        txt = ln.get("text")
        if isinstance(txt, str) and txt:
            rec["text"] = txt if len(txt) <= 80 else txt[:79] + "…"
        out[ln["id"]] = rec
    return out


def _peak(x: np.ndarray) -> float:
    return float(np.max(np.abs(x))) if x.size else 0.0


def build(plan: dict, bus: dict, sides: dict, loud: dict, mix_lr: np.ndarray) -> dict:
    """Every file of the layout as arrays (n, 2) with its record, the programme they sum to and how close: pure,
    nothing written. ``bus`` and ``sides`` are build_mix's (bus_capture, the A58 sides); ``mix_lr`` is work/mix.wav."""
    sr = R.AUDIO_RATE
    n = len(bus["voice"])
    rate = R.master_rate_of(plan)
    grid = grid_samples(rate, sr)
    g, prog = programme_gain(loud, mix_lr)
    files: list[dict] = []
    total = np.zeros((n, 2), np.float32)

    def add(rec: dict, x: np.ndarray, at: int) -> None:
        total[at:at + len(x)] += x
        files.append(dict(rec, audio=x))

    for bid, mid, side in (("music", bus["music_ducked"], sides["music_ducked"]), ("amb", bus["amb"], sides["amb"])):
        add({"kind": "bed", "id": bid, "file": f"{bid}.wav", "start_sample": 0}, ST.from_ms(mid, side) * _gain(g, 0, n), 0)
    used: set[str] = set()
    for rbus, mid, side in (("own", sides["clips_mid"], sides["clips"]), ("title", sides["title_mid"], sides["title"])):
        x = ST.from_ms(mid, side)
        for a, b in regions(x, int(REGION_JOIN_S * sr)):
            a0, b0 = align_down(a, grid), min(align_up(b, grid), align_up(n, grid))
            y = np.zeros((b0 - a0, 2), np.float32)
            seg = x[a:b] * _gain(g, a, b)
            y[a - a0:a - a0 + len(seg)] = seg
            shot = shot_at(plan, a, b, sr, kinds=("title",) if rbus == "title" else ("archive_video",)) or \
                shot_at(plan, a, b, sr)
            name = R.stem_file_name(f"{shot or rbus}-{a}", used)
            # the programme gain at the region's two joins (one number, or the limiter's envelope there): its handles
            # carry it on, so a trim into them stays level with what the mix placed (own_handles)
            edges = (g, g) if isinstance(g, float) else (float(g[max(0, min(a0, n - 1))]), float(g[min(b0, n) - 1]))
            add({"kind": "region", "bus": rbus, "shot": shot, "file": f"{rbus}/{name}.wav", "start_sample": a0,
                 "content_start_sample": a, "content_end_sample": b, "_gain_edges": edges}, y, a0)
    recs = line_records(plan)
    for ln in bus.get("lines") or []:
        i = int(ln["start_sample"]) if "start_sample" in ln else int(round(ln["start_s"] * sr))
        y0 = np.asarray(ln["audio"], np.float32)
        if i >= n or not len(y0):
            continue
        y0 = y0[: n - i]
        a0, b0 = align_down(i, grid), align_up(i + len(y0), grid)
        y = np.zeros((b0 - a0, 2), np.float32)
        c = (y0 * (g if isinstance(g, float) else g[i:i + len(y0)]) * np.float32(ST.G)).astype(np.float32)
        y[i - a0:i - a0 + len(c), 0] = c
        y[i - a0:i - a0 + len(c), 1] = c
        if b0 > n:                                       # the padding past the film's end is never placed
            y = y[: max(0, n - a0)] if a0 < n else y[:0]
        rec = recs.get(ln["id"], {})
        add(dict({"kind_of": "line", "id": ln["id"], "kind": ln["kind"], "file": None, "start_sample": a0,
                  "content_start_sample": i, "start_s": round(i / sr, 6), "gain_db": round(float(ln["gain_db"]), 3)},
                 **rec), y, a0)
    err, peak, step = 0.0, 0.0, 1 << 20               # chunked: no second programme-sized array
    for k in range(0, n, step):
        want = mix_lr[k:k + step] * (g if isinstance(g, float) else g[k:k + step, None])
        err = max(err, float(np.max(np.abs(total[k:k + step] - want))))
        peak = max(peak, _peak(want))
    return {"files": files, "programme": prog, "grid_samples": grid, "sum_error": err, "length": n, "peak": peak}


def own_handles(plan: dict, built: dict, *, reel_audio=None, clip_room=None) -> None:
    """Founder request 2026-12-11 ("do i have access to the entire archival clip?"): each own-sound region (a clip's
    own sound) carries handles of the reel's own sound, the length of its picture's handles (``layers.clip_room``,
    whole frames on the placement grid), at the programme gain, before and after what the mix placed. loom places the
    file from ``head_samples`` in, so the visible part is exactly the mix's (the sum is unchanged) and a trim into the
    picture's handles finds the reel's sound there too, in sync. In place; a region whose shot is not a clip on disk
    keeps no handles."""
    from studio.engine import layers as LY
    reel_audio = reel_audio or R.reel_audio
    clip_room = clip_room or LY.clip_room
    sr, fps = R.AUDIO_RATE, R.fps_of(plan)
    grid = built["grid_samples"]
    gf = int(round(grid * fps / sr))                       # frames a grid step holds (1 at 24, 5 at 30000/1001)
    by_id = {sh["id"]: sh for sh in plan["shots"]}
    for f in built["files"]:
        edges = f.pop("_gain_edges", None)
        if f.get("kind") != "region" or f.get("bus") != "own":
            continue
        sh = by_id.get(f.get("shot"))
        path = ((sh or {}).get("_item") or {}).get("_path")
        if sh is None or sh.get("kind") != "archive_video" or not path or edges is None:
            continue
        g_head, g_tail = edges
        before, after = clip_room(sh)
        hf = int(min(before, LY.HANDLE_CLIP_MAX_S) * fps) // gf * gf     # whole grid steps, inside the picture's
        tf = int(min(after, LY.HANDLE_CLIP_MAX_S) * fps) // gf * gf
        hs, ts = int(round(hf * sr / fps)), int(round(tf * sr / fps))
        x = f["audio"]
        t0 = f["start_sample"] / sr                              # film time of the file's first sample
        rt0 = float(sh["in_s"]) + (t0 - sh["f0"] / fps)          # the reel's own time there
        rt1 = rt0 + len(x) / sr
        head = reel_audio(path, max(0.0, rt0 - hs / sr), rt0, channels=2) if hs else np.zeros((0, 2), np.float32)
        tail = reel_audio(path, rt1, rt1 + ts / sr, channels=2) if ts else np.zeros((0, 2), np.float32)
        head = np.pad(head, ((max(0, hs - len(head)), 0), (0, 0)))[-hs:] if hs else head
        tail = np.pad(tail, ((0, max(0, ts - len(tail))), (0, 0)))[:ts] if ts else tail
        f["audio"] = np.concatenate([head * np.float32(g_head), x, tail * np.float32(g_tail)]).astype(np.float32)
        f["handles"] = {"head_samples": int(hs), "tail_samples": int(ts), "head_frames": int(hf), "tail_frames": int(tf),
                        "gain": [round(float(g_head), 6), round(float(g_tail), 6)],
                        "from": "the reel's own sound at the programme gain of the join it continues (the limiter's "
                                "envelope there, held, when the master limiter acted; A36 edges only inside the "
                                "placed part)"}


def bytes_needed(built: dict) -> int:
    return sum(len(f["audio"]) * 2 * (3 if _peak(f["audio"]) < CLIP_24 else 4) + WAV_HEADER for f in built["files"])


def write(run_dir: Path, plan: dict, bus: dict, sides: dict, loud: dict, journal: Journal, *,
          min_free_gb: float = R.MIN_FREE_GB, disk_usage=shutil.disk_usage, draft: bool = False) -> Path:
    """The Resolve layout under ``run_dir/stems`` (an earlier render's stems folder is replaced, any other folder of
    that name refused), after the reconstruction check and the disk floor. Returns stems.json's path."""
    import soundfile as sf
    sr = R.AUDIO_RATE
    stems_dir = run_dir / "stems"
    if stems_dir.exists() and not (stems_dir / "stems.json").is_file():
        raise R.Refused(f"--stems: {stems_dir} exists but holds no stems.json, so it is not an earlier render's stems; "
                        "it is left untouched (move or remove it, then render again)")
    mix_wav = run_dir / "work" / "mix.wav"
    mix_lr, msr = sf.read(str(mix_wav), dtype="float32", always_2d=True)
    if msr != sr or mix_lr.shape[1] != 2:
        raise R.Refused(f"--stems (resolve): work/mix.wav is {mix_lr.shape[1]} channels at {msr} Hz; the layout needs "
                        f"the stereo programme at {sr}")
    built = build(plan, bus, sides, loud, mix_lr)
    del mix_lr
    own_handles(plan, built)
    ok = built["sum_error"] <= SUM_TOLERANCE
    journal.lint("resolve-stems-sum", ok, stage="assembly", unit="stems", grammar="A58, A60", phase="post-render",
                 evidence={"max_abs_error": built["sum_error"], "tolerance": SUM_TOLERANCE,
                           "what": "every bed, region and line placed at its start sample, against work/mix.wav x the "
                                   "programme gain", "programme_peak": round(built["peak"], 6)})
    if not ok:
        raise R.Refused(f"--stems (resolve): the files sum to the programme within {built['sum_error']:.2e}, over "
                        f"{SUM_TOLERANCE:g}: not written")
    need = bytes_needed(built)
    anchor = R._existing(run_dir)
    floor = R.drive_floor_gb(anchor, min_free_gb)
    free = disk_usage(anchor).free
    if free - need < floor * 1024 ** 3:
        raise R.Refused(f"--stems (resolve): the stems need {need / 1024 ** 3:.2f} GB and the out drive has "
                        f"{free / 1024 ** 3:.2f} GB free; writing them would leave it under the {floor:g} GB floor")
    if stems_dir.exists():
        shutil.rmtree(stems_dir)
    stems_dir.mkdir(parents=True)
    manifest = {"layout": LAYOUT, "version": VERSION, "run": journal.run, "draft": bool(draft),
                "engine": {"version": R.ENGINE_VERSION, "hash": R.ENGINE_HASH},
                "sample_rate": sr, "length_samples": built["length"],
                "duration_s": round(built["length"] / sr, 6), "grid_samples": built["grid_samples"],
                "fps_rate": R.CAD.rate_str(R.master_rate_of(plan)),
                "programme": dict(built["programme"], baked=True, target_lufs=R.TARGET_LUFS,
                                  ceiling_dbtp=R.TARGET_TP),
                "sums": "every bed, region and line placed at its start_sample (a region with handles from its head_samples in, its tail_samples cut), every fader at 0 dB, = work/mix.wav "
                        "x the programme gain (the programme: mix-norm.wav where the master limiter did not act)",
                "lines_centred": f"each line on both channels x {ST.G:.5f} (stereo.G, the constant-power law)",
                "sum_check": {"max_abs_error": built["sum_error"], "tolerance": SUM_TOLERANCE},
                "beds": [], "regions": [], "lines": [], "files": {}}
    used: set[str] = set()
    for f in built["files"]:
        if f.get("kind_of") == "line":
            f["file"] = f"lines/{R.stem_file_name(f['id'], used)}.wav"
        p = stems_dir / f["file"]
        p.parent.mkdir(parents=True, exist_ok=True)
        x = f.pop("audio")
        sub = SUBTYPE if _peak(x) < CLIP_24 else "FLOAT"
        sf.write(str(p), np.ascontiguousarray(x, dtype=np.float32), sr, subtype=sub)
        manifest["files"][f["file"]] = sha256_file(p)
        rec = {k: v for k, v in f.items() if k != "kind_of" and v is not None}   # handles: placed from head_samples in
        rec["subtype"] = sub
        rec["samples"] = len(x)
        if f["kind"] == "bed":
            manifest["beds"].append(dict(rec, channels=2))
        elif f["kind"] == "region":
            manifest["regions"].append(rec)
        else:
            manifest["lines"].append(rec)
        journal.artifact("assembly", p, unit="stems", role=f"stems/{f['file']}")
    path = stems_dir / "stems.json"
    path.write_text(json.dumps(manifest, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    journal.artifact("assembly", path, unit="stems", role="stems/stems.json")
    journal.decision("assembly", f"--stems (resolve): {len(manifest['lines'])} lines, {len(manifest['regions'])} regions "
                     f"and the two beds, the final mix in them, written to {stems_dir}",
                     "founder ruling 2026-12-10: Resolve finishes every film; its timeline opens with the engine's mix, "
                     "every line its own clip", unit="stems",
                     evidence={"bytes": need, "programme": manifest["programme"], "grid_samples": built["grid_samples"],
                               "sum_error": built["sum_error"]})
    return path
