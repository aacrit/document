"""GRAMMAR A58: the stereo programme (founder ruling 2026-12-06: "Build a robust stereo system ... It should be an
acoustically mastered stereo performance, always").

The convention, one law for every bus. Every bus the mix builds is a pair: its **mid**, the mono signal the engine has
always built (every level, lint, duck and ceiling of A13 to A57 is computed on it, sample for sample as before), and
its **side**. The stereo programme is

    L = (mid + side) * G,   R = (mid - side) * G,   G = cos(pi / 4) = 0.70711 (the constant-power pan law)

so a mono source placed at the centre (side 0) keeps its BS.1770 loudness in stereo (two channels at -3 dB each sum
to the same power) and the mono fold-down ``(L + R) * G`` returns the mid exactly. A source's side is read with the
same law as the engine has always read its mid: a WAV read by soundfile has ``mid = (L + R) / 2`` (its channels
averaged), so ``side = (L - R) / 2`` and it comes back out as its own L and R times G; a reel or a title master read by
ffmpeg's ``-ac 1`` has ``mid = (L + R) * G`` (ffmpeg's downmix, measured), so ``side = (L - R) * G`` and it comes back
out as its own L and R at unity. The mid of the stereo programme is therefore always the mono programme the house
standard judged, and a film rendered ``--mono`` is the film as it was rendered before this rule.

What lives where (A58 (1)):
- dialogue (narration, readings, archival audio as a line): mono, centred (side 0), timbre untouched;
- music: true stereo (the score's own L and R; a mono cue is centred and warned, ``score-stereo``);
- ambience: as recorded when stereo; a mono recording is decorrelated (``decorrelate``): its side is a velvet-noise
  filtered copy, high-passed, 6 dB under the mid. The mid is untouched, so the mono fold is the recording exactly
  and nothing can comb or cancel in mono;
- the series titles: their own stereo mix;
- an archival clip's own sound: as recorded; a mono reel (or a dual-mono one, or one with a dead channel) is centred.

The duck (A29 (8), A37) is one gain curve applied to the music's mid and side alike, which is the same gain on L and
R: linked, so the image never moves while the music ducks.

This module is pure numpy (no I/O beyond reading a WAV), so its laws are unit-tested directly."""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

RATE = 48000
G = math.sqrt(0.5)                  # the constant-power pan law at the centre: cos(pi/4)

# A source whose two channels are this close is one channel recorded twice (dual mono): it is centred, side 0
DUAL_MONO_SIDE_DB = -40.0           # the side's energy under the mid's
DEAD_CHANNEL_DB = -30.0             # a channel this far under the other is a dead track, not a stereo image

# The decorrelator for a mono ambience (A58 (1)): a velvet-noise FIR (Karjalainen and Jarvelainen 2007, Alary,
# Politis and Valimaki 2017): sparse impulses of random sign, one in each 1/DENSITY s cell at a random place in it,
# under an exponential envelope; its magnitude is flat on average, so it colours nothing in level, only in phase.
# Its output is high-passed at DECOR_HP_HZ (a diffuse field is coherent at low frequencies, and a decorrelated bass
# is what sounds "phasey" on headphones) and set DECOR_SIDE_DB under the mid.
DECOR_LEN_S = 0.030
DECOR_DENSITY = 1500.0              # impulses a second
DECOR_TAU_S = 0.010                 # the envelope's time constant
DECOR_HP_HZ = 200.0
DECOR_HP_TAPS = 513
DECOR_SIDE_DB = -6.0
DECOR_SEED = 58                     # A58: fixed, so a render is deterministic

# The lints (A58 (3))
CORR_MIN = 0.0                      # inter-channel correlation of the programme and of every section, at least
FOLD_LOSS_MAX_DB = 3.0              # mono fold-down loss per section, at most
CENTRE_TOL_DB = 1.0                 # dialogue's L/R balance, within
GATE_DBFS = -70.0                   # a section quieter than this (both channels, RMS) is not judged
WINDOW_S = 1.0                      # the correlation meter's window, for the evidence (worst windows)


def centre(m: np.ndarray) -> np.ndarray:
    """A mono signal at the centre: (n, 2), each channel m * G."""
    m = np.asarray(m, np.float32)
    y = np.empty((len(m), 2), np.float32)
    y[:, 0] = m * np.float32(G)
    y[:, 1] = y[:, 0]
    return y


def from_ms(mid: np.ndarray, side: np.ndarray | None) -> np.ndarray:
    """(n, 2) float32 from a mid and a side (None: side 0, the centre)."""
    if side is None:
        return centre(mid)
    mid = np.asarray(mid, np.float32)
    side = np.asarray(side, np.float32)
    n = len(mid)
    if len(side) != n:
        side = np.pad(side, (0, max(0, n - len(side))))[:n]
    y = np.empty((n, 2), np.float32)
    np.add(mid, side, out=y[:, 0])
    np.subtract(mid, side, out=y[:, 1])
    y *= np.float32(G)
    return y


def to_ms(st: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The inverse of from_ms: (mid, side) of an (n, 2) programme."""
    st = np.asarray(st, np.float64)
    return ((st[:, 0] + st[:, 1]) * G).astype(np.float32), ((st[:, 0] - st[:, 1]) * G).astype(np.float32)


def fold(st: np.ndarray) -> np.ndarray:
    """The mono fold-down a mono listener hears: (L + R) * G, which is the mid."""
    st = np.asarray(st, np.float64)
    return ((st[:, 0] + st[:, 1]) * G).astype(np.float32)


def _resample(x: np.ndarray, rate: int, to: int = RATE) -> np.ndarray:
    if rate == to or not len(x):
        return np.asarray(x, np.float32)
    n = int(round(len(x) * to / rate))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


def source_kind(x2: np.ndarray) -> str:
    """What a two-channel source is: ``stereo``, ``dual-mono`` (its side 40 dB or more under its mid) or
    ``dead-channel`` (one channel 30 dB or more under the other: a dead track, not an image). Mono for one channel."""
    x2 = np.asarray(x2, np.float64)
    if x2.ndim == 1 or x2.shape[1] < 2:
        return "mono"
    l, r = x2[:, 0], x2[:, 1]
    el, er = float(np.dot(l, l)), float(np.dot(r, r))
    if el <= 0 and er <= 0:
        return "dual-mono"
    if min(el, er) <= max(el, er) * 10 ** (DEAD_CHANNEL_DB / 10):
        return "dead-channel"
    m, s = (l + r) / 2, (l - r) / 2
    em, es = float(np.dot(m, m)), float(np.dot(s, s))
    if es <= em * 10 ** (DUAL_MONO_SIDE_DB / 10):
        return "dual-mono"
    return "stereo"


def split(x2: np.ndarray, rate: int = RATE) -> tuple[np.ndarray, np.ndarray | None, str]:
    """A decoded source (frames, channels) as (mid, side or None, kind) at RATE. The mid is the channels averaged
    (render._read_wav, exactly); the side is (L - R) / 2 for a real stereo pair, None for a mono, dual-mono or
    dead-channel source (centred, so its mid is unchanged and its image is the centre). More than two channels: the
    mid as ever, centred."""
    x2 = np.asarray(x2, np.float32)
    if x2.ndim == 1:
        return _resample(x2, rate), None, "mono"
    mid = _resample(x2.mean(axis=1), rate)
    if x2.shape[1] != 2:
        return mid, None, f"{x2.shape[1]}-channel"
    kind = source_kind(x2)
    if kind != "stereo":
        return mid, None, kind
    return mid, _resample((x2[:, 0] - x2[:, 1]) * np.float32(0.5), rate), kind


def read_ms(path: Path | str) -> tuple[np.ndarray, np.ndarray | None, str]:
    """A WAV as (mid, side or None, kind) at RATE (split)."""
    import soundfile as sf
    x, rate = sf.read(str(path), dtype="float32", always_2d=True)
    return split(x, rate)


# --------------------------------------------------------------------------
# The decorrelator
# --------------------------------------------------------------------------

_DECOR: dict = {}


def velvet(seed: int = DECOR_SEED, rate: int = RATE) -> np.ndarray:
    """The velvet-noise sequence: one impulse of random sign per 1/DECOR_DENSITY s cell, at a random place in it,
    under exp(-t / DECOR_TAU_S), normalised to unit energy."""
    rng = np.random.default_rng(seed)
    n = int(round(DECOR_LEN_S * rate))
    cell = rate / DECOR_DENSITY
    k = int(n // cell)
    pos = (np.arange(k) * cell + rng.random(k) * (cell - 1)).astype(int)
    v = np.zeros(n)
    v[pos] = rng.choice([-1.0, 1.0], k) * np.exp(-pos / (DECOR_TAU_S * rate))
    return v / math.sqrt(float(np.dot(v, v)))


def highpass_fir(hz: float = DECOR_HP_HZ, taps: int = DECOR_HP_TAPS, rate: int = RATE) -> np.ndarray:
    """A linear-phase windowed-sinc high-pass (Blackman), unity in the pass band."""
    t = np.arange(taps) - (taps - 1) / 2
    lp = 2 * hz / rate * np.sinc(2 * hz / rate * t) * np.blackman(taps)
    lp /= lp.sum()
    hp = -lp
    hp[(taps - 1) // 2] += 1.0
    return hp


def decorrelator(rate: int = RATE) -> np.ndarray:
    """The side's FIR: the velvet sequence through the high-pass, at DECOR_SIDE_DB."""
    if rate not in _DECOR:
        h = np.convolve(velvet(rate=rate), highpass_fir(rate=rate))
        _DECOR[rate] = (h * 10 ** (DECOR_SIDE_DB / 20)).astype(np.float64)
    return _DECOR[rate]


def fft_convolve(x: np.ndarray, h: np.ndarray, block: int = 1 << 16) -> np.ndarray:
    """x convolved with a short FIR h by overlap-add, the output as long as x (the tail past it dropped), float32."""
    x = np.asarray(x, np.float64)
    h = np.asarray(h, np.float64)
    n, m = len(x), len(h)
    if not n or not m:
        return np.zeros(n, np.float32)
    nfft = 1 << int(math.ceil(math.log2(block + m - 1)))
    H = np.fft.rfft(h, nfft)
    y = np.zeros(n + m - 1)
    for a in range(0, n, block):
        seg = x[a: a + block]
        out = np.fft.irfft(np.fft.rfft(seg, nfft) * H, nfft)[: len(seg) + m - 1]
        y[a: a + len(out)] += out
    return y[:n].astype(np.float32)


def decorrelate(mid: np.ndarray, rate: int = RATE) -> np.ndarray:
    """A mono source's side (A58 (1), ambience): the decorrelator's output on it. The mid is left as it is, so the mono
    fold is the source exactly; the stereo adds at most 10 log10(1 + 10^(DECOR_SIDE_DB / 10)) = 0.97 dB of power and the
    L/R correlation of the result is (1 - k^2) / (1 + k^2) = 0.6 (k the side's gain) for a broadband source."""
    return fft_convolve(mid, decorrelator(rate))


# --------------------------------------------------------------------------
# Measures and lints
# --------------------------------------------------------------------------

def _db(p: float) -> float:
    return 10 * math.log10(p) if p > 0 else -math.inf


def measure(st: np.ndarray, a: int = 0, b: int | None = None) -> dict:
    """The stereo measures of samples [a, b) of an (n, 2) programme: inter-channel correlation (energy-weighted, the
    correlation meter's long-term reading), the mono fold-down loss (the stereo power over the fold's, in dB: 0 for a
    centred source, 3 for two uncorrelated channels, infinite for two that cancel), the L/R balance in dB (+: left
    louder) and the RMS of each channel in dBFS. ``judged`` is False when both channels are under GATE_DBFS."""
    seg = np.asarray(st[a:b], np.float64)
    n = len(seg)
    if not n:
        return {"judged": False, "n": 0}
    l, r = seg[:, 0], seg[:, 1]
    ll, rr, lr = float(np.dot(l, l)), float(np.dot(r, r)), float(np.dot(l, r))
    rms_l = 10 * math.log10(ll / n) if ll > 0 else -math.inf          # dBFS RMS (10 log10 of the mean square)
    rms_r = 10 * math.log10(rr / n) if rr > 0 else -math.inf
    judged = max(rms_l, rms_r) > GATE_DBFS
    ff = (ll + rr + 2 * lr) / 2                     # the fold's power: ((L + R) * G)^2 summed
    loss = (_db(ll + rr) - _db(ff)) if ff > 0 else (FOLD_LOSS_CAP_DB if ll + rr > 0 else 0.0)
    out = {"judged": bool(judged), "n": n, "rms_l_dbfs": _round(rms_l), "rms_r_dbfs": _round(rms_r),
           "correlation": round(lr / math.sqrt(ll * rr), 4) if ll > 0 and rr > 0 else None,
           "fold_loss_db": round(min(loss, FOLD_LOSS_CAP_DB), 3),
           "balance_db": _round(_db(ll) - _db(rr)) if ll > 0 and rr > 0 else None}
    return out


FOLD_LOSS_CAP_DB = 120.0            # a fold that cancels entirely reads as this (JSON has no infinity)


def _round(v: float, k: int = 3):
    """A finite value rounded; None for a level of digital silence (JSON has no infinity)."""
    return round(v, k) if math.isfinite(v) else None


def worst_windows(st: np.ndarray, a: int = 0, b: int | None = None, *, win_s: float = WINDOW_S, k: int = 3,
                  rate: int = RATE) -> list[dict]:
    """The k windows of the lowest correlation over [a, b) (the correlation meter's 1 s reading), gated."""
    b = len(st) if b is None else min(b, len(st))
    w = int(win_s * rate)
    out = []
    for i in range(a, b - w + 1, w):
        m = measure(st, i, i + w)
        if m["judged"] and m["correlation"] is not None:
            out.append({"at_s": round(i / rate, 3), "correlation": m["correlation"], "fold_loss_db": m["fold_loss_db"]})
    return sorted(out, key=lambda e: e["correlation"])[:k]


def sections_ok(st: np.ndarray, sections: list[dict], *, rate: int = RATE) -> tuple[list[dict], list[str]]:
    """Each section ({id, start_s, end_s}) measured; the problems: a judged section whose correlation is under
    CORR_MIN (out of phase) or whose mono fold loses more than FOLD_LOSS_MAX_DB."""
    rows, bad = [], []
    for s in sections:
        a, b = int(round(s["start_s"] * rate)), int(round(s["end_s"] * rate))
        m = measure(st, max(0, a), min(len(st), b))
        rows.append(dict(id=s["id"], start_s=round(s["start_s"], 3), end_s=round(s["end_s"], 3), **m))
        if not m["judged"]:
            continue
        c = m["correlation"]
        if c is not None and c < CORR_MIN:
            bad.append(f"{s['id']} ({s['start_s']:.2f} to {s['end_s']:.2f} s): correlation {c:+.3f}, under {CORR_MIN:g} "
                       "(out of phase)")
        if m["fold_loss_db"] > FOLD_LOSS_MAX_DB:
            bad.append(f"{s['id']} ({s['start_s']:.2f} to {s['end_s']:.2f} s): the mono fold loses "
                       f"{m['fold_loss_db']:.2f} dB, over {FOLD_LOSS_MAX_DB:g}")
    return rows, bad


def sections_ok_ms(mid: np.ndarray, side: np.ndarray, sections: list[dict], *, rate: int = RATE):
    """sections_ok on a bus given as its mid and side, each section built in stereo on its own (never the whole bus)."""
    rows, bad = [], []
    for sec in sections:
        a, b = max(0, int(round(sec["start_s"] * rate))), min(len(mid), int(round(sec["end_s"] * rate)))
        st = from_ms(mid[a:b], side[a:b]) if b > a else np.zeros((0, 2), np.float32)
        r, bb = sections_ok(st, [dict(sec, start_s=0.0, end_s=(b - a) / rate)], rate=rate)
        r[0].update(start_s=round(sec["start_s"], 3), end_s=round(sec["end_s"], 3))
        rows += r
        bad += [x.replace(f"(0.00 to {(b - a) / rate:.2f} s)", f"({sec['start_s']:.2f} to {sec['end_s']:.2f} s)") for x in bb]
    return rows, bad


def balance_over(st: np.ndarray, spans: list[tuple[float, float]], *, rate: int = RATE) -> dict:
    """The L/R balance over the union of spans (s): 10 log10 of the left channel's energy over the right's."""
    ll = rr = 0.0
    n = 0
    for a, b in spans:
        i, j = max(0, int(round(a * rate))), min(len(st), int(round(b * rate)))
        if j <= i:
            continue
        seg = np.asarray(st[i:j], np.float64)
        ll += float(np.dot(seg[:, 0], seg[:, 0]))
        rr += float(np.dot(seg[:, 1], seg[:, 1]))
        n += j - i
    if n == 0 or ll <= 0 or rr <= 0:
        return {"judged": False, "seconds": round(n / rate, 3), "balance_db": None}
    return {"judged": True, "seconds": round(n / rate, 3), "balance_db": round(_db(ll) - _db(rr), 3)}


def dialogue_centred(st: np.ndarray, voice_st: np.ndarray | None, spans: list[tuple[float, float]],
                     *, rate: int = RATE) -> tuple[dict, list[str]]:
    """A58 (3) dialogue-centre: over the dialogue's speech spans, the programme's L/R balance is within
    +-CENTRE_TOL_DB, and the voice bus itself (when given) is exactly centred (within 0.01 dB)."""
    prog = balance_over(st, spans, rate=rate)
    bad = []
    if prog["judged"] and abs(prog["balance_db"]) > CENTRE_TOL_DB:
        bad.append(f"the programme's L/R balance over {prog['seconds']:.1f} s of dialogue is {prog['balance_db']:+.2f} dB "
                   f"(within +-{CENTRE_TOL_DB:g})")
    ev = {"programme": prog, "tol_db": CENTRE_TOL_DB}
    if voice_st is not None:
        v = balance_over(voice_st, spans, rate=rate)
        ev["voice_bus"] = v
        if v["judged"] and abs(v["balance_db"]) > 0.01:
            bad.append(f"the voice bus is not centred: {v['balance_db']:+.3f} dB")
    return ev, bad


def link_duck(music_st: np.ndarray, duck: np.ndarray) -> np.ndarray:
    """A29 (8), A37, A58: the duck on a stereo music bus, one gain on both channels (linked): the image never moves."""
    d = np.asarray(duck, np.float32)[: len(music_st)]
    return (np.asarray(music_st, np.float32)[: len(d)] * d[:, None]).astype(np.float32)
