"""void document: the on-film motion system, frame-exact in pure Python.

Everything here is a function of time. Nothing keeps state, nothing writes a
file (except the demo under ``__main__``), and every curve has a closed form,
so the studio renders the same pixel for the same ``t`` on every run.

    python design/brand-kit/motion.py            # 6 s demo strip -> design/brand-kit/demo/
    python design/brand-kit/motion.py --table    # preset table (settle times)

It lives in the studio engine (``studio/engine/motion.py``), which renders
films with it; ``design/brand-kit/motion.py`` re-exports it so the kit's CLI
and preview keep working from the kit folder.

Grammar: design/brand-kit/BRAND-KIT.md (the spec this implements),
films/GRAMMAR.md 4, 7 and 9 (the rules it obeys). Colours cite
design/tokens.css; there is no other colour source.

Frame coordinates are fractions of the frame, so 1920x1080 and 1280x720 render
the same picture. Springs are Hooke's law with viscous damping, solved in
closed form (no integrator, no dt drift). Exits never spring: an arrival is a
spring, a departure is a fade.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps, features
from PIL import __version__ as PIL_VERSION

# --------------------------------------------------------------------------
# Palette. Every tuple cites a custom property in design/tokens.css, except
# the film's black: on film, black is black with every pixel off (founder ruling
# 2026-10-10 from the teaser), so card grounds, black under a voice, pillarbox
# and letterbox fields and a dip's black hold are RGB 0,0,0. The site's theatre
# black (--doc-black) stays as tokens.css has it.
# --------------------------------------------------------------------------

PALETTE = {
    "black": (0, 0, 0),             # film black, all pixels off (founder ruling; the site uses --doc-black)
    "letterbox": (0, 0, 0),         # pillarbox and letterbox fields: the same black
    "bone": (237, 226, 207),        # --doc-bone   #ede2cf  text and controls
    "safelight": (237, 162, 60),    # --doc-safelight #eda23c  "this is real"
    "cold": (47, 95, 168),          # --doc-cold   #2f5fa8  AI-GENERATED, DRAWN
    "mark_text": (255, 246, 227),   # --mark-text  oklch(from bone l+0.06)
    "ink": (28, 23, 18),            # --doc-ink    #1c1712  the lockup's type and mark on the record's paper (title v12)
}
MARK_SCRIM_ALPHA = 0.60             # --mark-scrim: black at 60%
MARK_HUE = {                        # GRAMMAR 4, amendment A1: hue is a bar, never text
    "ARCHIVE": PALETTE["safelight"],
    "RECONSTRUCTED": PALETTE["bone"],
    "AI-GENERATED": PALETTE["cold"],
    "DRAWN": PALETTE["cold"],
    "CARD": PALETTE["bone"],
}

# --------------------------------------------------------------------------
# Fonts: paths only. Defaults resolve to the self-hosted @fontsource files the
# site already loads (design/fonts.css). FreeType reads the .woff directly.
# --------------------------------------------------------------------------

_FONTSOURCE = Path(__file__).resolve().parents[2] / "node_modules" / "@fontsource"


@dataclass(frozen=True)
class Fonts:
    display: str = str(_FONTSOURCE / "fraunces/files/fraunces-latin-300-normal.woff")
    display_italic: str = str(_FONTSOURCE / "fraunces/files/fraunces-latin-300-italic.woff")
    display_regular: str = str(_FONTSOURCE / "fraunces/files/fraunces-latin-400-normal.woff")
    structure: str = str(_FONTSOURCE / "inter/files/inter-latin-400-normal.woff")
    structure_medium: str = str(_FONTSOURCE / "inter/files/inter-latin-500-normal.woff")
    data: str = str(_FONTSOURCE / "jetbrains-mono/files/jetbrains-mono-latin-500-normal.woff")
    data_semibold: str = str(_FONTSOURCE / "jetbrains-mono/files/jetbrains-mono-latin-600-normal.woff")
    # the numerals on a Fraunces 300 line (BRAND-KIT 7a): mono 500 read bold there
    data_light: str = str(_FONTSOURCE / "jetbrains-mono/files/jetbrains-mono-latin-300-normal.woff")


@lru_cache(maxsize=256)
def _font(path: str, px: int) -> ImageFont.FreeTypeFont:
    """BASIC layout, pinned, everywhere the engine draws its Latin-only
    labels and numerals (marks, lower thirds, cards, credits): Pillow wheels
    built with raqm (CI's) shape and hint differently from one built without
    it (a laptop's), which moves glyph advances and antialiasing enough to
    shift the lower-third-contrast lint's ink extent between machines (the
    cross-machine flake this pin fixes). A Latin label never needs raqm's
    shaping, so BASIC costs nothing real and buys the same pixels
    everywhere. The one exception is ``subtitle_frame``'s RTL/Nastaliq cue
    text, which opens its own font through ``_font_raqm`` instead (complex
    scripts need raqm's shaping to read correctly at all; determinism there
    is secondary to correctness, and is reviewed, not linted, by eye)."""
    return ImageFont.truetype(path, max(1, px), layout_engine=ImageFont.Layout.BASIC)


@lru_cache(maxsize=32)
def _font_raqm(path: str, px: int) -> ImageFont.FreeTypeFont:
    """RAQM layout: only for ``subtitle_frame``'s rtl/nastaliq cue text, when
    ``features.check("raqm")`` says this Pillow build actually has it. Arabic
    and Urdu ligatures and right-to-left ordering need raqm's shaping to
    read correctly at all -- the one case this engine actually relies on
    it -- never used for the mark/label/lower-third/card Latin set, which
    ``_font`` keeps on BASIC everywhere so its pixels stay the same on
    every machine."""
    return ImageFont.truetype(path, max(1, px), layout_engine=ImageFont.Layout.RAQM)


def text_toolchain_versions() -> dict:
    """Everything that can move a glyph's rendered extent from machine to
    machine, for the ``lower-third-contrast`` lint's evidence (a reviewer's
    fact, never itself asserted against): the Pillow wheel, its FreeType and
    whether raqm shaping is actually compiled in and would apply if ``_font``
    did not pin BASIC, and numpy (the lint's own pixel arithmetic)."""
    try:
        freetype = features.version("freetype2")
    except Exception:
        freetype = None
    raqm_enabled = False
    raqm = None
    try:
        raqm_enabled = bool(features.check("raqm"))
        if raqm_enabled:
            raqm = features.version("raqm")
    except Exception:
        pass
    return {"pillow": PIL_VERSION, "freetype": freetype, "raqm": raqm, "raqm_enabled": raqm_enabled,
            "numpy": np.__version__}


# --------------------------------------------------------------------------
# Springs: closed-form damped harmonic motion.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Spring:
    """x(t): displacement from rest, starting at x0 = 1 with v0 = 0.
    progress(t) = 1 - x(t). ``eps`` is the settle threshold on |x|."""

    name: str
    k: float      # stiffness, N/m
    c: float      # damping, N s/m
    m: float      # mass, kg
    eps: float = 0.005
    says: str = ""

    @property
    def omega0(self) -> float:
        return math.sqrt(self.k / self.m)

    @property
    def zeta(self) -> float:
        return self.c / (2.0 * math.sqrt(self.k * self.m))

    def x(self, t: float, x0: float = 1.0, v0: float = 0.0) -> float:
        if t <= 0.0:
            return x0
        w0, z = self.omega0, self.zeta
        if z < 1.0:                                   # underdamped
            wd = w0 * math.sqrt(1.0 - z * z)
            a = (v0 + z * w0 * x0) / wd
            return math.exp(-z * w0 * t) * (x0 * math.cos(wd * t) + a * math.sin(wd * t))
        if abs(z - 1.0) < 1e-9:                       # critically damped
            return (x0 + (v0 + w0 * x0) * t) * math.exp(-w0 * t)
        s = w0 * math.sqrt(z * z - 1.0)               # overdamped
        r1, r2 = -z * w0 + s, -z * w0 - s
        b = (v0 - r1 * x0) / (r2 - r1)
        a = x0 - b
        return a * math.exp(r1 * t) + b * math.exp(r2 * t)

    def progress(self, t: float) -> float:
        return 1.0 - self.x(t)

    def overshoot(self) -> float:
        """Peak of progress above 1, as a fraction (0 for zeta >= 1)."""
        z = self.zeta
        if z >= 1.0:
            return 0.0
        return math.exp(-math.pi * z / math.sqrt(1.0 - z * z))

    def settle_time(self, dt: float = 0.001, horizon: float = 6.0) -> float:
        """First t after which |x| stays below eps (scanned at 1 ms)."""
        n = int(horizon / dt)
        last = 0
        for i in range(n):
            if abs(self.x(i * dt)) >= self.eps:
                last = i
        return (last + 1) * dt

    def frames(self, fps: float) -> int:
        return math.ceil(self.settle_time() * fps)

    def css_linear(self, n: int = 20) -> str:
        """A CSS linear() easing sampled over the settle time, for previews."""
        T = self.settle_time()
        pts = []
        for i in range(n + 1):
            u = i / n
            p = self.progress(u * T)
            pts.append(f"{p:.4f} {u * 100:.1f}%")
        pts[-1] = "1 100%"
        return "linear(" + ", ".join(pts) + ")"


# The four arrivals. Damping sits at or just under critical: the eye feels the
# exponential settle (a spring, not a bezier) and never sees a bounce.
STAMP = Spring("stamp", 420, 40, 1.0, says="a rule is drawn; the watermark's corners close")
SETTLE = Spring("settle", 170, 24, 1.0, says="a line of a lower third or a card takes its place")
ARRIVE = Spring("arrive", 110, 20, 1.1, says="a title, the largest thing on the frame, arrives")
DRIFT = Spring("drift", 48, 14, 1.2, says="the watermark settles at the open; the chapter rule grows")
# A16 (founder revamp, 2026-10-10): on-screen information is subtle. The provenance label and the lower
# third's lines arrive on `whisper`: a quiet, near-critical spring that settles in 9 frames with no visible
# travel, so the words seem to surface rather than land.
WHISPER = Spring("whisper", 380, 38, 1.0, says="a provenance label or a lower third's line surfaces, then is let go")
# A32 (R5b, BRAND-KIT 13): a line drawn on over an archive map arrives along its length on `trace`, slow
# enough for the eye to follow it across the frame (zeta 0.88, settles in 1.56 s; its 0.31% overshoot is
# clamped, so a line never draws past its cited end). `drift` is too quick for that and `rostrum` is a camera curve.
TRACE = Spring("trace", 14, 7.5, 1.3, says="a line is drawn on over an archive map, along its length")
PRESETS = (STAMP, SETTLE, ARRIVE, DRIFT, WHISPER, TRACE)

# --------------------------------------------------------------------------
# Eases (closed form) for fades, dissolves, dips and the rostrum move.
# --------------------------------------------------------------------------


def clamp01(u: float) -> float:
    return 0.0 if u < 0.0 else 1.0 if u > 1.0 else u


def ease_in_quad(u: float) -> float:
    u = clamp01(u)
    return u * u


def ease_out_quad(u: float) -> float:
    u = clamp01(u)
    return 1.0 - (1.0 - u) * (1.0 - u)


def ease_in_sine(u: float) -> float:
    return 1.0 - math.cos(0.5 * math.pi * clamp01(u))


def ease_out_sine(u: float) -> float:
    return math.sin(0.5 * math.pi * clamp01(u))


def sine_inout(u: float) -> float:
    """sketch.py's ease: symmetric, breathes at both ends. Kept for HOLD-less
    very short moves (under 2 s); the rostrum curve replaces it elsewhere."""
    return 0.5 - 0.5 * math.cos(math.pi * clamp01(u))


def smoothstep(u: float) -> float:
    u = clamp01(u)
    return u * u * (3.0 - 2.0 * u)


def rostrum(t: float, dur: float, ramp: float = 0.9) -> float:
    """Position 0..1 of a motion-control rostrum camera: velocity ramps up with
    a smoothstep over ``ramp`` seconds, holds constant, ramps down. The move
    spends most of the shot at one speed, which is what a documentary Ken Burns
    should feel like. Closed form (the integral of the smoothstep ramp is
    r * (u^3 - u^4 / 2)). ramp is clipped to 30% of the duration."""
    if dur <= 0.0:
        return 1.0
    r = min(ramp, 0.3 * dur)
    t = min(max(t, 0.0), dur)
    vmax = 1.0 / (dur - r)
    if t < r:
        u = t / r
        return vmax * r * (u ** 3 - 0.5 * u ** 4)
    if t <= dur - r:
        return vmax * (0.5 * r + (t - r))
    u = (dur - t) / r
    return 1.0 - vmax * r * (u ** 3 - 0.5 * u ** 4)


def rostrum_v(t: float, dur: float, v0: float = 0.0, v1: float = 0.0, ramp: float = 0.9) -> float:
    """``rostrum`` that may enter and leave moving (A54, entering mid-move): the
    velocity (a share of the leg a second) ramps on a smoothstep from ``v0``
    to the cruise over ``ramp`` seconds, holds, and ramps down to ``v1``, so a
    leg that opens a still or lands into a creep is never from rest and never
    a dead stop. ``v0 = v1 = 0`` is ``rostrum`` exactly. Each end speed is
    clipped to the leg's own mean (1 / dur), where the leg runs at one speed
    (a creep). Closed form, as ``rostrum``."""
    if dur <= 0.0:
        return 1.0
    v0 = min(max(v0, 0.0), 1.0 / dur)
    v1 = min(max(v1, 0.0), 1.0 / dur)
    r = min(ramp, 0.3 * dur)
    t = min(max(t, 0.0), dur)
    vmax = (1.0 - r * (v0 + v1) / 2.0) / (dur - r)
    if t < r:
        u = t / r
        return v0 * t + (vmax - v0) * r * (u ** 3 - 0.5 * u ** 4)
    if t <= dur - r:
        return r * (v0 + vmax) / 2.0 + vmax * (t - r)
    s = dur - t
    u = s / r
    return 1.0 - (v1 * s + (vmax - v1) * r * (u ** 3 - 0.5 * u ** 4))


def creep_rate(pan: float, zl: float) -> float:
    """A54: the creep's own speed as a share of a leg a second, for a leg of
    ``pan`` (frame shares) and ``zl`` (zoom, a log ratio): the leg taken at
    ``TOUR['creep_drift_per_s']`` and ``TOUR['creep_scale_per_s']``. 0 for a
    leg that does not move."""
    tc = max(pan / TOUR["creep_drift_per_s"], zl / math.log(1.0 + TOUR["creep_scale_per_s"]))
    return 0.0 if tc <= 1e-12 else 1.0 / tc


def enter_moving(segs: list[dict], dist) -> list[dict]:
    """A54 (entering mid-move, founder 2026-10-18): each segment's end speeds
    ``v0``/``v1`` (``rostrum_v``). The still's first segment enters at the
    creep's speed (never from rest after a cut), its last leaves at it (never
    a dead stop before one), a creep runs at one speed, and a leg next to a
    creep slows to (or rises from) the creep's speed rather than stopping.
    A short ``hold`` between two legs keeps its rest. ``dist(a, b)`` is
    (pan, zoom log) for a segment's two framings. In place; returns segs."""
    live = [g for g in segs if g["t1"] - g["t0"] > 1e-9]       # a zero-length segment is no neighbour
    for g in segs:
        g["v0"] = g["v1"] = 0.0
    n = len(live)
    for i, g in enumerate(live):
        v = min(creep_rate(*dist(g["a"], g["b"])), 1.0 / (g["t1"] - g["t0"]))
        creep = g["kind"] == "creep"
        g["v0"] = v if (i == 0 or creep or live[i - 1]["kind"] == "creep") else 0.0
        g["v1"] = v if (i == n - 1 or creep or (i + 1 < n and live[i + 1]["kind"] == "creep")) else 0.0
    return segs


def eased(g: dict, t: float) -> float:
    """The eased share 0..1 of segment ``g`` at shot time ``t`` (``rostrum_v``
    with its own ``v0``/``v1``, none for a segment built before A54)."""
    if g["t1"] <= g["t0"]:
        return 1.0
    return rostrum_v(t - g["t0"], g["t1"] - g["t0"], g.get("v0", 0.0), g.get("v1", 0.0))


def dissolve_weight(t: float, dur: float) -> float:
    """Weight of the incoming shot during a dissolve (GRAMMAR 7.3: 0.5 to 1.5 s,
    same mark class only). Sine in-out: both pictures are held a beat longer at
    the ends than a linear mix gives, and the mid-point is at exactly 0.5."""
    return sine_inout(t / dur) if dur > 0 else 1.0


DIP_HOLD_MIN_FRAMES = 2            # E15: a dip's black hold is never shorter than 2 frames (BRAND-KIT 6, 11c)
_DIP_EPS = 1e-9                    # frame times are floats: a frame on the hold's edge is in the hold


def dip_hold_s(dur: float, hold: float = 0.10, fps: float = 24.0) -> float:
    """Seconds of black at the bottom of a dip of ``dur`` seconds: ``hold`` of
    the duration, and never under DIP_HOLD_MIN_FRAMES frames (E15: at 0.5 s
    the 10% hold was 1.2 frames, so a frame-sampled dip showed one black frame)."""
    return max(hold * dur, DIP_HOLD_MIN_FRAMES / fps)


def dip_level(t: float, dur: float, hold: float = 0.10, fps: float = 24.0) -> float:
    """Picture level 0..1 through a dip to black of ``dur`` seconds: fade out
    (ease-in, the picture is released), black for ``dip_hold_s`` centred on
    the cut, fade in (ease-out, the next picture arrives). The fades share
    what the hold leaves: 45% each when the hold is 10% of the dip."""
    if dur <= 0:
        return 1.0
    u = t / dur
    a = 0.5 * (1.0 - min(1.0, dip_hold_s(dur, hold, fps) / dur))
    if u < a - _DIP_EPS:
        return 1.0 - ease_in_quad(u / a) if a > 0 else 0.0
    if u <= 1.0 - a + _DIP_EPS:
        return 0.0
    return ease_out_quad((u - (1.0 - a)) / a)


def dip_black_frames(dur: float, fps: float = 24.0) -> int:
    """How many frames of a dip of ``dur`` seconds, its cut on a frame, are
    entirely black when the dip is sampled at ``fps`` (the renderer samples
    frame k after the cut at ``dur / 2 + k / fps``)."""
    n = int(math.ceil(dur * fps)) + 1
    return sum(1 for k in range(-n, n + 1) if 0.0 <= dur / 2 + k / fps <= dur and dip_level(dur / 2 + k / fps, dur, fps=fps) <= 0.0)


def fade_out(t: float, end: float, dur: float) -> float:
    """1 until end - dur, then an ease-in fade to 0 at ``end``."""
    if t <= end - dur:
        return 1.0
    return 1.0 - ease_in_quad((t - (end - dur)) / dur)


def fade_in(t: float, start: float, dur: float, ease=ease_out_sine) -> float:
    if t <= start:
        return 0.0
    return ease((t - start) / dur)


def let_go(t: float, end: float, dur: float) -> float:
    """A16's departure ("ease out"): 1 until end - dur, then a sine in-out fade
    to 0 at ``end``. Gentler than ``fade_out``'s ease-in: a quiet element is
    let go, not released, so its last frames thin out instead of dropping."""
    if t <= end - dur:
        return 1.0
    if t >= end:
        return 0.0
    return 1.0 - sine_inout((t - (end - dur)) / dur)


# --------------------------------------------------------------------------
# Layout in fractions of the frame. BRAND-KIT.md section 3 and 4 are the spec;
# these numbers are that spec.
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Layout:
    W: int
    H: int

    def w(self, pct: float) -> float:
        return pct / 100.0 * self.W

    def h(self, pct: float) -> float:
        return pct / 100.0 * self.H

    def px(self, pct_h: float) -> int:
        return max(1, round(pct_h / 100.0 * self.H))


LT = dict(                 # lower third (A16: quieter than the G2 kit in size, weight and opacity; it comes and goes)
    x=4.0,                 # % of W, left edge (aligned with the provenance glyph)
    bottom=92.0,           # % of H, bottom edge of the last line's box
    max_w=56.0,            # % of W
    rule_len=5.0,          # % of W (was 7.5)
    rule_h=0.14,           # % of H (1.5 px at 1080p; was 0.19)
    # font sizes, % of H (were 4.4, 2.8, 2.3). The source line was 1.8 (7.0 px on a 693 px landscape phone, at the
    # floor): 2.2 since the cinematography pass (founder, 2026-10-17), so it reads at 8.6 px (PHONE)
    flag=2.0, name=3.3, role=2.1, source=2.2,
    lh_flag=1.4, lh_name=1.1, lh_role=1.3, lh_source=1.3,
    gap_flag=0.5, gap_rule=0.6, gap_name=0.5, gap_role=0.4,   # % of H
    # Flagged (partisan-source) form: the flag stays the first and largest line, set in
    # Fraunces 300 italic above the rule; the name steps down under it, so the viewer
    # learns whose account this is before who speaks. The source must fit one line.
    flag_f=2.9, name_f=2.7, lh_flag_f=1.1, gap_flag_f=0.4, gap_rule_f=0.5, gap_role_f=0.35,
    rise=0.35,             # % of H, the vertical travel of an arriving line (was 0.8)
    stagger=4 / 24,        # s between arrivals (4 frames at 24 fps)
    exit=0.6,              # s, the departure (let_go, sine in-out; was a 0.5 s ease-in)
    hold=4.0,              # s the block holds after its last line settles, then it goes (A16)
    wash=0.36,             # peak alpha of the wash (was 0.5)
    wash_w=52.0,           # % of W the wash reaches (was 62)
    wash_feather=4.0,      # % of H above the block
    a_flag=0.94, a_name=0.88, a_role=0.74, a_source=0.62, a_rule=0.55,   # text opacity per line (was 1.0; rule 0.85)
    wash_contrast=4.5,     # WCAG target the wash must clear against its faintest line (founder ruling 2026-11-07, A16)
    wash_cap=0.70,         # the deepened peak never exceeds this ("Kit form, deeper.", founder ruling 2026-11-07)
    wash_w_cap=50.0,       # the deepened reach never exceeds this, % of W (same ruling: "capped at 50% of W")
    wash_pad=2.0,          # % of W past the ink's own measured end before the deepened wash starts to feather out
    wash_feather_x=10.0,   # % of W over which the deepened wash feathers from its plateau to nothing
)
# A16's lower third is on screen for at most its arrival, LT.hold and its departure, whatever the screenplay's end.
LT_MAX_S = 3 * LT["stagger"] + WHISPER.settle_time() + LT["hold"] + LT["exit"]
# A16: the provenance label and the class glyph. The glyph (a small mark in the class hue) stays on every frame.
# A31 (R2, founder 2026-10-11): bottom right, smaller and fainter, and the label surfaces only when the class or the
# year changes (BRAND-KIT 12). A42 (founder, 2026-10-17: "the dot is the only source indicator. Its label grows out
# of the dot, lingers, then folds back into it. On a long clip it animates again after an interval"): the label grows
# leftward out of the glyph (a reveal anchored at the glyph, on `whisper`, its opacity rising with it), holds
# LABEL.hold, folds back into the glyph over LABEL.exit (the mirror, on let_go), and within one shot that keeps its
# class and year it grows again LABEL.repeat_s after the last surfacing (BRAND-KIT 12a).
LABEL = dict(
    right=4.0,             # % of W from the frame's right edge to the glyph box's right edge (the watermark's right inset)
    bottom=5.0,            # % of H from the frame's bottom edge to the glyph box's bottom edge (the watermark's top inset)
    glyph=0.85,            # % of H, the glyph's diameter (9 px at 1080p, 6 at 720p), never under 4 px
    glyph_min_px=4,
    size=2.0,              # % of H, the label's text (22 px at 1080p, 7.8 on a 693 px landscape phone; 1.6 until the
                           # cinematography pass, founder 2026-10-17: 6.2 px there, under PHONE's floor; A16 was 1.85)
    gap=0.55,              # em of the label's size between the text and the glyph
    alpha=0.6,             # the label text's opacity (A16 was 0.72; the G2 plate's text was opaque on a 60% scrim)
    feather=0.35,          # em: the soft edge of the reveal (A42), so the fold reads as a fold, not a wipe's hard line
    shadow=0.42,           # alpha of the soft black shadow under the text and around the glyph (no box)
    blur=0.11,             # % of H, the shadow's blur radius
    halo=0.12,             # % of H, the dark contact ring around the glyph (at least 1 px)
    hold=2.0,              # s the label holds after it has surfaced (A16 was 3.0)
    exit=0.75,             # s, its fold back into the glyph (let_go)
    repeat_s=40.0,         # s (A42): within one shot of one class and year the label grows again this long after it last did
    repeat_tail=1.0,       # s (A42): a repeat folds at least this long before the shot's cut, or it is not made
    fade=4 / 24,           # s, the glyph's linear crossfade when the class changes (GRAMMAR 4.1, 4 frames)
)
LABEL_MAX_S = WHISPER.settle_time() + LABEL["hold"] + LABEL["exit"]
# A31 (CoS 2026-10-11): the AI-GENERATED label is a truth label, up for the whole shot; it keeps A16's size and
# opacity so it stays readable at the new, smaller corner.
# Cinematography pass (2026-10-17): the other labels grew from 1.6 to 2.0, so this one grows from 1.85 to 2.3 and stays
# the larger, as A31 meant it (a truth label is never the smaller of the two)
LABEL_AI = dict(size=2.3, alpha=0.72,
                # a heavier shadow (CoS 2026-10-11): darker, wider and denser than the others', so the words hold on a
                # bright, busy ground at 720p; the other classes keep LABEL.shadow, LABEL.blur and a gain of 1.8
                shadow=0.78, blur=0.16, gain=2.8)
LABEL_SHADOW_GAIN = 1.8


def label_shadow(cls: str | None) -> tuple[float, float, float]:
    """The label's shadow for a class: alpha, blur (% of H) and gain on the blurred coverage."""
    if cls == "AI-GENERATED":
        return LABEL_AI["shadow"], LABEL_AI["blur"], LABEL_AI["gain"]
    return LABEL["shadow"], LABEL["blur"], LABEL_SHADOW_GAIN


def label_type(cls: str | None) -> tuple[float, float]:
    """The label's size (% of H) and opacity for a class."""
    if cls == "AI-GENERATED":
        return LABEL_AI["size"], LABEL_AI["alpha"]
    return LABEL["size"], LABEL["alpha"]
# The class glyph's shape, so classes that share a hue still differ (DRAWN and AI-GENERATED are both cold blue).
# Every shape but the ring is solid at its centre; only the square is solid at its top-left corner; only the ring is
# hollow at its centre (A31, CoS 2026-10-11: CARD gets a ring, so a card's bone mark no longer reads as RECONSTRUCTED's
# bone dot). The mark-coverage lint compares the centre and the corner with what the shot's own class composes there
# over the picture before the mark, so every shape is told apart from every other at the same hue. At 4 to 9 px a dot
# and a diamond read alike, so an AI-GENERATED shot also keeps its label up for the whole shot (A16 refined).
GLYPH_SHAPE = {"ARCHIVE": "dot", "RECONSTRUCTED": "dot", "CARD": "ring", "DRAWN": "square", "AI-GENERATED": "diamond"}
RING_STROKE = 0.25                 # the ring's stroke, a share of the glyph's diameter (at least 1 px): hollow at the centre
CLASS_WORD = {"ARCHIVE": "Archive", "RECONSTRUCTED": "Reconstructed", "AI-GENERATED": "AI-generated", "DRAWN": "Drawn",
              "CARD": "void document"}
WM = dict(box=6.0, right=4.0, top=5.0, opacity=0.36, spread=0.08, halo=0.22, fade=0.5)   # A16: was 0.6 and 0.35
SUB = dict(size=3.9, bottom=93.0, max_w=84.0, gap=1.2, lh=1.45, lh_nastaliq=1.9)
CHAPTER = dict(title=5.6, dates=2.6, rule_len=6.0, rule_h=0.19, baseline=47.0, rise=0.6, exit=0.4)
SILENT = dict(size=4.0, lh=1.35, searched=2.6, max_w=76.0, fade=0.75, stagger=0.33,
              # E15: every element of a statement card is drawn; the block sits in the safe band (% of H) and
              # steps down in size (never under min_scale) rather than lose a word
              gap=1.2, safe_top=10.0, safe_bottom=90.0, min_scale=0.75, scale_step=0.05)
TITLE = dict(size=7.0, wordmark=2.6, rise=0.6, exit=0.67, gap=2.2)
CREDITS = dict(size=2.4, lh=1.5, heading=1.85, speed=5.2, fade_in=1.0, col_w=70.0)

# Phone legibility (cinematography pass, founder 2026-10-17): the house's small screen is a landscape phone, the
# 16:9 frame 693 px wide (a portrait phone shows a thumbnail). Every text a viewer must read renders at PHONE.min_px or
# more there. The glyphs are marks, not text, and are not measured. Guidance (`phone-legibility`), never a refusal.
PHONE = dict(width_px=693, min_px=7.0)


# --------------------------------------------------------------------------
# Drawing helpers (private). All return or mutate RGBA layers; composition is
# always alpha_composite onto a copy of the input frame.
# --------------------------------------------------------------------------

# a digit is what str.isdigit() calls one, superscripts too ("km²"): the router and the card-numerals-mono lint share it
_DIGIT = r"[\d¹²³⁰⁴⁵⁶⁷⁸⁹]"
_NUM = re.compile(rf"({_DIGIT}[{_DIGIT[1:-1]},.:]*{_DIGIT}|{_DIGIT})")


def _rgba(rgb, a: float):
    return (rgb[0], rgb[1], rgb[2], int(round(255 * clamp01(a))))


def _runs(text: str):
    """Split text into (fragment, is_numeral) runs so numerals ride the data face."""
    out = []
    for i, part in enumerate(_NUM.split(text)):
        if part:
            out.append((part, i % 2 == 1))
    return out


def _measure(text: str, font: ImageFont.FreeTypeFont, data_font: ImageFont.FreeTypeFont | None) -> float:
    if data_font is None:
        return font.getlength(text)
    return sum((data_font if num else font).getlength(frag) for frag, num in _runs(text))


def _draw_mixed(d: ImageDraw.ImageDraw, xy, text: str, font, data_font, fill):
    """Draw text at baseline xy; numeral runs use data_font (tabular by nature)."""
    x, y = xy
    if data_font is None:
        d.text((x, y), text, font=font, fill=fill, anchor="ls")
        return
    for frag, num in _runs(text):
        f = data_font if num else font
        d.text((x, y), frag, font=f, fill=fill, anchor="ls")
        x += f.getlength(frag)


# BRAND-KIT 7a (brand audit 2026-11-02): a numeral on a Fraunces 300 line is JetBrains Mono 300 at this share of the
# line's size. Measured on the @fontsource files: Fraunces' figures stand about 0.71 em and JetBrains Mono's about 0.735 em, so 97%
# puts both on one figure height; mono 300's stem at 97% is Fraunces 300's within a pixel at every card size, where mono
# 500 at 94% (the structure face's numerals, BRAND-KIT 11) has a stem about a quarter heavier and read bold.
# test_card_numerals.py holds both to the faces.
DISPLAY_NUMERALS = dict(scale=0.97)


def display_data_font(fonts: "Fonts", px: int) -> ImageFont.FreeTypeFont:
    """The data face for the numerals of a Fraunces 300 line drawn at ``px``."""
    return _font(fonts.data_light, max(1, round(px * DISPLAY_NUMERALS["scale"])))


@lru_cache(maxsize=64)
def font_family(path: str) -> str:
    """The family name the font file states (its name table, typographic family first)."""
    from fontTools.ttLib import TTFont
    with TTFont(path, lazy=True) as f:
        name = f["name"]
        rec = name.getName(16, 3, 1, 0x409) or name.getName(1, 3, 1, 0x409) or name.getName(1, 1, 0, 0)
        return str(rec) if rec is not None else Path(path).stem


def is_data_face(path: str) -> bool:
    """Whether the file is the house data face, JetBrains Mono (BRAND-KIT 7: every numeral)."""
    return "JetBrains Mono" in font_family(path)


class NumeralsOutsideMono(ValueError):
    """A digit about to be drawn on a card in a face other than JetBrains Mono (BRAND-KIT 7)."""


def text_spans(x: float, text: str, font, data_font, alpha: float = 1.0) -> list[dict]:
    """A line as its drawn spans from ``x``: each fragment, its x, its face and its opacity; numeral runs take
    ``data_font`` (when there is one). A card's layout records these and its drawer draws them and nothing else."""
    out = []
    runs = _runs(text) if data_font is not None else ([(text, False)] if text else [])
    for frag, num in runs:
        f = data_font if num else font
        out.append({"text": frag, "x": x, "font": f, "alpha": alpha})
        x += f.getlength(frag)
    return out


def numerals_outside_mono(spans) -> list[dict]:
    """Every span that holds a digit and is not set in JetBrains Mono: {text, digits, face}."""
    out = []
    for s in spans:
        if _NUM.search(s["text"]) and not is_data_face(s["font"].path):
            out.append({"text": s["text"], "digits": _NUM.findall(s["text"]) or [s["text"]],
                        "face": font_family(s["font"].path)})
    return out


def card_numeral_problems(layout: dict) -> list[dict]:
    """``card-numerals-mono`` (BRAND-KIT 7, GRAMMAR A28(g)): the digit runs a card layout (title, chapter, statement
    or credits) would set outside the mono face, read from the spans its drawer draws. Empty when every numeral is
    mono."""
    lines = list(layout.get("lines") or [])
    for e in layout.get("elements") or []:
        lines += e["lines"]
    lines += layout.get("headings") or []
    return numerals_outside_mono([s for ln in lines for s in ln.get("spans") or []])


def _draw_spans(d: ImageDraw.ImageDraw, baseline: float, spans, rgb, alpha: float):
    """Draw a layout's spans on ``baseline``. A digit outside the mono face is refused, never drawn."""
    bad = numerals_outside_mono(spans)
    if bad:
        raise NumeralsOutsideMono(f"a card would set {', '.join(x for b in bad for x in b['digits'])!r} in "
                                  f"{bad[0]['face']}; every numeral is JetBrains Mono (BRAND-KIT 7)")
    for s in spans:
        d.text((s["x"], baseline), s["text"], font=s["font"], fill=_rgba(rgb, alpha * s.get("alpha", 1.0)), anchor="ls")


def _draw_tracked(d: ImageDraw.ImageDraw, xy, text: str, font, fill, track_em: float):
    x, y = xy
    px = font.size
    for ch in text:
        d.text((x, y), ch, font=font, fill=fill, anchor="ls")
        x += font.getlength(ch) + track_em * px
    return x


def _tracked_width(text: str, font, track_em: float) -> float:
    return sum(font.getlength(ch) for ch in text) + track_em * font.size * max(0, len(text) - 1)


class TextOverflow(ValueError):
    """Text that does not fit where it is drawn. The engine never cuts text to
    fit (E15: a card lost its third element and three quotes lost their ends
    to a silent ``lines[:2]``); it refuses and says what does not fit."""


def _wrap(text: str, font, data_font, max_w: float, max_lines: int | None = None, what: str = "text") -> list[str]:
    """Greedy word wrap at ``max_w`` px. Every word is kept: past ``max_lines``
    lines this raises TextOverflow, it never drops a line."""
    words = text.split(" ")
    lines, cur = [], ""
    for w in words:
        cand = (cur + " " + w).strip()
        if cur and _measure(cand, font, data_font) > max_w:
            lines.append(cur)
            cur = w
        else:
            cur = cand
    if cur:
        lines.append(cur)
    if max_lines is not None and len(lines) > max_lines:
        raise TextOverflow(f"{what} wraps to {len(lines)} lines; at most {max_lines} fit: {text!r}")
    return lines


def _ws_words(text: str) -> str:
    return " ".join(str(text or "").split())


class TextUndrawable(TextOverflow):
    """A character with no glyph in the font that would draw it: FreeType
    would draw the font's empty box (.notdef) in its place, which is a word
    cut as surely as a dropped line (E15)."""


SAFE_W = 90.0                      # % of W: a one-line text (a card's title, a chapter line, its dates) stays inside


@lru_cache(maxsize=32)
def font_cmap(path: str) -> frozenset:
    """The code points the font file maps to a glyph: its best Unicode cmap,
    read by fontTools from the .woff or .ttf itself. Whether a character can
    be drawn is a fact of the file, not of how a FreeType build renders a
    missing one (the empty-box comparison this replaces differed between
    Windows and Linux CI)."""
    from fontTools.ttLib import TTFont
    with TTFont(path, lazy=True) as f:
        return frozenset((f.getBestCmap() or {}).keys())


def _has_glyph(path: str, size: int, ch: str) -> bool:
    # only the plain space and a line break are never drawn; every other character, every other space (U+00A0,
    # U+2007, U+2009, U+202F, U+205F, U+3000 ...) and every combining mark must be in the face's cmap (E15 review)
    if ch in (" ", "\n"):
        return True
    return ord(ch) in font_cmap(path)


def missing_glyphs(text: str, font, data_font=None) -> list[str]:
    """The characters of ``text`` that its font has no glyph for (numeral runs
    are read in ``data_font`` when one is given, as they are drawn)."""
    out = set()
    runs = _runs(str(text or "")) if data_font is not None else [(str(text or ""), False)]
    for frag, num in runs:
        f = data_font if num else font
        out |= {ch for ch in frag if not _has_glyph(f.path, f.size, ch)}
    return sorted(out)


def check_text(text: str, font, data_font=None, *, max_w: float | None = None, what: str = "text") -> float:
    """Every character has a glyph, and the one line fits ``max_w`` px; returns
    its width. Raises TextUndrawable or TextOverflow: nothing is cut."""
    miss = missing_glyphs(text, font, data_font)
    if miss:
        raise TextUndrawable(f"{what}: no glyph for {''.join(miss)!r} in {Path(font.path).name}: {text!r}")
    w = _measure(str(text or ""), font, data_font)
    if max_w is not None and w > max_w + 0.5:
        raise TextOverflow(f"{what} is {w:.0f} px wide; at most {max_w:.0f} px fit on one line: {text!r}")
    return w


def _scale_alpha(layer: Image.Image, k: float) -> Image.Image:
    if k >= 1.0:
        return layer
    a = np.asarray(layer.getchannel("A"), dtype=np.float32) * clamp01(k)
    layer.putalpha(Image.fromarray(a.astype(np.uint8)))
    return layer


def _shift(layer: Image.Image, dy: float) -> Image.Image:
    """Translate a layer vertically by a (rounded) pixel amount."""
    n = int(round(dy))
    if n == 0:
        return layer
    out = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    out.paste(layer, (0, n))
    return out


def _as_rgba(img: Image.Image) -> Image.Image:
    return img.convert("RGBA") if img.mode != "RGBA" else img.copy()


# --------------------------------------------------------------------------
# WCAG contrast (founder ruling 2026-11-07, A16: a lower third's wash adapts
# to its background). Target: 4.5:1, the ticket's own choice -- WCAG's
# large-text AA floor is 3:1, but BRAND-KIT 4's lower-third faces run as
# small as 8.6px at 1080p/PHONE (motion.py LT comments), so the engine holds
# itself to AA's normal-text ratio instead of the minimum its type size would
# technically allow. Colours are plain sRGB 0..255 channels throughout.
# --------------------------------------------------------------------------


def _linearize(c) -> np.ndarray:
    c = np.asarray(c, dtype=np.float64) / 255.0
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def relative_luminance(rgb) -> float:
    """WCAG relative luminance of one sRGB colour (channels 0..255)."""
    lin = _linearize(np.asarray(rgb, dtype=np.float64)[..., :3])
    return float(lin[..., 0] * 0.2126 + lin[..., 1] * 0.7152 + lin[..., 2] * 0.0722)


def _luminance_map(arr: np.ndarray) -> np.ndarray:
    """``relative_luminance``, vectorised over an (H, W, 3+) array."""
    lin = _linearize(arr[..., :3])
    return lin[..., 0] * 0.2126 + lin[..., 1] * 0.7152 + lin[..., 2] * 0.0722


def contrast_ratio(rgb_a, rgb_b) -> float:
    """WCAG contrast ratio between two sRGB colours: (L_light + .05) / (L_dark + .05)."""
    la, lb = relative_luminance(rgb_a), relative_luminance(rgb_b)
    hi, lo = (la, lb) if la >= lb else (lb, la)
    return (hi + 0.05) / (lo + 0.05)


# --------------------------------------------------------------------------
# The logomark ("a void in the camera's window") and the watermark.
# --------------------------------------------------------------------------

LOGOMARK_CORNERS = [  # 24-grid, from design/BRAND.md; each is a 3-point polyline
    [(3.5, 8.0), (3.5, 4.5), (7.0, 4.5)],
    [(17.0, 4.5), (20.5, 4.5), (20.5, 8.0)],
    [(20.5, 16.0), (20.5, 19.5), (17.0, 19.5)],
    [(7.0, 19.5), (3.5, 19.5), (3.5, 16.0)],
]
LOGOMARK_RING = ((12.0, 12.0), 4.2)
LOGOMARK_EMBER = ((18.6, 17.6), 1.25)
LOGOMARK_STROKE = 1.6


def draw_logomark(box_px: int, *, stroke_rgb=PALETTE["bone"], ember_rgb=PALETTE["safelight"],
                  spread: float = 0.0, ember_alpha: float = 1.0, halo: float = 0.0,
                  ss: int = 4) -> Image.Image:
    """RGBA image of the logomark in a square of ``box_px``. ``spread`` moves
    the four corners outward by that fraction of the box (the watermark's open
    settle). ``halo`` > 0 draws the same strokes in black beneath, 2 px wider
    at 1080p scale, so the mark holds on a white sky."""
    big = box_px * ss
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = big / 24.0
    sw = LOGOMARK_STROKE * s
    cx = cy = 12.0

    def P(p, k=1.0):
        return ((cx + (p[0] - cx) * k) * s, (cy + (p[1] - cy) * k) * s)

    def strokes(color, width):
        r = width / 2.0
        k = 1.0 + spread * 24.0 / 17.0  # corners sit on a 17-unit square; spread is of the box
        for poly in LOGOMARK_CORNERS:
            pts = [P(p, k) for p in poly]
            d.line(pts, fill=color, width=max(1, int(round(width))), joint="curve")
            for (x, y) in (pts[0], pts[-1]):
                d.ellipse([x - r, y - r, x + r, y + r], fill=color)
        (rx, ry), rr = LOGOMARK_RING
        rx, ry, rr = rx * s, ry * s, rr * s
        d.ellipse([rx - rr - r, ry - rr - r, rx + rr + r, ry + rr + r], outline=color, width=max(1, int(round(width))))

    if halo > 0:
        strokes((0, 0, 0, int(255 * halo)), sw + 2.0 * s * (24.0 / 65.0))
    strokes(stroke_rgb + (255,), sw)
    if ember_alpha > 0:
        (ex, ey), er = LOGOMARK_EMBER
        ex, ey, er = ex * s, ey * s, er * s
        d.ellipse([ex - er, ey - er, ex + er, ey + er], fill=ember_rgb + (int(255 * clamp01(ember_alpha)),))
    return img.resize((box_px, box_px), Image.LANCZOS)


def watermark_level(t: float, card_spans=(), fade: float = WM["fade"]) -> float:
    """1 over imagery, 0 inside a CARD span, with a linear fade of ``fade``
    seconds on each side of every span. Cards carry the VOID DOCUMENT mark
    already; the watermark leaves them alone."""
    lvl = 1.0
    for s, e in card_spans:
        if s <= t < e:
            return 0.0
        if s - fade < t < s:
            lvl = min(lvl, (s - t) / fade)
        if e <= t < e + fade:
            lvl = min(lvl, (t - e) / fade)
    return lvl


def watermark(img: Image.Image, t: float, *, start: float = 0.0, card_spans=(), settle: bool = True,
              opacity: float = WM["opacity"], fonts: Fonts | None = None) -> Image.Image:
    """The in-film watermark: the logomark, top right, bone at 36% (A16; the G2
    kit had 60%) with a faint black halo, 6% of frame height. At ``start`` it settles once (corners close from
    an 8% spread with DRIFT; the ember appears in the last tenth); afterwards
    it is static. Hidden over CARD spans with a 12-frame fade."""
    base = _as_rgba(img)
    if t < start:
        return base
    lvl = watermark_level(t, card_spans)
    if lvl <= 0.0:
        return base
    L = Layout(*base.size)
    p = DRIFT.progress(t - start) if settle else 1.0
    box = L.px(WM["box"])
    spread = WM["spread"] * (1.0 - clamp01(p))
    ember = clamp01((p - 0.9) / 0.1)
    mark = draw_logomark(box, spread=spread, ember_alpha=ember, halo=WM["halo"])
    mark = _scale_alpha(mark, opacity * clamp01(p) * lvl)
    x = int(round(L.W - L.w(WM["right"]) - box))
    y = int(round(L.h(WM["top"])))
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    layer.paste(mark, (x, y))
    return Image.alpha_composite(base, layer)


# --------------------------------------------------------------------------
# The provenance mark (GRAMMAR 4, amendment A16): a quiet label at each shot
# change that is let go after about 3 s, and a small class glyph in the corner
# that stays on every frame. Together they replace the G2 plate (A1).
# --------------------------------------------------------------------------


LABEL_MIN_X = 60.0                  # % of W: a provenance label starts right of the lower third's measure (A31; E15 ended it by 50%)
# A31: the zone the mark may occupy (fractions of the frame: x0, y0, x1, y1): the longest label from LABEL_MIN_X to the
# glyph, from the top of its words to the title-safe line. Clear of the subtitle cue (bottom at SUB.bottom, 93%), the
# overlay (bottom at 92%), the lower third (its measure ends at 60% of width) and the watermark (top right).
MARK_ZONE = (LABEL_MIN_X / 100.0, 0.93, 1.0 - LABEL["right"] / 100.0, 0.965)
# The glyph's own box with its contact disc and a margin (fractions of the frame): on every frame, so nothing else
# (a map's text, a count card's source line) may enter it. At 1080p the glyph is x 1834 to 1842, y 1017 to 1025.
MARK_GLYPH_ZONE = (0.950, 0.935, 0.966, 0.956)


def lt_zone_frac() -> tuple[float, float, float, float]:
    """An approximate lower-third box (fractions of the frame), from ``LT``'s
    own row heights and gaps: a guide for the contact-sheet preview and the
    tour lints, not the exact text layout (``lower_third_layout`` draws
    that). Cinematography ticket #3 (contact sheets) and #4 (tour lints):
    the single source for this box, so ``studio/engine/sheets.py`` and
    ``studio/engine/tourlint.py`` both read ``ZONES["LT"]``."""
    h = (LT["gap_flag"] + LT["name"] * LT["lh_name"] + LT["gap_role"] + LT["role"] * LT["lh_role"]
         + LT["gap_rule"] + LT["rule_h"] + LT["source"] * LT["lh_source"]) / 100.0
    y1 = LT["bottom"] / 100.0
    x0 = LT["x"] / 100.0
    return (x0, max(0.0, y1 - h), x0 + LT["max_w"] / 100.0, y1)


def sub_zone_frac() -> tuple[float, float, float, float]:
    """The subtitle band (fractions of the frame): up to 2 lines (GRAMMAR
    10), centred, ``SUB``'s own ``max_w`` wide."""
    h = 2 * SUB["size"] * SUB["lh"] / 100.0
    y1 = SUB["bottom"] / 100.0
    w = SUB["max_w"] / 100.0
    return ((1 - w) / 2.0, max(0.0, y1 - h), (1 + w) / 2.0, y1)


def wm_zone_frac() -> tuple[float, float, float, float]:
    """The watermark box (fractions of the frame): a square ``box`` % of H,
    inset ``right`` % of W and ``top`` % of H; every delivery is 16:9 (A41),
    so its width share is its height share * 9/16."""
    box_h = WM["box"] / 100.0
    box_w = box_h * 9.0 / 16.0
    x1 = 1.0 - WM["right"] / 100.0
    y0 = WM["top"] / 100.0
    return (x1 - box_w, y0, x1, y0 + box_h)


# The house zone map, fractions of the frame (cinematography ticket #4 moved these here from sheets.py, so the
# contact-sheet preview, the tour lints and the build-plan steering they feed all read the same boxes):
ZONES = {"LT": lt_zone_frac(), "SUB": sub_zone_frac(), "WM": wm_zone_frac(), "MARK": MARK_ZONE, "GLYPH": MARK_GLYPH_ZONE}


def label_check(L: Layout, text: str, fonts: Fonts, cls: str | None = None) -> float:
    """A provenance label is one line, every glyph present, from at least
    LABEL_MIN_X of the width to the glyph, or TextOverflow (E15, A31). An
    AI-GENERATED label is checked at its own, larger size."""
    px = L.px(label_type(cls)[0])
    w = check_text(text, _font(fonts.structure, px), _font(fonts.data, max(1, round(px * 0.94))), what="a provenance label")
    left = label_right(L, cls) - w
    if left < L.w(LABEL_MIN_X) - 0.5:
        raise TextOverflow(f"a provenance label starts at {100 * left / L.W:.1f}% of the width; it starts right of "
                           f"{LABEL_MIN_X:g}% (the lower third's measure): {text!r}")
    return w


def mark_label(cls: str, year: str | None = None, extra: str = "") -> str:
    """The label's words, sentence case: ``Archive · 1947``,
    ``Reconstructed · 1946 · colour cast removed``, ``Drawn · from Natural
    Earth``. A CARD carries the glyph alone (``label_starts`` gives it no
    label): the card's own words say what it is."""
    parts = [CLASS_WORD[cls]] + [p for p in (year, extra) if p]
    return " · ".join(parts)


def glyph_px(L: Layout) -> int:
    return max(LABEL["glyph_min_px"], L.px(LABEL["glyph"]))


def glyph_origin(L: Layout) -> tuple[int, int]:
    """Top-left pixel of the glyph's box (A31): its right edge LABEL.right of
    the width in from the frame's right edge and its bottom edge LABEL.bottom
    of the height up from the frame's bottom, the watermark's insets mirrored
    into the opposite corner."""
    d = glyph_px(L)
    return int(round(L.W - L.w(LABEL["right"]))) - d, int(round(L.H - L.h(LABEL["bottom"]))) - d


def label_baseline(L: Layout, cls: str | None = None) -> float:
    """The label's baseline (px): the glyph sits at the middle of its x-height."""
    _, gy = glyph_origin(L)
    return gy + glyph_px(L) / 2.0 + 0.36 * L.px(label_type(cls)[0])


def label_right(L: Layout, cls: str | None = None) -> float:
    """Where the label's words end (px), at rest: LABEL.gap em left of the
    glyph box. The words are set flush right against the glyph, so the glyph
    never moves and the label grows leftward from it."""
    gx, _ = glyph_origin(L)
    return gx - LABEL["gap"] * L.px(label_type(cls)[0])


def glyph_corner(L: Layout) -> tuple[int, int]:
    """The glyph box's top-left pixel: solid only in the square (DRAWN)."""
    return glyph_origin(L)


def glyph_shape_probes(L: Layout) -> list[tuple[int, int]]:
    """Where the mark-coverage lint reads the shape: the glyph box's top-left
    pixel, the one right of it, and the glyph's centre (A31). The corner pair
    is solid in the square; in the dot, the diamond and the ring it lies under
    the glyph's edge and its contact disc. The centre is solid in the dot,
    the square and the diamond and hollow in the ring, where the contact disc
    shows. At every engine resolution, for every pair of classes that share a
    hue and differ in shape (DRAWN and AI-GENERATED; RECONSTRUCTED and CARD),
    some probe has a channel where no picture value 0 to 255 brings the wrong
    shape's composite within 1 of the right one's
    (test_a16_the_shape_check_cannot_be_reached_by_any_picture_at_the_film_resolutions)."""
    x, y = glyph_origin(L)
    return [(x, y), (x + 1, y), glyph_centre(L)]


def glyph_centre(L: Layout) -> tuple[int, int]:
    """The pixel at the glyph's centre: solid in the dot, the square and the
    diamond, hollow in the ring (A31). The mark-coverage lint reads it as a
    shape probe and, in a class change's crossfade, as the hue."""
    x, y = glyph_origin(L)
    d = glyph_px(L)
    return x + d // 2, y + d // 2


def _glyph(cls: str, d: int, ss: int = 4) -> Image.Image:
    """The class glyph, d x d px: the hue in every pixel and the shape in the
    alpha only, so a fully covered pixel is exactly the class hue. Drawn 4x
    and box-filtered down, which keeps the centre opaque at any size."""
    big = d * ss
    mask = Image.new("L", (big, big), 0)
    dm = ImageDraw.Draw(mask)
    shape = GLYPH_SHAPE[cls]
    if shape == "square":
        dm.rectangle([0, 0, big - 1, big - 1], fill=255)   # the whole box: its corner pixel is solid, which no other shape's is
    elif shape == "ring":
        w = max(1.0, RING_STROKE * d) * ss
        dm.ellipse([0, 0, big - 1, big - 1], fill=255)
        dm.ellipse([w, w, big - 1 - w, big - 1 - w], fill=0)
    elif shape == "diamond":
        c = (big - 1) / 2.0
        dm.polygon([(c, 0), (big - 1, c), (c, big - 1), (0, c)], fill=255)
    else:
        dm.ellipse([0, 0, big - 1, big - 1], fill=255)
    img = Image.new("RGBA", (d, d), MARK_HUE[cls] + (0,))
    img.putalpha(mask.resize((d, d), Image.BOX))
    return img


@lru_cache(maxsize=32)
def glyph_tile(W: int, H: int, cls: str) -> tuple[Image.Image, tuple[int, int]]:
    """The glyph over its dark contact disc, as a small tile and the frame
    pixel its top-left lands on. The disc is round for every shape, 0.12% of
    height (at least 1 px) wider than the glyph on each side, black at
    LABEL.shadow alpha, antialiased; a square's corners overhang it."""
    L = Layout(W, H)
    d = glyph_px(L)
    x, y = glyph_origin(L)
    ring = max(1, L.px(LABEL["halo"]))
    size = d + 2 * ring
    big = size * 4
    halo = Image.new("L", (big, big), 0)
    ImageDraw.Draw(halo).ellipse([0, 0, big - 1, big - 1], fill=int(round(255 * LABEL["shadow"])))
    tile = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    tile.putalpha(halo.resize((size, size), Image.BOX))
    tile.alpha_composite(_glyph(cls, d), (ring, ring))
    return tile, (x - ring, y - ring)


def _glyph_layer(W: int, H: int, cls: str) -> Image.Image:
    """The glyph tile on a full-frame transparent layer (for tests and the kit)."""
    tile, at = glyph_tile(W, H, cls)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    layer.alpha_composite(tile, at)
    return layer


LABEL_STAYS = {"AI-GENERATED"}       # A16 refined (CoS, T1e review): this label never fades; it stays the whole shot


def label_reveal(t: float, start: float, cls: str | None = None) -> float:
    """A42: how much of the label has grown out of the glyph (0..1, the
    share of its width shown, anchored at the glyph): it grows on `whisper`
    (clamped, so never wider than the label), holds, and folds back over
    LABEL.exit on let_go, the mirror of the grow. An AI-GENERATED label is
    whole from the cut frame and never folds (a truth label)."""
    if t < start:
        return 0.0
    if cls in LABEL_STAYS:
        return 1.0
    u = t - start
    if u >= LABEL_MAX_S:
        return 0.0
    grow = 1.0 if u >= WHISPER.settle_time() else clamp01(WHISPER.progress(u))
    return grow * let_go(u, LABEL_MAX_S, LABEL["exit"])


def label_alpha(t: float, start: float, cls: str | None = None) -> float:
    """The label's opacity factor (0..1) at ``t`` for a label that surfaced at
    ``start``: up on `whisper`, held LABEL.hold s, let go over LABEL.exit s;
    0 from LABEL_MAX_S on. An AI-GENERATED label is at full opacity from
    the cut frame and never goes (a dissolve joins two shots of one class
    (GRAMMAR 4.4), so it stays up through one too)."""
    if t < start:
        return 0.0
    u = t - start
    if cls in LABEL_STAYS:
        return 1.0                       # the class is never hidden: full from the cut frame, no arrival
    if u >= LABEL_MAX_S:
        return 0.0
    return clamp01(WHISPER.progress(u)) * let_go(u, LABEL_MAX_S, LABEL["exit"])


_YEAR = re.compile(r"(?<!\d)(\d{4})(?!\d)")


def mark_key(shot: dict) -> tuple[str, str | None]:
    """What a label says that the glyph does not (A31): the class and the
    year. The year is the shot's ``year`` when it states one (the engine's
    plan does), else the first four-digit year in its label's words."""
    if "year" in shot:
        y = shot["year"]
    else:
        m = _YEAR.search(shot.get("label") or "")
        y = m.group(1) if m else None
    return shot["cls"], (str(y) if y not in (None, "") else None)


def label_repeats(s: dict, last: float, *, at_cut: bool = False) -> list[float]:
    """A42: the times within shot ``s`` (with an ``end``) that its label grows
    again: due LABEL.repeat_s after the last surfacing of its class and year
    (``last``, maybe shots and cards ago), never on or within
    LABEL.repeat_tail after a cut that repeats them (``at_cut``: the shot did
    not surface at its own cut; the label grows that long into the shot
    instead), then every LABEL.repeat_s; each only when its whole grow, hold
    and fold ends LABEL.repeat_tail before the shot's cut."""
    end = s.get("end")
    if end is None:
        return []
    r = last + LABEL["repeat_s"]
    if at_cut:
        r = max(r, s["start"] + LABEL["repeat_tail"])
    out = []
    while r + LABEL_MAX_S <= float(end) - LABEL["repeat_tail"] + 1e-9:
        out.append(r)
        r += LABEL["repeat_s"]
    return out


def label_plan(shots) -> list[dict]:
    """Per shot (``shots`` sorted by start): ``start``, when the label it
    shows surfaced (None: glyph only), and ``surfaces``, whether it surfaces
    at this shot's cut (A31, founder 2026-10-11). A label surfaces at the
    film's first picture shot and wherever the class or the year differs from
    the previous picture shot's (cards are not compared: a card carries the
    glyph alone). At a direct cut into a shot with the same class and year
    the label already up runs on, its words swapped on the cut frame (within
    a class the swap is hard, BRAND-KIT 5), and lets go on its own time. An
    AI-GENERATED shot is labelled for the whole shot, from its cut frame,
    whatever came before (A16 refined: the class is never hidden). A42: a
    shot that states its ``end`` also has ``repeats``, the times its label
    grows again (``label_repeats``), counted from the last surfacing of its
    class and year wherever that was, across cards and shots that showed the
    glyph alone; ``times`` is ``start`` and the repeats."""
    out: list[dict] = []
    prev_key = None
    last: dict = {}                              # A42: the last time each class and year's label grew
    for k, s in enumerate(shots):
        if s["cls"] == "CARD" or not s.get("label"):
            out.append({"start": None, "surfaces": False, "repeats": [], "times": []})
            continue
        key = mark_key(s)
        surfaces = prev_key is None or key != prev_key
        start = None
        if s["cls"] in LABEL_STAYS or surfaces:
            start = s["start"]
        elif k > 0 and out[k - 1]["start"] is not None and shots[k - 1]["cls"] != "CARD" and shots[k - 1].get("label"):
            start = out[k - 1]["times"][-1]      # the same class and year across a cut: the label runs on
        reps = []
        if s["cls"] not in LABEL_STAYS:
            since = s["start"] if surfaces else last.get(key, start)
            if since is not None:
                reps = label_repeats(s, since, at_cut=not surfaces)
        times = ([start] if start is not None else []) + reps
        if surfaces or reps:
            last[key] = times[-1]
        out.append({"start": start, "surfaces": surfaces, "repeats": reps, "times": times})
        prev_key = key
    return out


def label_starts(shots) -> list[float | None]:
    """When the label each shot shows surfaced (``shots`` sorted by start), or
    None for the glyph alone (A31: only on a change of class or year; see
    ``label_plan``). A CARD has no label (the card's own words say what it is)."""
    return [e["start"] for e in label_plan(shots)]


def label_times(shots) -> list[list[float]]:
    """Per shot, every time the label it shows grew (A42: the run-on or
    surfacing start, then its repeats)."""
    return [e["times"] for e in label_plan(shots)]


def label_surfacings(shots) -> list[float]:
    """The times a label surfaces in the film (A31) and grows again (A42), for
    the label-rate lint."""
    ss = sorted(shots, key=lambda s: s["start"])
    out = []
    for s, e in zip(ss, label_plan(ss)):
        if e["surfaces"]:
            out.append(s["start"])
        out += e["repeats"]
    return out


def mark_state(t: float, shots) -> dict | None:
    """What the mark shows at ``t``. ``shots`` are dicts with ``start``,
    ``cls`` and ``label``. Returns the class, the outgoing class and the
    glyph's crossfade weight, and the label with its opacity factor."""
    ss = sorted(shots, key=lambda s: s["start"])
    times = label_times(ss)
    cur = prev = None
    for k, s in enumerate(ss):
        if s["start"] <= t:
            prev, cur = cur, k
    if cur is None:
        return None
    s = ss[cur]
    p = ss[prev] if prev is not None else None
    u = (t - s["start"]) / LABEL["fade"]
    mix = clamp01(u) if (p is not None and p["cls"] != s["cls"] and u < 1.0) else 1.0
    began = [u for u in times[cur] if u <= t + 1e-9]
    start = began[-1] if began else (times[cur][0] if times[cur] else None)
    la = label_alpha(t, start, s["cls"]) if start is not None else 0.0
    rv = label_reveal(t, start, s["cls"]) if start is not None else 0.0
    return {"cls": s["cls"], "prev_cls": p["cls"] if p is not None else None, "mix": mix,
            "label": s.get("label") or "", "label_alpha": la, "label_reveal": rv, "label_start": start}



def label_reveal_span(L: Layout, text: str, reveal: float, fonts: Fonts, cls: str | None = None) -> tuple[float, float]:
    """A42: the span (x0, x1, px) of the label's words shown at ``reveal``:
    anchored at the words' right end, next to the glyph, and ``reveal`` of
    their width leftward; never wider than the words."""
    size, _ = label_type(cls)
    px = L.px(size)
    w = _measure(text, _font(fonts.structure, px), _font(fonts.data, max(1, round(px * 0.94))))
    right = label_right(L, cls)
    return right - clamp01(reveal) * w, right


def _label_tile(L: Layout, text: str, alpha: float, reveal: float, fonts: Fonts,
                cls: str | None = None) -> tuple[Image.Image, tuple[int, int]]:
    """The label's words left of the glyph, set flush right against it (A31),
    near-white at LABEL.alpha over a soft black shadow (no box), numerals in
    the data face, drawn and blurred on a crop around the words only, and the
    frame pixel the crop lands on. The crop stops short of the glyph's tile,
    so the label never touches a pixel the mark-coverage lint reads. A42:
    only ``reveal`` of the words' width shows, grown out of the glyph leftward
    (``label_reveal_span``, with a soft LABEL.feather edge to its left); at 1
    it is the whole label, shadow included."""
    from PIL import ImageFilter
    size, opacity = label_type(cls)
    px = L.px(size)
    f_txt = _font(fonts.structure, px)
    f_num = _font(fonts.data, max(1, round(px * 0.94)))
    gx, _ = glyph_origin(L)
    x = label_right(L, cls) - _measure(text, f_txt, f_num)
    baseline = label_baseline(L, cls)
    sh_alpha, sh_blur, sh_gain = label_shadow(cls)
    radius = max(1.0, L.h(sh_blur))
    margin = int(math.ceil(3 * radius)) + 2
    x0, y0 = max(0, int(math.floor(x)) - margin), max(0, int(math.floor(baseline - 1.1 * px)) - margin)
    x1 = max(x0, min(gx - max(1, L.px(LABEL["halo"])), int(math.ceil(x + _measure(text, f_txt, f_num))) + margin + 1))
    y1 = min(L.H, int(math.ceil(baseline + 0.4 * px)) + margin + 1)
    words = Image.new("RGBA", (x1 - x0, y1 - y0), (0, 0, 0, 0))
    _draw_mixed(ImageDraw.Draw(words), (x - x0, baseline - y0), text, f_txt, f_num,
                _rgba(PALETTE["mark_text"], opacity * alpha))
    # the shadow: the words' own coverage, blurred, in black at LABEL.shadow (scaled with the label's opacity)
    cover = np.asarray(words.getchannel("A"), dtype=np.float32) / max(opacity * alpha, 1e-6)
    blurred = Image.fromarray(np.clip(cover, 0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(radius))
    sh = np.clip(np.asarray(blurred, dtype=np.float32) * sh_gain, 0, 255) * (sh_alpha * alpha)
    out = Image.new("RGBA", words.size, (0, 0, 0, 0))
    out.putalpha(Image.fromarray(sh.astype(np.uint8)))
    out.alpha_composite(words)
    if reveal < 1.0:
        # the reveal, measured on the words (label_reveal_span): every pixel from its left edge to the glyph shows,
        # and a soft ramp of LABEL.feather em leftward of the edge carries the words' shadow; nothing further left
        edge, _ = label_reveal_span(L, text, reveal, fonts, cls)
        feather = max(1.0, LABEL["feather"] * px)
        m = np.clip((np.arange(out.width, dtype=np.float32) + x0 + 0.5 - (edge - feather)) / feather, 0.0, 1.0)[None, :]
        a = np.asarray(out.getchannel("A"), dtype=np.float32) * m
        out.putalpha(Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)))
    return out, (x0, y0)


def mark_frame(img: Image.Image, t: float, shots, fonts: Fonts) -> Image.Image:
    """Draw the provenance mark at ``t`` (A16, A31: bottom right). ``shots``
    holds dicts with ``start`` (s), ``cls``, ``label`` and optionally
    ``year``. The glyph is on every frame: a hard swap within a class, a
    4-frame linear crossfade when the class changes (both glyphs are opaque
    at the centre, so the pixel there is exactly the mix of the two hues).
    The label surfaces only when the class or the year changes (A31): it
    grows out of the glyph leftward, holds about 2 s and folds back into it
    (A42), and grows again LABEL.repeat_s later within a long shot; an
    AI-GENERATED label is full from the cut frame and stays. The glyph never
    moves. Only small tiles are drawn and composited, never full-frame
    layers."""
    out = _as_rgba(img)
    st = mark_state(t, shots)
    if st is None:
        return out
    L = Layout(*out.size)
    tile, at = glyph_tile(L.W, L.H, st["cls"])
    if st["mix"] < 1.0:
        tile = Image.blend(glyph_tile(L.W, L.H, st["prev_cls"])[0], tile, st["mix"])
    out.alpha_composite(tile, at)
    if st["label_alpha"] > 0.0 and st["label_reveal"] > 0.0 and st["label"]:
        words, wat = _label_tile(L, st["label"], st["label_alpha"], st["label_reveal"], fonts, st["cls"])
        if words.width > 0:
            out.alpha_composite(words, wat)
    return out


mark_plate_frame = mark_frame        # the G2 name, kept so the kit's callers still resolve


# --------------------------------------------------------------------------
# Lower thirds (BRAND-KIT.md section 3). Three formats, one grammar: a flag
# eyebrow (optional), a short rule, then lines that arrive one after another.
# --------------------------------------------------------------------------


def source_line_text(text: str) -> str:
    """A lower third's source line as drawn: ``<source title>, <archive>``,
    except that a title ending in ``?`` or ``!`` takes no comma after it
    (E15: "should our policy be changed?, National Library of Medicine")."""
    return re.sub(r"([?!]),(?=\s)", r"\1", text)


def lower_third_layout(L: Layout, lines, fonts: Fonts, kind: str = "speaker", flag: str | None = None):
    """Compute the block: returns (elements, top_y, block_w). Each element is a
    dict with kind, text, font, data_font, baseline, size, order."""
    px = L.px
    max_w = L.w(LT["max_w"])
    els = []
    if kind == "place":
        f_place = _font(fonts.display_italic, px(LT["name"]))
        f_date = _font(fonts.data, px(LT["role"]))
        rows = [("name", lines[0], f_place, None, LT["name"], LT["lh_name"]),
                ("role", lines[1], f_date, f_date, LT["role"], LT["lh_role"])]
    else:
        name_sz = LT["name_f"] if flag else LT["name"]
        f_name = _font(fonts.display, px(name_sz))
        f_role = _font(fonts.structure, px(LT["role"]))
        f_role_n = _font(fonts.data, round(px(LT["role"]) * 0.94))
        f_src = _font(fonts.structure, px(LT["source"]))
        f_src_n = _font(fonts.data, round(px(LT["source"]) * 0.94))
        rows = [("name", lines[0], f_name, None, name_sz, LT["lh_name"]),
                ("role", lines[1], f_role, f_role_n, LT["role"], LT["lh_role"])]
        if len(lines) > 2:
            # BRAND-KIT 4: the source wraps to at most 2 lines, 1 under a flag; past that it is refused, never cut (E15)
            src = source_line_text(lines[2])
            try:
                wrapped_src = _wrap(src, f_src, f_src_n, max_w, max_lines=1 if flag else 2, what="a lower third's source line")
            except TextOverflow as e:
                raise TextOverflow(("a flagged lower third's source line must fit on one line: " if flag else "") + str(e)) from None
            for i, wrapped in enumerate(wrapped_src):
                rows.append(("source" if i == 0 else "source2", wrapped, f_src, f_src_n, LT["source"], LT["lh_source"]))
    # E15: a name or a role is never wrapped (BRAND-KIT 8) and never cut: it fits LT.max_w or is refused
    for rk, text, font, dfont, _, _ in rows:
        check_text(text, font, dfont, max_w=max_w, what=f"a lower third's {rk} line")
    if flag:
        check_text(flag, _font(fonts.display_italic, px(LT["flag_f"])), None, max_w=max_w, what="a lower third's flag")
    # Stack from the bottom up so the last line's box bottom sits at LT.bottom.
    y = L.h(LT["bottom"])
    order = 0
    stacked = []
    gaps = {"name": LT["gap_name"], "role": LT["gap_role_f"] if flag else LT["gap_role"], "source": 0.0, "source2": 0.0}
    for i, (rk, text, font, dfont, size, lh) in enumerate(reversed(rows)):
        box_h = L.h(size) * lh
        top = y - box_h
        baseline = top + L.h(size) * (0.78 + (lh - 1.0) / 2.0)
        stacked.append(dict(kind=rk, text=text, font=font, data_font=dfont, baseline=baseline, top=top, size=L.h(size)))
        nxt = rows[len(rows) - 2 - i][0] if i + 1 < len(rows) else None
        y = top - (L.h(gaps[nxt]) if nxt else 0.0)
    stacked.reverse()
    rule_top = y - L.h(LT["gap_rule_f"] if flag else LT["gap_rule"]) - L.h(LT["rule_h"])
    rule = dict(kind="rule", top=rule_top, h=max(1, round(L.h(LT["rule_h"]))), len=L.w(LT["rule_len"]))
    els = [rule] + stacked
    top = rule_top
    if flag:
        f_flag = _font(fonts.display_italic, px(LT["flag_f"]))
        box_h = L.h(LT["flag_f"]) * LT["lh_flag_f"]
        ftop = rule_top - L.h(LT["gap_flag_f"]) - box_h
        baseline = ftop + L.h(LT["flag_f"]) * (0.78 + (LT["lh_flag_f"] - 1.0) / 2.0)
        els = [dict(kind="flag", text=flag, font=f_flag, data_font=None, baseline=baseline, top=ftop, size=L.h(LT["flag_f"]))] + els
        top = ftop
    # arrival order: flag and rule together, then each line in turn
    for e in els:
        e["order"] = 0 if e["kind"] in ("flag", "rule") else order + 1
        if e["kind"] not in ("flag", "rule"):
            order += 1
    return els, top


def _hx(xs: np.ndarray, plateau: float, width: float) -> np.ndarray:
    """The wash's own left-to-right falloff: 1.0 (full strength) at ``xs``
    (fractions of W) up to ``plateau`` (percent of W), smoothstepped down to
    0.0 at ``width`` (percent of W). ``plateau=0.0`` reproduces exactly the
    kit's original shape (BRAND-KIT 4: a feathered gradient from the left
    edge, no plateau, no box, no straight edge) -- the same arithmetic in the
    same order, so a render that never needed a plateau is byte-for-byte
    itself. A deepened wash holds its plateau to the ink's own measured end
    (``_ink_plateau_width``), then feathers out exactly the same smoothstepped
    way: still no box, still no straight edge, just a flatter top to the
    curve (founder ruling 2026-11-07, "Kit form, deeper.")."""
    if plateau <= 0.0:
        r = np.clip(xs / (width / 100.0), 0.0, 1.0)
    else:
        span = max(width - plateau, 1e-6)
        r = np.clip((xs * 100.0 - plateau) / span, 0.0, 1.0)
    hx = 1.0 - r
    return hx * hx * (3.0 - 2.0 * hx)


def _wash(L: Layout, top: float, alpha: float, *, peak: float = LT["wash"], width: float = LT["wash_w"],
         plateau: float = 0.0) -> Image.Image:
    """A feathered dark gradient behind the lower third: ``_hx`` from the
    left edge (or, deepened, held at full strength to ``plateau``) out to
    ``width`` (percent of W), from LT.wash_feather above the block to the
    bottom of the frame. ``peak`` is the wash's own peak alpha (LT.wash by
    default); ``alpha`` is the caller's arrival/exit progress, already folded
    in. Passing the defaults (``plateau=0.0``, ``peak=LT.wash``,
    ``width=LT.wash_w``) reproduces exactly what this function computed
    before the wash could deepen (A16, founder ruling 2026-11-07): a
    dark-background render stays byte-identical."""
    xs = np.linspace(0.0, 1.0, L.W, dtype=np.float32)
    hx = _hx(xs, plateau, width)
    ys = np.arange(L.H, dtype=np.float32)
    f = L.h(LT["wash_feather"])
    vy = np.clip((ys - (top - f)) / f, 0.0, 1.0)
    vy = vy * vy * (3.0 - 2.0 * vy)
    a = (vy[:, None] * hx[None, :]) * (255.0 * peak * clamp01(alpha))
    rgba = np.zeros((L.H, L.W, 4), np.uint8)
    rgba[..., 3] = a.astype(np.uint8)
    return Image.fromarray(rgba)


def _line_alpha(kind: str) -> float:
    return {"flag": LT["a_flag"], "name": LT["a_name"], "role": LT["a_role"],
            "source": LT["a_source"], "source2": LT["a_source"]}[kind]


def _ink_plateau_width(L: Layout, els: list[dict], x0: float) -> tuple[float, float, float]:
    """Geometry only, no background involved: the plateau a deepened wash
    holds (the longest drawn line's own ink, LT.x to its measured right edge,
    plus LT.wash_pad) and the reach it feathers out to by (that plateau plus
    LT.wash_feather_x), both percent of W -- never past LT.wash_w_cap, the
    50% ceiling ("Kit form, deeper.", founder ruling 2026-11-07: "Size the
    boost search to each line's ink extent ... not LT.max_w"). Also returns
    the real, unclamped ink end, since a very long line's own tail can sit
    past the plateau once it is clamped (below).

    The plateau is clamped to ``LT.wash_w_cap - LT.wash_feather_x``, never
    further out, so ``width - plateau`` is always exactly LT.wash_feather_x:
    a full feather, never a step. Without this, a line long enough to push
    ``ink_end + LT.wash_feather_x`` past the 50% cap collapsed the feather to
    a single pixel (``width`` capped while ``plateau`` kept tracking the
    ink), a hard edge in the middle of a picture -- found on a page bright
    enough that the step itself read as a visible seam (founder review,
    2026-11-07)."""
    ink_w = max((_measure(e["text"], e["font"], e["data_font"])
                for e in els if e["kind"] != "rule" and str(e.get("text") or "").strip()), default=0.0)
    ink_end = (x0 + ink_w) / L.W * 100.0 + LT["wash_pad"]
    width = min(ink_end + LT["wash_feather_x"], LT["wash_w_cap"])
    plateau = min(ink_end, LT["wash_w_cap"] - LT["wash_feather_x"])
    return plateau, width, ink_end


def _ink_core(raw: np.ndarray, fringe: np.ndarray | None = None) -> tuple[np.ndarray, str]:
    """A glyph's solid interior, never its antialiased fringe -- but never a
    threshold the strict rule would not also allow. A render that never
    quite reaches a "fully covered" pixel (a thin stroke, or simply a
    different FreeType build or layout engine: BASIC vs raqm hint and
    antialias a glyph differently, which is exactly why ``_font`` pins
    BASIC for the Latin set -- see its docstring) falls back to the wider
    antialiased fringe (``raw > 127``) whole, used as the conservative
    stand-in -- never a threshold strictly between 127 and 200.

    A scaled, in-between threshold was tried and rejected (reviewer finding,
    PR #98's probe at a dimmed mask): for a peak in [163, 200) it read 0.11
    to 0.12 *more lenient* (a higher measured contrast) than this strict
    fallback, because it excluded exactly the lower-opacity edge pixels
    that pull a line's own ink colour toward the background -- the pixels
    the lint most needs counted when it cannot find a fully-opaque one. The
    lint must never read a *higher* contrast on a dimmer render than the
    strict rule would have found on the same mask; only this two-branch
    rule (``raw > 200``, or else the whole fringe) guarantees that.

    Returns ``(core, "core" | "fringe")``, the second value journaled as
    evidence (``lower_third_contrast``) so a reviewer can see which branch
    fired."""
    if fringe is None:
        fringe = raw > 127
    if not fringe.any():
        return fringe, "fringe"
    if raw.max() >= 200:
        core = raw > 200
        if core.any():
            return core, "core"
    return fringe, "fringe"


def _effective_line_alpha(L: Layout, e: dict, x0: float) -> float:
    """``LT.a_*``'s declared opacity, corrected for what antialiasing at this
    resolution actually delivers at a glyph's own "solid" pixels (the same
    threshold ``_line_ink_mask``/``lower_third_contrast`` call its core):
    thin strokes at a small size dilute even a "fully covered" pixel's real
    alpha below the declared value. Drawing the line once at its declared
    alpha and reading its own alpha channel back at the core -- never
    assuming the declared number holds -- is "the same ink estimate in the
    boost and the lint" (founder ruling 2026-11-07), so the boost never
    promises a contrast the lint, measuring the real pixels, will not find."""
    declared = _line_alpha(e["kind"])
    raw = np.asarray(_line_ink_mask((L.W, L.H), e, x0))
    core, _ink = _ink_core(raw)
    if not core.any():
        return declared
    layer = Image.new("RGBA", (L.W, L.H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    col = PALETTE["mark_text"]
    if e["kind"].startswith("source") and "  ·  " in e["text"]:
        main, suffix = e["text"].split("  ·  ", 1)
        _draw_mixed(d, (x0, e["baseline"]), main, e["font"], e["data_font"], _rgba(col, declared))
        xx = x0 + _measure(main, e["font"], e["data_font"])
        d.text((xx, e["baseline"]), "  ·  ", font=e["font"], fill=_rgba(col, declared * 0.7), anchor="ls")
        xx += e["font"].getlength("  ·  ")
        _draw_mixed(d, (xx, e["baseline"]), suffix, e["font"], e["data_font"], _rgba(col, declared * 0.7))
    else:
        _draw_mixed(d, (x0, e["baseline"]), e["text"], e["font"], e["data_font"], _rgba(col, declared))
    eff = float(np.asarray(layer)[..., 3][core].mean()) / 255.0
    return min(declared, eff) if eff > 0.0 else declared


def _bg_p98(box_rgb: np.ndarray) -> np.ndarray:
    """The p98-bright pixel's own RGB in a background sample: never the
    single brightest pixel, so a stray hot pixel or an antialiasing fringe
    does not alone decide the wash (founder ruling 2026-11-07)."""
    flat = box_rgb.reshape(-1, 3)
    order = np.argsort(_luminance_map(flat))
    return flat[order[int(round(0.98 * (len(order) - 1)))]]


def lower_third_wash_plan(L: Layout, els: list[dict], samples: list[Image.Image], top: float) -> tuple[float, float, float]:
    """Founder ruling 2026-11-07 ("Kit form, deeper."): measured once per
    lower third, over its own span (``samples``, a handful of frames across
    its settled hold -- never per frame, so the wash never flickers), this
    sizes the plateau to the ink actually drawn (``_ink_plateau_width``, not
    LT.max_w) and solves the minimal peak in [LT.wash, LT.wash_cap] (0.36 to
    0.70, continuous) that clears LT.wash_contrast against the worst
    background found: each sample's own p98-bright pixel (``_bg_p98``), the
    brightest of those across the samples.

    Below the threshold -- the kit's own shape (plateau 0, LT.wash_w) at
    LT.wash already clears the target at the ink's own tail, the worst point
    under it (``_hx`` is monotone, so the tail is always the worst) -- this
    returns exactly ``(LT.wash, LT.wash_w, 0.0)``, the same constants, so a
    dark-background render stays byte-for-byte itself. Above it, if even
    LT.wash_cap cannot clear the target, this still returns the capped peak
    and the ink-sized width: the lint is the real backstop, and its own fix
    is copy (a shorter line), not more wash."""
    x0 = L.w(LT["x"])
    ta = min(_effective_line_alpha(L, e, x0) for e in els if e["kind"] != "rule")
    text_rgb = np.asarray(PALETTE["mark_text"], dtype=np.float64)
    target = LT["wash_contrast"] * 1.20
    plateau, width, ink_end = _ink_plateau_width(L, els, x0)
    bx0 = max(0, int(round(x0)))
    bx1 = min(L.W, int(round(L.w(min(ink_end, 100.0)))) + 1)   # the real ink's own reach, which may sit past
                                                               # the (clamped) plateau for a very long line
    y0 = max(0, int(round(top)))
    y1 = min(L.H, int(round(L.h(LT["bottom"]))) + 1)
    if bx1 <= bx0 or y1 <= y0 or not samples:
        return LT["wash"], LT["wash_w"], 0.0
    p98s = []
    for img in samples:
        box = np.asarray(_as_rgba(img).crop((bx0, y0, bx1, y1)).convert("RGB"), dtype=np.float64)
        if box.size:
            p98s.append(_bg_p98(box))
    if not p98s:
        return LT["wash"], LT["wash_w"], 0.0
    bg_rgb = max(p98s, key=relative_luminance)

    ink_tail_frac = ink_end / 100.0     # where the ink itself actually ends (real, unclamped); _hx is monotone
                                        # in x, so this is always the worst point under any line's ink

    def contrast_at_hx(peak: float, hx_tail: float) -> float:
        washed = bg_rgb * (1.0 - hx_tail * peak)
        blended = washed * (1.0 - ta) + text_rgb * ta
        return contrast_ratio(blended, washed)

    old_hx_tail = float(_hx(np.array([ink_tail_frac]), 0.0, LT["wash_w"])[0])
    if contrast_at_hx(LT["wash"], old_hx_tail) >= target:
        return LT["wash"], LT["wash_w"], 0.0
    # the ink's real tail may now sit past the (clamped) plateau, inside the feather itself, for a very long
    # line (the plateau clamp above): evaluate the candidate (peak, width) at the real hx there, never assuming
    # hx == 1, so the plan never promises more than its own shape actually delivers at the worst point under the ink
    new_hx_tail = float(_hx(np.array([ink_tail_frac]), plateau, width)[0])

    def contrast_at(peak: float) -> float:
        return contrast_at_hx(peak, new_hx_tail)

    if contrast_at(LT["wash_cap"]) < target:
        return LT["wash_cap"], width, plateau
    lo, hi = LT["wash"], LT["wash_cap"]
    for _ in range(24):
        mid = (lo + hi) / 2.0
        if contrast_at(mid) >= target:
            hi = mid
        else:
            lo = mid
    return hi, width, plateau


def _wash_boost(L: Layout, base: Image.Image, top: float, els: list[dict]) -> tuple[float, float, float]:
    """``lower_third_wash_plan`` from a single already-composited frame: the
    simple case (a caller with no multi-frame plan of its own, a direct
    unit test). The real pipeline measures several frames across a lower
    third's span once (``studio/engine/render.py``'s ``Pictures.wash_plan``)
    and passes the result into ``lower_third_frame`` directly, so it is
    never recomputed per frame."""
    return lower_third_wash_plan(L, els, [base], top)


def lower_third_span(start: float, end: float) -> tuple[float, float]:
    """A16: a lower third comes and goes. It is on screen from ``start`` for
    at most LT_MAX_S (arrival, a 4 s hold, departure), or until ``end`` when
    the screenplay ends it sooner."""
    return start, min(end, start + LT_MAX_S)


def lower_third_frame(img: Image.Image, t: float, *, start: float, end: float, lines, fonts: Fonts,
                      kind: str = "speaker", flag: str | None = None,
                      wash: tuple[float, float, float] | None = None) -> Image.Image:
    """Draw a lower third at time t. ``lines`` are GRAMMAR 9's lines: for a
    speaker [name, "role, year", "source, archive  ·  read by a computer voice"];
    for a place [place, date]. ``flag`` is the partisan-source eyebrow
    ("Account of the Government of West Punjab, 1948"). ``wash`` is the
    (peak, width, plateau) a caller already measured once for this lower
    third's whole span (``lower_third_wash_plan``); when it is ``None`` this
    measures the one frame it was given (``_wash_boost``), which is fine for
    a direct call or a test but never what the render pipeline should rely
    on for a lower third held over several frames (it would flicker).

    A16, quieter than the G2 kit: smaller type, each line at its own opacity
    (LT.a_*), a lighter wash and a shorter, fainter rule. In: the flag and the
    rule first (the rule draws from its left anchor on `stamp`), then each line
    4 frames after the last, surfacing on `whisper` with a 0.35% of height
    rise. It holds LT.hold s and is let go over LT.exit s (sine in-out), all
    together; nothing leaves by moving. ``end`` is clipped by
    ``lower_third_span``, so a long screenplay span still comes and goes."""
    base = _as_rgba(img)
    start, end = lower_third_span(start, end)
    if t < start or t >= end:
        return base
    L = Layout(*base.size)
    els, top = lower_third_layout(L, lines, fonts, kind, flag)
    x0 = L.w(LT["x"])
    exit_k = let_go(t, end, LT["exit"])
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    rule_p = STAMP.progress(t - start)
    wash_peak, wash_w, wash_plateau = wash if wash is not None else _wash_boost(L, base, top, els)
    out = Image.alpha_composite(base, _wash(L, top, clamp01(WHISPER.progress(t - start)) * exit_k,
                                            peak=wash_peak, width=wash_w, plateau=wash_plateau))
    d = ImageDraw.Draw(layer)
    for e in els:
        t0 = start + e["order"] * LT["stagger"]
        if e["kind"] == "rule":
            p = clamp01(rule_p) * exit_k
            w = e["len"] * p
            if w >= 1:
                d.rectangle([x0, e["top"], x0 + w, e["top"] + e["h"]], fill=_rgba(PALETTE["bone"], LT["a_rule"] * exit_k))
            continue
        p = WHISPER.progress(t - t0) if t >= t0 else 0.0
        if p <= 0.0:
            continue
        line_a = LT["a_flag"] if e["kind"] == "flag" else LT["a_name"] if e["kind"] == "name" else             LT["a_role"] if e["kind"] == "role" else LT["a_source"]
        a = clamp01(p) * exit_k * line_a
        dy = (1.0 - clamp01(p)) * L.h(LT["rise"])
        sub = Image.new("RGBA", base.size, (0, 0, 0, 0))
        sd = ImageDraw.Draw(sub)
        col = PALETTE["mark_text"]
        if e["kind"] == "flag":
            sd.text((x0, e["baseline"]), e["text"], font=e["font"], fill=_rgba(col, a), anchor="ls")
        elif e["kind"].startswith("source") and "  ·  " in e["text"]:
            main, suffix = e["text"].split("  ·  ", 1)
            _draw_mixed(sd, (x0, e["baseline"]), main, e["font"], e["data_font"], _rgba(col, a))
            xx = x0 + _measure(main, e["font"], e["data_font"])
            sd.text((xx, e["baseline"]), "  ·  ", font=e["font"], fill=_rgba(col, a * 0.7), anchor="ls")
            xx += e["font"].getlength("  ·  ")
            _draw_mixed(sd, (xx, e["baseline"]), suffix, e["font"], e["data_font"], _rgba(col, a * 0.7))
        else:
            _draw_mixed(sd, (x0, e["baseline"]), e["text"], e["font"], e["data_font"], _rgba(col, a))
        layer.alpha_composite(_shift(sub, dy))
    return Image.alpha_composite(out, layer)


def _line_ink_mask(size: tuple[int, int], e: dict, x0: float) -> Image.Image:
    """A solid ("L" mode, 255 where a glyph lands) mask for one lower-third
    line, drawn at the same position and font ``lower_third_frame`` uses for
    it, opaque and colourless: used only to find where a line's own pixels
    sit in an already-rendered frame (``lower_third_contrast``), never to
    draw the film itself. Mirrors that function's per-line branch exactly
    (the source line's mid dot is drawn too, so it never reads as part of
    either neighbour's ink)."""
    layer = Image.new("L", size, 0)
    d = ImageDraw.Draw(layer)
    if e["kind"].startswith("source") and "  ·  " in e["text"]:
        main, suffix = e["text"].split("  ·  ", 1)
        _draw_mixed(d, (x0, e["baseline"]), main, e["font"], e["data_font"], 255)
        xx = x0 + _measure(main, e["font"], e["data_font"])
        d.text((xx, e["baseline"]), "  ·  ", font=e["font"], fill=255, anchor="ls")
        xx += e["font"].getlength("  ·  ")
        _draw_mixed(d, (xx, e["baseline"]), suffix, e["font"], e["data_font"], 255)
    else:
        _draw_mixed(d, (x0, e["baseline"]), e["text"], e["font"], e["data_font"], 255)
    return layer


def lower_third_contrast(frame: np.ndarray, L: Layout, lines, fonts: Fonts, *,
                         kind: str = "speaker", flag: str | None = None) -> dict:
    """The ``lower-third-contrast`` lint (founder ruling 2026-11-07, A16).

    Reads an already-rendered frame directly -- not the wash's own math, so a
    real regression (a bug in ``lower_third_wash_plan``, a palette change,
    anything) is still caught -- and measures it locally, per the founder's
    "Kit form, deeper." rework: a line's ink core is found from
    ``_line_ink_mask`` (a stricter threshold, a glyph's solid interior, not
    its antialiased fringe -- robust down to a small render's tiny lower-
    third type), the background is the dilated ink mask *minus* the ink
    itself (a local halo right around the glyphs, never the whole box), and
    the contrast is taken in a sliding window along the line's own measured
    extent; the minimum window along it is what counts, since a line can
    fail only at its tail (A16's own example) while its mean looks fine.

    Returns ``{"lines": [...], "worst": <min contrast or None>, "target":
    LT.wash_contrast, "ok": worst is None or worst >= target}``. ``t`` should
    be a moment in the lower third's hold (after every line has arrived,
    before any has begun to leave): mid-arrival or mid-exit opacity is not
    what the wash was shaped for."""
    from PIL import ImageFilter
    x0 = L.w(LT["x"])
    els, _ = lower_third_layout(L, lines, fonts, kind, flag)
    H, W = frame.shape[0], frame.shape[1]
    out = []
    for e in els:
        if e["kind"] == "rule" or not str(e.get("text") or "").strip():
            continue
        raw = np.asarray(_line_ink_mask((W, H), e, x0))
        fringe = raw > 127                     # anything even partly inked -- kept out of the background sample
        if not fringe.any():
            continue
        core, ink = _ink_core(raw, fringe)     # a glyph's solid interior, or the whole fringe when this render
                                                # never reached a fully-opaque pixel (never anything in between)
        ys, xs = np.where(core)
        y0, y1 = max(0, int(ys.min()) - 2), min(H, int(ys.max()) + 3)
        xs_min, xs_max = int(xs.min()), int(xs.max())
        row_core, row_fringe = core[y0:y1], fringe[y0:y1]
        dil = np.asarray(Image.fromarray((row_fringe.astype(np.uint8) * 255)).filter(ImageFilter.MaxFilter(13))) > 127
        bg_ring = dil & ~row_fringe             # the dilated ink mask minus the ink itself (fringe included): a
                                                # local halo clear of any antialiased glyph edge, not a box
        win = max(6, (xs_max - xs_min + 1) // 6)
        worst_c = None
        for cx in range(xs_min, xs_max + 1, max(1, win // 2)):
            wx0, wx1 = max(0, cx - win), min(W, cx + win + 1)
            ink_px = frame[y0:y1, wx0:wx1][row_core[:, wx0:wx1]]
            bg_px = frame[y0:y1, wx0:wx1][bg_ring[:, wx0:wx1]]
            if ink_px.size == 0 or bg_px.size == 0:
                continue
            c = contrast_ratio(ink_px[:, :3].astype(np.float64).mean(axis=0),
                               bg_px[:, :3].astype(np.float64).mean(axis=0))
            worst_c = c if worst_c is None else min(worst_c, c)
        if worst_c is not None:
            out.append({"kind": e["kind"], "contrast": worst_c, "ink": ink})
    worst = min((x["contrast"] for x in out), default=None)
    return {"lines": out, "worst": worst, "target": LT["wash_contrast"],
            "ok": worst is None or worst >= LT["wash_contrast"]}


OVERLAY = dict(right=4.0, bottom=92.0, size=2.8, wash=0.5, wash_w=40.0, feather=4.0, rise=0.8, exit=0.5,
               max_w=56.0)          # E15: the lower third's measure, mirrored


def overlay_frame(img: Image.Image, t: float, *, start: float, end: float, text: str, fonts: Fonts) -> Image.Image:
    """Text over footage (GRAMMAR 9): dates and counts only, one line, bottom
    right, every numeral in the data face (tabular). It mirrors the lower
    third: flush right at 4% of width, its box bottom at 92% of height, held
    by a feathered wash from the right edge, never a box. In: SETTLE with a
    0.8% rise; out: the last 0.5 s, ease-in, nothing moves."""
    base = _as_rgba(img)
    if t < start or t >= end:
        return base
    L = Layout(*base.size)
    px = L.px(OVERLAY["size"])
    f_txt = _font(fonts.structure, px)
    f_num = _font(fonts.data, round(px * 0.94))
    exit_k = fade_out(t, end, OVERLAY["exit"])
    p = clamp01(SETTLE.progress(t - start))
    w = _measure(text, f_txt, f_num)
    x = L.W - L.w(OVERLAY["right"]) - w
    bottom = L.h(OVERLAY["bottom"])
    baseline = bottom - px * 0.3
    top = bottom - px * 1.3
    # the wash, mirrored from the lower third's: dark at the right edge, gone by wash_w
    xs = np.linspace(0.0, 1.0, L.W, dtype=np.float32)[::-1]
    hx = 1.0 - np.clip(xs / (OVERLAY["wash_w"] / 100.0), 0.0, 1.0)
    hx = hx * hx * (3.0 - 2.0 * hx)
    ys = np.arange(L.H, dtype=np.float32)
    fth = L.h(OVERLAY["feather"])
    vy = np.clip((ys - (top - fth)) / fth, 0.0, 1.0)
    vy = vy * vy * (3.0 - 2.0 * vy)
    rgba = np.zeros((L.H, L.W, 4), np.uint8)
    rgba[..., 3] = ((vy[:, None] * hx[None, :]) * (255.0 * OVERLAY["wash"] * p * exit_k)).astype(np.uint8)
    out = Image.alpha_composite(base, Image.fromarray(rgba))
    sub = Image.new("RGBA", base.size, (0, 0, 0, 0))
    _draw_mixed(ImageDraw.Draw(sub), (x, baseline), text, f_txt, f_num, _rgba(PALETTE["mark_text"], p * exit_k))
    return Image.alpha_composite(out, _shift(sub, (1.0 - p) * L.h(OVERLAY["rise"])))


def overlay_check(L: Layout, text: str, fonts: Fonts) -> float:
    """An overlay is one line, flush right at 4% of width: it fits OVERLAY.max_w
    with every glyph, or TextOverflow (E15). Returns its width."""
    px = L.px(OVERLAY["size"])
    return check_text(text, _font(fonts.structure, px), _font(fonts.data, round(px * 0.94)),
                      max_w=L.w(OVERLAY["max_w"]), what="an overlay")


# The speaker footer (founder ruling 2026-12-11, ``studio.engine.footer``): the name only (A56), small, bottom left
# on the lower third's own left edge and the provenance mark's own bottom inset, so it never meets the mark (bottom
# right), the watermark (top right) or a subtitle (raised above it). It springs out of the lower third's name as that
# lets go (``settle``), and with reduced motion it cuts.
FOOT = dict(size=2.0, bottom=95.0, a=0.82, wash=0.30, wash_pad=6.0, max_w=40.0, exit=0.4, enter=0.3)
FOOT_SPRING = SETTLE


def footer_layout(L: Layout, name: str, fonts: Fonts) -> dict:
    """The footer at rest: {font, size_px, baseline, top, x, w}; refuses a name wider than FOOT.max_w (E15)."""
    px = L.px(FOOT["size"])
    f = _font(fonts.display, px)
    w = check_text(name, f, None, max_w=L.w(FOOT["max_w"]), what="a speaker footer")
    baseline = L.h(FOOT["bottom"]) - px * 0.22
    return {"font": f, "size_px": px, "baseline": baseline, "top": baseline - px * 0.9, "x": L.w(LT["x"]), "w": w}


def footer_top(L: Layout, name: str, fonts: Fonts) -> float:
    """The footer's top edge (px), for raising a subtitle above it."""
    return footer_layout(L, name, fonts)["top"] - L.h(FOOT["wash_pad"] / 4.0)


def footer_frame(img: Image.Image, t: float, *, start: float, end: float, name: str, fonts: Fonts,
                 shrink_from: tuple | None = None, reduced: bool = False) -> Image.Image:
    """Draw the speaker footer at time t, on screen over [start, end). ``shrink_from`` is the lower third (lines,
    kind, flag) it springs out of: its name's size and baseline move to the footer's on ``settle``; otherwise (or
    with ``reduced``) it fades in over FOOT.enter, or simply cuts in with ``reduced``. It lets go over FOOT.exit."""
    base = _as_rgba(img)
    if t < start or t >= end:
        return base
    L = Layout(*base.size)
    lay = footer_layout(L, name, fonts)
    k_out = let_go(t, end, FOOT["exit"])
    size, baseline, a_in = float(lay["size_px"]), lay["baseline"], 1.0
    if not reduced:
        if shrink_from is not None:
            els, _ = lower_third_layout(L, shrink_from[0], fonts, shrink_from[1], shrink_from[2])
            nm = next(e for e in els if e["kind"] == "name")
            p = clamp01(FOOT_SPRING.progress(t - start))
            size = nm["size"] + (size - nm["size"]) * p
            baseline = nm["baseline"] + (baseline - nm["baseline"]) * p
        else:
            a_in = clamp01((t - start) / FOOT["enter"])
    alpha = clamp01(a_in * k_out)
    f = lay["font"] if abs(size - lay["size_px"]) < 0.5 else _font(fonts.display, max(1, round(size)))
    top = baseline - size * 0.9
    wash_w = min(100.0, (lay["x"] + f.getlength(name)) / L.W * 100.0 + FOOT["wash_pad"])
    out = Image.alpha_composite(base, _wash(L, top, alpha, peak=FOOT["wash"], width=wash_w))
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.text((lay["x"], baseline), name, font=f, fill=_rgba(PALETTE["mark_text"], FOOT["a"] * alpha), anchor="ls")
    return Image.alpha_composite(out, layer)


def lower_third_top(L: Layout, lines, fonts: Fonts, kind="speaker", flag=None) -> float:
    """Top edge (px) of a lower third's block, for raising a subtitle above it."""
    return lower_third_layout(L, lines, fonts, kind, flag)[1]


# --------------------------------------------------------------------------
# Subtitles (layout only: the film ships subtitles as tracks, never burned in).
# --------------------------------------------------------------------------


def subtitle_check(L: Layout, text: str, font_path: str, *, nastaliq: bool = False) -> list[float]:
    """A burned cue's lines as written (one per ``\\n``): each fits SUB.max_w of
    the width with every glyph, or TextOverflow (E15). Returns the widths."""
    f = _font(font_path, L.px(SUB["size"]))
    return [check_text(ln, f, max_w=L.w(SUB["max_w"]), what="a burned subtitle line") for ln in str(text).split("\n")]


def subtitle_frame(img: Image.Image, text: str, font_path: str, *, rtl: bool = False, nastaliq: bool = False,
                   raise_above: float | None = None, alpha: float = 1.0) -> Image.Image:
    """A cue at bottom centre on a per-line scrim, 3.9% of frame height, raised
    above a lower third when ``raise_above`` (that block's top, px) is given.
    Complex scripts need Pillow built with libraqm for shaping; without it this
    draws glyphs unshaped, which is fine for layout checks only. rtl or
    nastaliq, with raqm actually available, opens the font through
    ``_font_raqm`` instead of ``_font``: ``ImageDraw.text``'s own
    ``direction`` kwarg requires a font loaded with RAQM layout (a BASIC-
    loaded font raises), and the BASIC pin everywhere else in this module
    (``_font``'s docstring) must not break the one path that needs raqm to
    read correctly at all."""
    base = _as_rgba(img)
    L = Layout(*base.size)
    px = L.px(SUB["size"])
    use_raqm = (rtl or nastaliq) and features.check("raqm")
    f = _font_raqm(font_path, px) if use_raqm else _font(font_path, px)
    lh = SUB["lh_nastaliq"] if nastaliq else SUB["lh"]
    lines = text.split("\n")
    box_h = px * lh
    bottom = (raise_above - L.h(SUB["gap"])) if raise_above is not None else L.h(SUB["bottom"])
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    kw = {"direction": "rtl"} if (rtl and use_raqm) else {}
    for i, line in enumerate(reversed(lines)):
        top = bottom - (i + 1) * box_h
        baseline = top + px * (0.78 + (lh - 1.0) / 2.0)
        w = f.getlength(line)
        x = (L.W - w) / 2.0
        pad = 0.45 * px
        d.rounded_rectangle([x - pad, top, x + w + pad, top + box_h], radius=3, fill=(0, 0, 0, int(255 * MARK_SCRIM_ALPHA * alpha)))
        d.text((x, baseline), line, font=f, fill=_rgba(PALETTE["mark_text"], alpha), anchor="ls", **kw)
    return Image.alpha_composite(base, layer)


# --------------------------------------------------------------------------
# Cards over black: chapter, record-is-silent, title. All are CARD (the
# mark's glyph is drawn separately by mark_frame so no card forgets it).
# --------------------------------------------------------------------------


def _black(size) -> Image.Image:
    return Image.new("RGBA", size, PALETTE["black"] + (255,))


def chapter_card_layout(L: Layout, number: int, title: str, dates: str, fonts: Fonts) -> dict:
    """The chapter card's two lines as drawn (E15): ``<number>  <title>`` and
    the dates, each one line inside SAFE_W of the width, every glyph present,
    or TextOverflow. The number and every digit run of the title are
    JetBrains Mono 300 matched to the title's Fraunces 300 (BRAND-KIT 7a); the
    dates are mono throughout. ``chapter_card_frame`` draws the records'
    spans and nothing else."""
    f_t = _font(fonts.display, L.px(CHAPTER["title"]))
    f_n = display_data_font(fonts, L.px(CHAPTER["title"]))
    f_d = _font(fonts.data, L.px(CHAPTER["dates"]))
    num = f"{number}"
    gap = 0.55 * f_t.size
    check_text(num, f_n, what="the chapter number")
    check_text(title, f_t, f_n, what="the chapter title")
    w = f_n.getlength(num) + gap + _measure(title, f_t, f_n)
    if w > L.w(SAFE_W) + 0.5:
        raise TextOverflow(f"the chapter line is {100 * w / L.W:.1f}% of the width; at most {SAFE_W:g}% fit on one line: "
                           f"{num}  {title!r}")
    dw = check_text(dates, f_d, max_w=L.w(SAFE_W), what="the chapter dates") if dates else 0.0
    x = (L.W - w) / 2.0
    spans = text_spans(x, num, f_n, None, alpha=0.8) + text_spans(x + f_n.getlength(num) + gap, title, f_t, f_n)
    return {"fonts": (f_t, f_n, f_d), "gap": gap,
            "lines": [{"role": "title", "text": f"{num} {title}", "num": num, "title": title, "x": x, "w": w,
                       "spans": spans},
                      {"role": "dates", "text": dates, "x": (L.W - dw) / 2.0, "w": dw,
                       "spans": text_spans((L.W - dw) / 2.0, dates, f_d, None)}]}


def chapter_card_frame(img: Image.Image, t: float, *, start: float, end: float, number: int, title: str,
                       dates: str, fonts: Fonts) -> Image.Image:
    """``<number>  <title>`` on one line, the dates beneath in tabular figures
    (GRAMMAR 9). In: the title rises 0.6% of frame height on ARRIVE; a short
    centred rule grows from its middle on DRIFT (+0.1 s); the dates follow on
    SETTLE (+0.25 s). Out: a 0.4 s ease-in fade. The frame is black."""
    base = _black(img.size)
    if t < start or t >= end:
        return base
    L = Layout(*base.size)
    exit_k = fade_out(t, end, CHAPTER["exit"])
    lay = chapter_card_layout(L, number, title, dates, fonts)
    f_d = lay["fonts"][2]
    head, dl = lay["lines"]
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    by = L.h(CHAPTER["baseline"])
    p = ARRIVE.progress(t - start)
    a = clamp01(p) * exit_k
    dy = (1.0 - clamp01(p)) * L.h(CHAPTER["rise"])
    sub = Image.new("RGBA", base.size, (0, 0, 0, 0))
    _draw_spans(ImageDraw.Draw(sub), by, head["spans"], PALETTE["bone"], a)
    layer.alpha_composite(_shift(sub, dy))
    rp = clamp01(DRIFT.progress(t - start - 0.10)) * exit_k
    rl = L.w(CHAPTER["rule_len"]) * rp
    ry = by + L.h(1.6)
    if rl >= 1:
        d.rectangle([L.W / 2 - rl / 2, ry, L.W / 2 + rl / 2, ry + max(1, round(L.h(CHAPTER["rule_h"])))],
                    fill=_rgba(PALETTE["bone"], 0.6 * exit_k))
    dp = SETTLE.progress(t - start - 0.25) if t >= start + 0.25 else 0.0
    if dp > 0:
        sub = Image.new("RGBA", base.size, (0, 0, 0, 0))
        _draw_spans(ImageDraw.Draw(sub), ry + L.h(1.2) + f_d.size, dl["spans"], PALETTE["bone"], clamp01(dp) * 0.8 * exit_k)
        layer.alpha_composite(_shift(sub, (1.0 - clamp01(dp)) * L.h(CHAPTER["rise"])))
    return Image.alpha_composite(base, layer)


def card_layout(L: Layout, texts, fonts: Fonts, what: str = "card") -> dict:
    """Where every element of a statement card's ``text[]`` is drawn (E15).

    Element 0 is the statement, Fraunces 300 at SILENT.size on SILENT.lh;
    every later element (the Searched line, a source, a filled shortfall
    sentence) is Inter at SILENT.searched on 1.4, SILENT.gap of height above
    it. Each wraps at SILENT.max_w of the width with no line limit, and the
    block is centred. When it is taller than the safe band (SILENT.safe_top
    to SILENT.safe_bottom of the height) every size steps down together by
    SILENT.scale_step, never under SILENT.min_scale (the floor that stays
    readable at 720p: the statement 3.0% of height, 22 px; the rest 1.95%,
    14 px). A card that does not fit at the floor raises TextOverflow: text
    is never cut or dropped.

    Returns ``{"scale", "top", "bottom", "elements": [{"index", "role",
    "text", "px", "lines": [{"text", "x", "baseline", "w", "spans"}]}]}``.
    The drawer draws these records' spans and nothing else, so the card-drawn
    lint compares them with the intended text and card-numerals-mono reads
    their faces. Numerals in the statement are JetBrains Mono 300 matched to
    its Fraunces 300 (BRAND-KIT 7a); in the Inter lines, mono at 94% (BRAND-KIT
    11). At scale 1 the arithmetic is the G2 card's,
    so a card that always fitted keeps its pixels."""
    texts = [str(x) for x in (texts or [])]
    for i, tx in enumerate(texts):
        px = L.px(SILENT["size"] if i == 0 else SILENT["searched"])
        check_text(tx, _font(fonts.display if i == 0 else fonts.structure, px),
                   display_data_font(fonts, px) if i == 0 else _font(fonts.data, round(px * 0.94)),
                   what=f"{what}, element {i}")
    max_w = L.w(SILENT["max_w"])
    safe_top, safe_bottom = L.h(SILENT["safe_top"]), L.h(SILENT["safe_bottom"])
    steps = int(round((1.0 - SILENT["min_scale"]) / SILENT["scale_step"]))
    tried = []
    for k in range(steps + 1):
        scale = round(1.0 - k * SILENT["scale_step"], 6)
        px1 = L.px(SILENT["size"] * scale)
        px2 = L.px(SILENT["searched"] * scale)
        f1, f1n = _font(fonts.display, px1), display_data_font(fonts, px1)      # BRAND-KIT 7a
        f2, f2n = _font(fonts.structure, px2), _font(fonts.data, round(px2 * 0.94))
        gap = L.h(SILENT["gap"] * scale)
        wrapped = []
        for i, tx in enumerate(texts):
            f, fn = (f1, f1n) if i == 0 else (f2, f2n)
            wrapped.append((i, tx, f, fn, _wrap(tx, f, fn, max_w)))
        too_wide = [ln for (_, _, f, fn, lines) in wrapped for ln in lines if _measure(ln, f, fn) > max_w + 0.5]
        h1 = len(wrapped[0][4]) * f1.size * SILENT["lh"] if wrapped else 0
        h2 = 0
        for (i, _, _, _, lines) in wrapped[1:]:
            h2 += len(lines) * f2.size * 1.4 + (gap if lines else 0)
        y = (L.H - h1 - h2) / 2.0
        top, bottom = y, y + h1 + h2
        tried.append({"scale": scale, "height_pct": round(100.0 * (h1 + h2) / L.H, 2), "too_wide": too_wide})
        if too_wide or (texts and (top < safe_top - 0.5 or bottom > safe_bottom + 0.5)):
            continue
        elements = []
        for (i, tx, f, fn, lines) in wrapped:
            if i == 0:
                recs = []
                for ln in lines:
                    w = _measure(ln, f, fn)
                    recs.append({"text": ln, "x": (L.W - w) / 2.0, "baseline": y + f.size * (0.78 + (SILENT["lh"] - 1) / 2), "w": w,
                                 "spans": text_spans((L.W - w) / 2.0, ln, f, fn)})
                    y += f.size * SILENT["lh"]
            else:
                if lines:
                    y += gap
                recs = []
                for ln in lines:
                    w = _measure(ln, f, fn)
                    recs.append({"text": ln, "x": (L.W - w) / 2.0, "baseline": y + f.size * (0.78 + 0.2), "w": w,
                                 "spans": text_spans((L.W - w) / 2.0, ln, f, fn)})
                    y += f.size * 1.4
            elements.append({"index": i, "role": "statement" if i == 0 else "line", "text": tx, "px": f.size,
                             "font": f, "data_font": fn, "lines": recs})
        return {"scale": scale, "top": top, "bottom": bottom, "elements": elements}
    last = tried[-1] if tried else {}
    raise TextOverflow(
        f"{what}: its {len(texts)} text elements do not fit the card at the smallest readable size "
        f"({SILENT['size'] * SILENT['min_scale']:.2f}% and {SILENT['searched'] * SILENT['min_scale']:.2f}% of height): "
        + (f"a word is wider than {SILENT['max_w']:g}% of the width ({last['too_wide'][0]!r})" if last.get("too_wide") else
           f"the block is {last.get('height_pct')}% of the height and the safe band is "
           f"{SILENT['safe_bottom'] - SILENT['safe_top']:g}% ({SILENT['safe_top']:g}% to {SILENT['safe_bottom']:g}%)")
        + "; shorten the text or split the card, nothing is cut")


def card_drawn_text(layout: dict) -> list[str]:
    """What a card layout draws, element by element, as one whitespace-normalised string each."""
    return [_ws_words(" ".join(ln["text"] for ln in e["lines"])) for e in layout["elements"]]


def card_text_problems(texts, layout: dict) -> list[dict]:
    """Every element of ``texts`` that the layout does not draw word for word
    (E15): the comparison is between the layout records the drawer draws and
    the intended text, never OCR."""
    drawn = card_drawn_text(layout)
    out = []
    for i, tx in enumerate(texts or []):
        want = _ws_words(tx)
        got = drawn[i] if i < len(drawn) else None
        if got != want:
            out.append({"index": i, "intended": want, "drawn": got})
    return out


def silent_card_frame(img: Image.Image, t: float, *, start: float, end: float, statement: str = "",
                      searched: str | None = None, fonts: Fonts, texts=None) -> Image.Image:
    """A statement card over black: the record-is-silent card, a perspective
    card, a quote with its source. No spring: the graphic is still. Every
    element of ``texts`` (or ``[statement, searched]``) is drawn, laid out by
    ``card_layout`` (E15). Element 0 fades in over 0.75 s (ease-out sine);
    each later element follows SILENT.stagger s after the one before; all
    fade out together over 0.75 s."""
    base = _black(img.size)
    if t < start or t >= end:
        return base
    L = Layout(*base.size)
    if texts is None:
        texts = [statement] + ([searched] if searched else [])
    lay = card_layout(L, texts, fonts)
    exit_k = 1.0 - ease_in_sine((t - (end - SILENT["fade"])) / SILENT["fade"]) if t > end - SILENT["fade"] else 1.0
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for e in lay["elements"]:
        a = fade_in(t, start + e["index"] * SILENT["stagger"], SILENT["fade"]) * exit_k
        if e["index"]:
            a *= 0.8
        for ln in e["lines"]:
            _draw_spans(d, ln["baseline"], ln["spans"], PALETTE["mark_text"], a)
    return Image.alpha_composite(base, layer)


def wordmark_width(L: Layout, px: int, fonts: Fonts) -> float:
    f_v, f_d = _font(fonts.data, px), _font(fonts.display, px)
    return f_v.getlength("void") + 0.45 * px + f_d.getlength("document")


def draw_wordmark(d: ImageDraw.ImageDraw, x: float, baseline: float, px: int, fonts: Fonts, alpha: float = 1.0):
    """``void`` in the data face, ``document`` in the display face (BRAND.md)."""
    f_v, f_d = _font(fonts.data, px), _font(fonts.display, px)
    d.text((x, baseline), "void", font=f_v, fill=_rgba(PALETTE["bone"], alpha), anchor="ls")
    d.text((x + f_v.getlength("void") + 0.45 * px, baseline), "document", font=f_d, fill=_rgba(PALETTE["bone"], alpha), anchor="ls")


def title_card_layout(L: Layout, title: str, fonts: Fonts) -> dict:
    """The title card's line as drawn (E15): one line inside SAFE_W, every glyph
    present, or TextOverflow; the wordmark beneath is fixed (its words hold no
    numeral). Every digit run of the title ("1906", "11 September 2001") is
    JetBrains Mono 300 matched to the title's Fraunces 300 (BRAND-KIT 7a);
    ``title_card_frame`` draws the line's spans and nothing else."""
    f_t = _font(fonts.display, L.px(TITLE["size"]))
    f_n = display_data_font(fonts, L.px(TITLE["size"]))
    w = check_text(title, f_t, f_n, max_w=L.w(SAFE_W), what="the film title")
    x = (L.W - w) / 2.0
    return {"font": f_t, "data_font": f_n,
            "lines": [{"role": "title", "text": title, "x": x, "w": w, "spans": text_spans(x, title, f_t, f_n)},
                      {"role": "wordmark", "text": "void document"}]}


def title_card_frame(img: Image.Image, t: float, *, start: float, end: float, title: str, fonts: Fonts) -> Image.Image:
    """Film title on one line, ``void document`` beneath (GRAMMAR 9), 5 s, CARD.
    In: the title arrives on ARRIVE (rise 0.6% of H); the wordmark on SETTLE
    0.4 s later. Out: a 0.67 s ease-in fade."""
    base = _black(img.size)
    if t < start or t >= end:
        return base
    L = Layout(*base.size)
    exit_k = fade_out(t, end, TITLE["exit"])
    lay = title_card_layout(L, title, fonts)
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    p = ARRIVE.progress(t - start)
    sub = Image.new("RGBA", base.size, (0, 0, 0, 0))
    by = L.h(50.0)
    _draw_spans(ImageDraw.Draw(sub), by, lay["lines"][0]["spans"], PALETTE["bone"], clamp01(p) * exit_k)
    layer.alpha_composite(_shift(sub, (1.0 - clamp01(p)) * L.h(TITLE["rise"])))
    wp = SETTLE.progress(t - start - 0.4) if t >= start + 0.4 else 0.0
    if wp > 0:
        px = L.px(TITLE["wordmark"])
        sub = Image.new("RGBA", base.size, (0, 0, 0, 0))
        sd = ImageDraw.Draw(sub)
        ww = wordmark_width(L, px, fonts)
        draw_wordmark(sd, (L.W - ww) / 2.0, by + L.h(TITLE["gap"]) + px, px, fonts, clamp01(wp) * exit_k)
        layer.alpha_composite(_shift(sub, (1.0 - clamp01(wp)) * L.h(CHAPTER["rise"])))
    return Image.alpha_composite(base, layer)


LOCKUP = dict(size=5.6, space=0.45, baseline=0.33)   # BRAND-KIT 15: the series lockup, 5.6% of the height
LOCKUP_TEXT = "void document · As It Was"


def lockup_layout(L: Layout, fonts: Fonts) -> dict:
    """BRAND-KIT 15's series lockup as drawn (GRAMMAR A40 lockup card): ``void`` in JetBrains Mono 500, ``document``
    in Fraunces 300, a middle dot, ``As It Was`` in Fraunces 300 italic, at 5.6% of the height, after the logomark and
    one ring diameter of clear space, the whole centred (design/title-sequence/blender/assemble.py's geometry)."""
    px = L.px(LOCKUP["size"])
    f_v, f_d, f_i = _font(fonts.data, px), _font(fonts.display, px), _font(fonts.display_italic, px)
    sp = LOCKUP["space"] * px
    ring_d = 2 * LOGOMARK_RING[1] / 24.0 * px
    words = [("void", f_v), ("document", f_d), ("·", f_d), ("As It Was", f_i)]
    widths = [f.getlength(s) for s, f in words]
    total = px + ring_d + sum(widths) + 3 * sp
    return {"px": px, "x0": (L.W - total) / 2, "baseline": L.H / 2 + LOCKUP["baseline"] * px, "ring_d": ring_d,
            "space": sp, "words": words, "widths": widths, "text": LOCKUP_TEXT}


def lockup_paper(paper: Image.Image, size: tuple[int, int]) -> Image.Image:
    """The record's photographed paper as the lockup's ground: resized and cropped to ``size`` (cover, centred,
    LANCZOS), RGBA."""
    return ImageOps.fit(paper.convert("RGB"), size, Image.LANCZOS, centering=(0.5, 0.5)).convert("RGBA")


def lockup_card_frame(img: Image.Image, t: float, *, start: float, end: float, fonts: Fonts,
                      paper: Image.Image | None = None) -> Image.Image:
    """The series lockup card (GRAMMAR A40 lockup card, BRAND-KIT 15), cut in and cut out: the words are whole from
    the first frame (no ARRIVE, no fade, no exit); the logomark's corners close on ``drift`` and its ember comes in
    over the last tenth of that motion. No second wordmark.

    ``paper=None`` is the v11 form: bone type and mark on film black. With ``paper`` (founder ruling 2026-11-08,
    Record + lockup: title v12 on), the ground is the record's own photographed paper (``lockup_paper``), the words
    and the logomark's ring and corners are drawn in ink (--doc-ink), the ember stays the ember; the layout and the
    timing are the same, and outside [start, end) the frame is the paper."""
    base = _black(img.size) if paper is None else lockup_paper(paper, img.size)
    type_rgb = PALETTE["bone"] if paper is None else PALETTE["ink"]
    if t < start or t >= end:
        return base
    L = Layout(*base.size)
    lay = lockup_layout(L, fonts)
    px, x0, baseline = lay["px"], lay["x0"], lay["baseline"]
    p = clamp01(DRIFT.progress(t - start))
    box = round(px * 24 / 17)                    # the corners span 17 of the mark's 24 units: the type's height
    mark = draw_logomark(box, stroke_rgb=type_rgb, spread=0.08 * (1 - p), ember_alpha=clamp01((p - 0.9) / 0.1))
    base = base.convert("RGBA")
    base.alpha_composite(mark, (round(x0 - (box - px) / 2), round(baseline - LOCKUP["baseline"] * px - box / 2)))
    d = ImageDraw.Draw(base)
    x = x0 + px + lay["ring_d"]
    for (s, f), w in zip(lay["words"], lay["widths"]):
        d.text((x, baseline), s, font=f, fill=_rgba(type_rgb, 1.0), anchor="ls")
        x += w + lay["space"]
    return base


def must_read_text() -> dict[str, float]:
    """Every must-read text size the house draws, % of H, by element (the smallest a layout may step down to)."""
    return {"lower third flag": LT["flag"], "lower third name": LT["name"], "lower third role": LT["role"],
            "lower third source": LT["source"], "lower third flag (flagged)": LT["flag_f"],
            "lower third name (flagged)": LT["name_f"], "provenance label": LABEL["size"],
            "AI-generated label": LABEL_AI["size"], "subtitle": SUB["size"], "chapter title": CHAPTER["title"],
            "chapter dates": CHAPTER["dates"], "statement card": SILENT["size"] * SILENT["min_scale"],
            "statement card, searched": SILENT["searched"] * SILENT["min_scale"], "title": TITLE["size"],
            "title wordmark": TITLE["wordmark"], "credits": CREDITS["size"], "credits heading": CREDITS["heading"],
            "overlay": OVERLAY["size"]}


def phone_legibility(width: int = 1920, height: int = 1080, extra: dict[str, float] | None = None) -> list[dict]:
    """Each must-read text's rendered size on the landscape phone (PHONE), for a master of ``width`` x ``height``:
    {element, pct_h, px, ok}. ``extra`` adds sizes drawn elsewhere (the map renderer's), % of H by element."""
    scale = PHONE["width_px"] / float(width)
    sizes = dict(must_read_text(), **(extra or {}))
    return [{"element": k, "pct_h": round(v, 3), "px": round(v / 100.0 * height * scale, 2),
             "ok": v / 100.0 * height * scale >= PHONE["min_px"] - 1e-9} for k, v in sizes.items()]

def credits_fonts(L: Layout, fonts: Fonts):
    return (_font(fonts.data, L.px(CREDITS["heading"])), _font(fonts.structure, L.px(CREDITS["size"])),
            _font(fonts.data, round(L.px(CREDITS["size"]) * 0.94)))


def credits_wrap(L: Layout, text: str, fonts: Fonts, chars: int = 90) -> list[str]:
    """A credit's lines: broken at ``chars`` characters (the G2 credits), and
    any line still wider than the column (CREDITS.col_w) broken again by its
    measured width, so every word is drawn inside the column (E15)."""
    _, f_l, f_n = credits_fonts(L, fonts)
    col = L.w(CREDITS["col_w"])
    out, cur = [], ""
    for w in str(text).split():
        if cur and len(cur) + 1 + len(w) > chars:
            out.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    if cur:
        out.append(cur)
    final = []
    for ln in out:
        final += _wrap(ln, f_l, f_n, col) if _measure(ln, f_l, f_n) > col else [ln]
    return final


def credits_layout(L: Layout, blocks, fonts: Fonts) -> dict:
    """Where each credit line sits on the roll, from the roll's top (px), and
    when it has fully entered the frame (s after the credits start). Every
    line fits the column with its glyphs, or TextOverflow (E15). Each line
    and heading records its spans (the heading mono, a line Inter with its
    numerals in mono at 94%), which ``credits_frame`` draws and
    card-numerals-mono reads."""
    f_h, f_l, f_n = credits_fonts(L, fonts)
    lh = f_l.size * CREDITS["lh"]
    col = L.w(CREDITS["col_w"])
    speed = L.h(CREDITS["speed"])
    x = (L.W - col) / 2.0
    y, lines, headings = 0.0, [], []
    for heading, rows in blocks:
        check_text(heading.upper(), f_h, what="a credits heading")
        if _tracked_width(heading.upper(), f_h, 0.12) > col + 0.5:
            raise TextOverflow(f"a credits heading is wider than the column: {heading!r}")
        headings.append({"text": heading.upper(), "y": y, "spans": [{"text": heading.upper(), "x": x, "font": f_h}]})
        y += lh * 1.3
        for ln in rows:
            w = check_text(ln, f_l, f_n, max_w=col, what="a credit line")
            lines.append({"text": ln, "y": y, "w": w, "entered_s": (y + f_l.size * 0.9 + f_l.size * 0.3) / speed,
                          "spans": text_spans(x, ln, f_l, f_n)})
            y += lh
        y += lh * 0.8
    return {"lines": lines, "headings": headings, "height": y, "speed": speed, "x": x,
            "last_entered_s": lines[-1]["entered_s"] if lines else 0.0}


def credits_frame(img: Image.Image, t: float, *, start: float, blocks, fonts: Fonts) -> Image.Image:
    """End credits over black: a constant-speed roll at 5.2% of frame height
    per second (a projector does not ease), fading in over the first second.
    ``blocks`` is a list of (heading, [lines]). The text is the generator's
    output from sources.json (GRAMMAR 9), never typed here."""
    base = _black(img.size)
    if t < start:
        return base
    L = Layout(*base.size)
    f_h, f_l, f_n = credits_fonts(L, fonts)          # the faces credits_layout records, so its spans are these
    lh = f_l.size * CREDITS["lh"]
    y = L.H - (t - start) * L.h(CREDITS["speed"])
    a = fade_in(t, start, CREDITS["fade_in"], ease_out_quad)
    x = (L.W - L.w(CREDITS["col_w"])) / 2.0
    layer = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for heading, lines in blocks:
        if -lh < y < L.H + lh:
            _draw_tracked(d, (x, y + f_h.size), heading.upper(), f_h, _rgba(PALETTE["safelight"], 0.9 * a), 0.12)
        y += lh * 1.3
        for ln in lines:
            if -lh < y < L.H + lh:
                _draw_spans(d, y + f_l.size * 0.9, text_spans(x, ln, f_l, f_n), PALETTE["bone"], a)
            y += lh
        y += lh * 0.8
    return Image.alpha_composite(base, layer)


# --------------------------------------------------------------------------
# Stills: fit at native aspect (GRAMMAR 7.5) and a rostrum move.
# --------------------------------------------------------------------------


# A34 (R12, founder: "show the original, then slowly zoom in to what matters... it should fill the screen"): the
# FILL camera preset for a picture narrower than 16:9 (4:3 footage, a square or portrait photograph). It opens on
# the whole original for ``open_s`` (pillarboxed, A7), then moves on the rostrum curve (section 6's Ken Burns ease)
# over ``move_s`` to the largest 16:9 window inside the picture about its focus, and holds there. A shot shorter
# than open_s + move_min_s opens for 40% of itself and moves over the rest.
FILL = dict(open_s=2.5, move_s=6.0, move_min_s=3.0, curve="rostrum", default_min_s=6.0)

# A41 (TOUR; founder, 2026-10-17: "take the user through the artifact as needed, but use the full resolution of the
# screen"): every still fills 16:9 on every frame (z = 1 is the largest 16:9 window inside the picture, and the camera
# never goes below it), and the shot is a path of stops the camera tours on the rostrum curve. These are its numbers
# (studio/engine/tour.py draws them):
#   hold_creep_after_s  a stop held longer than this keeps creeping, so no frame is frozen
#   creep_scale_per_s   the creep: the picture's scale grows 1.5% a second (the brief's 1 to 2%), or shrinks where the
#                       softness cap is reached, or ...
#   creep_drift_per_s   ... a slow drift of 1% of the frame a second where scale cannot change (at the fill and the cap)
#   pan_guide_per_s     a pan faster than a third of the frame per second is a warning (pacing is guidance, A39)
#   zoom_guide_per_s    a zoom changing scale faster than 15% a second is a warning
#   still_eps_per_s     slower than this (frame or log-scale per second) the camera is landed on a stop, for the
#                       continuity check across a cut (a creep is under it)
#   sample_hz           how often the guards sample the path (the people and fill checks)
#   still_max_upscale   the softness cap for a still on the 1080p master unless the film states fill_max_upscale
#                       (founder, 2026-10-17: "fill the frame, soft is acceptable up to 3x"); a clip keeps A34's 1.6
#   whole_creep_max     a still held whole under a fill_exception creeps inside its own shape (pillarboxed, never
#                       frozen) at creep_scale_per_s, to at most this zoom of the whole (founder, 2026-10-17)
TOUR = dict(hold_creep_after_s=1.5, creep_scale_per_s=0.015, creep_drift_per_s=0.01, pan_guide_per_s=1 / 3,
            zoom_guide_per_s=0.15, still_eps_per_s=0.03, sample_hz=8.0, curve="rostrum",
            still_max_upscale=3.0, whole_creep_max=1.06)

# A43 (cinematography truth): the numbers the framing truth lints read (studio/engine/tour.py).
#   face_zmax               a stop whose window frames a kind face|person region (or a located person) is never
#                           pushed past this, creep included (7.2's face cap, now derived from the ledger)
#   framed_share            a region counts as framed by a window when at least this share of its area is inside
#   auto_confidence_floor   a machine box (source: auto) under this confidence is ignored for framing: the person
#                           it marks counts as unlocated, so the still degrades toward the whole (founder ruling 2)
#   anchor_early_s          on measured word timings a person stop bound to a name arrives no earlier than this
#   anchor_late_s           ... and no later than this after the name's onset
#   anchor_estimated_lead_s on estimated (character-share) timings it arrives at least this early and holds
#                           through the name
#   anchor_lead_s           how early the engine's own person stop arrives on measured timings (the schema's default)
#   nest_share              a person box this much inside another (a face inside its figure) is the same person
#   A47 (the camera ends on the subject; studio/engine/tour.py subject_stops, end_pose):
#   settle_s                the subject stop is reached at least this long before the cut
#   settle_read_s           ... this long when it is text, a face or a person (read, then cut)
#   whole_weight            where a ``whole`` still holds along the axis its fill window can travel, as a share of
#                           that travel from the top (or the left): upper-weighted for a person, crowd or place
#   whole_weight_record     ... centred for a record (a document, map, painting or object, or compose centred:)
#   golden_band             the band (and its mirror, 1 - band) the subject's centre sits in on each axis (golden)
#   phi                     the first placement tried (0.382 and 0.618); thirds (1/3, 2/3) is the fallback
#   compose_edge            the subject box stays this share of the window inside its edges at the end pose
#   eye_person, eye_face    where the eyes sit in a person box and a face box, from the top (eyes near the upper third)
#   centred_band            a subject centre within this of 0.5 reads as centred (the records' verdict)
#   whole_hold_min_shown    WHOLE_HOLD_MIN_SHOWN: a ``whole`` still holds on its fill only when the fill shows at
#                           least this share of the picture; under it the camera sweeps once end to end (A47; founder
#                           ruling pending, default option (c) 0.90; 0 always holds, 1.01 always sweeps)
#   waypoint_hold_s         a covering pass that would still miss a located person holds this long on them
#   end_hold_s              a pass that must show the whole picture holds each end this long (a frame lands on it)
#   Cinematography ticket #3 (contact sheets) and #4 (tour lints): guide numbers, not GRAMMAR thresholds, moved
#   here so the preview tool (studio/engine/sheets.py) and the lint module (studio/engine/tourlint.py) read one
#   source rather than each keeping its own copy:
#   thirds                  the two third-lines drawn as a composition guide (the fallback to phi, A47)
#   action_safe             EBU R95 / SMPTE ST 2046-1 action-safe inset, a share of W and H
#   graphics_safe           ... graphics-safe inset (BRAND-KIT 4 accepts the mark zone sitting outside it)
#   under_text_share        `subject-under-text` (groundwork brief section 4): warns at this overlap share
#   under_text_block_share  ... and blocks a `must_show` region (section 4): "covered" means this much or more
#   whole_share, detail_share  doctrine 2.2: WHOLE shows this much of the picture or more, DETAIL this much or less
#   face_under_text_share   A51 (doctrine section 4, "faces never"): a face reads as under live text (an active LT
#                           or SUB zone) at any overlap past this share; 0.0 is "never"
#   head_share              A51: a located person with no face box has its head in the top this share of its box
#   A53 (the dissolve keeps its subject; cinematography ticket #9, doctrine 2.9's "three joints"):
#   dissolve_default_s      the `dissolve: true` shorthand's own duration when the shot states none (inside
#                           7.3's 0.5 to 1.5 s, the house's narrower 0.75 to 1.0 s target)
#   dissolve_budget_s       the house guidance budget: about one dissolve every this many seconds of film
#   dissolve_match_tol      `dissolve-rule`'s position-match tolerance, a share of the frame, read against
#                           `tour.match_start`'s own leftover error (doctrine 2.9: matched within about 5%)
#   A54 (the move chooser; founder ruling 2026-10-18 on the face cap):
#   face_detail             FACE_DETAIL: "proposal" (the ruling) lifts the face cap to the DETAIL limit for one
#                           person the caption binds (A43) or one located adult the item's own text names in a public
#                           role (tour.PUBLIC_ROLE_WORDS), never in a crowd, a no_zoom still, a minor or a
#                           `dignity: true` item; "strict" keeps z 1.3 for every face
#   face_detail_share       ... the lifted limit: the window still shows at least this share of the picture
#   field_const_share       a no_zoom still's constant-scale pan sits at this share of the picture (FIELD) where
#                           the softness cap allows, else at the fill
WHOLE_HOLD_MIN_SHOWN = 0.90
FACE_DETAIL = "proposal"
CINE = dict(face_zmax=1.3, framed_share=0.5, auto_confidence_floor=0.5, anchor_early_s=0.8, anchor_late_s=0.25,
            anchor_estimated_lead_s=1.0, anchor_lead_s=0.5, nest_share=0.8,
            settle_s=1.0, settle_read_s=1.5, whole_weight=0.38, whole_weight_record=0.5, golden_band=(0.30, 0.44),
            phi=0.382, compose_edge=0.02, eye_person=0.12, eye_face=0.4, centred_band=0.06,
            whole_hold_min_shown=WHOLE_HOLD_MIN_SHOWN, waypoint_hold_s=0.3, end_hold_s=0.1,
            thirds=(1 / 3, 2 / 3), action_safe=0.035, graphics_safe=0.05, under_text_share=0.10,
            under_text_block_share=0.90, whole_share=0.8, detail_share=0.4,
            face_under_text_share=0.0, head_share=0.22,
            dissolve_default_s=0.9, dissolve_budget_s=180.0, dissolve_match_tol=0.05,
            face_detail=FACE_DETAIL, face_detail_share=0.25, field_const_share=0.6)

# A50 (cinematography ticket #12; founder ruling 3, 2026-10-17: "Detail stop in a fill_exception shot: (b). One DETAIL
# stop within 3x, bracketed by the whole picture at both ends"): a still held whole under fill_exception may move in
# to one detail inside its own pillarboxed shape and back out to the whole (studio/engine/bracket.py). z here is the
# zoom of the whole (z 1 the whole picture at its native aspect), the frame space the exception already moves in.
#   open_s            the whole opens at least this long before the push (CINE settle_s: long enough to read it)
#   end_s             ... and the pull lands on the whole at least this long before the cut
#   hold_s            the detail holds at least this long (CINE settle_read_s)
#   read_line_s       a text detail holds a line this long (doctrine 2.9: one line per 1.0 to 1.5 s) when its
#                     region states ``lines``; ...
#   read_default_s    ... else this long (a page whose line count is not known)
#   margin            the detail frames its region whole with this margin (tour.roi_stop's own)
#   cross_s           the 7-second rule: a point crosses the frame in no less than this (A49 pan-speed-px)
#   zoom_cruise       the zoom cruise guide, 5% a second (A49 zoom-speed)
#   open_creep_share  the opening's creep takes at most this share of the push's own depth (log), so the push,
#                     not the breath, is the move; never past TOUR whole_creep_max either
#   min_detail_z      BRACKET_MIN_Z: a push shallower than this would not read as a move (a stop showing more than
#                     64% of the picture), so the shot keeps whole + creep (reviewer, 2026-10-17; founder to confirm)
BRACKET_MIN_Z = 1.25
BRACKET = dict(open_s=CINE["settle_s"], end_s=CINE["settle_s"], hold_s=CINE["settle_read_s"], read_line_s=1.25,
               read_default_s=3.0, margin=1.25, cross_s=7.0, zoom_cruise=0.05, open_creep_share=1 / 3,
               min_detail_z=BRACKET_MIN_Z)


def still_view(size, L: Layout, *, z: float = 1.0, cx: float = 0.5, cy: float = 0.5, clamp: str = "frame"):
    """Where a still lands for a camera at zoom z about the frame-space centre
    (cx, cy). z = 1 is the whole photograph fitted at its native aspect on the
    field (GRAMMAR 7.5, amendment A7). Returns ``(src, dst)``: ``src`` is the
    window in image pixels (x0, y0, x1, y1) and ``dst`` the frame rectangle it
    is drawn into; whatever of ``dst`` lies outside the photograph stays the
    letterbox field.

    ``clamp``:
      - ``"frame"``: the window stays inside the frame (the kit demo's move).
      - ``"image"``: the window stays inside the photograph on every axis where
        it fits, so a move can fill 16:9 without showing the field (a fill;
        the studio allows it only when the shot's ``fill_ok`` is true).
      - ``"native"``: the picture keeps the photograph's own shape and place on
        the field and the camera moves inside that shape (A7 without a fill).
    """
    iw, ih = size
    s = min(L.W / iw, L.H / ih)
    fw, fh = iw * s, ih * s
    ox, oy = (L.W - fw) / 2.0, (L.H - fh) / 2.0
    z = max(1.0, float(z))

    def to_img(x, y):
        return ((x - ox) / s, (y - oy) / s)

    if clamp == "native":
        ww, wh = fw / z, fh / z
        x0 = min(max(cx * L.W - ww / 2, ox), ox + fw - ww)
        y0 = min(max(cy * L.H - wh / 2, oy), oy + fh - wh)
        a, b = to_img(x0, y0), to_img(x0 + ww, y0 + wh)
        return (a[0], a[1], b[0], b[1]), (ox, oy, ox + fw, oy + fh)
    ww, wh = L.W / z, L.H / z
    if clamp == "image":
        def axis(c, w, lo, span):
            if w <= span:
                return min(max(c - w / 2, lo), lo + span - w)
            return lo + span / 2 - w / 2          # wider than the photograph: keep it centred
        x0 = axis(cx * L.W, ww, ox, fw)
        y0 = axis(cy * L.H, wh, oy, fh)
    else:
        x0 = min(max(cx * L.W - ww / 2, 0), L.W - ww)
        y0 = min(max(cy * L.H - wh / 2, 0), L.H - wh)
    a, b = to_img(x0, y0), to_img(x0 + ww, y0 + wh)
    return (a[0], a[1], b[0], b[1]), (0.0, 0.0, float(L.W), float(L.H))


# How fit_still samples (cine ticket 1, 2026-10-17): a Lanczos resize of the fractional window, which
# prefilters a reduction (no twinkle on halftones, engravings, hatching or type at a 2-3x stop) and has
# no bicubic sub-pixel phase "breathing" on a creep. Part of every segment's cache key (render.shot_key):
# change it whenever the sampling changes, so no cached frame of the old sampling is reused.
RESAMPLE = "lanczos-box-1"


def _sample_window(rgb: Image.Image, src, size) -> Image.Image:
    """The image window ``src`` (x0, y0, x1, y1 in image pixels, fractional,
    possibly reaching past the photograph) drawn into a ``size`` canvas with
    filtered (Lanczos) sampling. A canvas pixel whose centre falls outside the
    photograph is the letterbox field, as the bicubic transform's fill was."""
    W, H = size
    iw, ih = rgb.size
    x0, y0, x1, y1 = (float(v) for v in src)
    sx, sy = (x1 - x0) / W, (y1 - y0) / H

    def span(a, s, n, lim):                 # canvas pixels [lo, hi) whose centres lie on the photograph
        lo = max(0, math.ceil(-a / s - 0.5 - 1e-9))
        hi = min(n, math.floor((lim - a) / s - 0.5 + 1e-9) + 1)
        return lo, hi

    X0, X1 = span(x0, sx, W, iw)
    Y0, Y1 = span(y0, sy, H, ih)
    if X1 <= X0 or Y1 <= Y0:
        return Image.new("RGB", (W, H), PALETTE["letterbox"])
    box = (min(max(x0 + X0 * sx, 0.0), iw), min(max(y0 + Y0 * sy, 0.0), ih),
           min(max(x0 + X1 * sx, 0.0), iw), min(max(y0 + Y1 * sy, 0.0), ih))
    pic = rgb.resize((X1 - X0, Y1 - Y0), Image.Resampling.LANCZOS, box=box)
    if (X0, Y0, X1, Y1) == (0, 0, W, H):
        return pic
    out = Image.new("RGB", (W, H), PALETTE["letterbox"])
    out.paste(pic, (X0, Y0))
    return out


def fit_still(still: Image.Image, L: Layout, *, z: float = 1.0, cx: float = 0.5, cy: float = 0.5,
              clamp: str = "frame") -> Image.Image:
    """Letterbox or pillarbox the photograph on the letterbox field, then take
    the window (zoom z about centre cx, cy in 0..1) with filtered sampling
    (``RESAMPLE``: Lanczos over the fractional window, so a reduction is
    prefiltered). ``clamp`` is as ``still_view`` says."""
    src, dst = still_view(still.size, L, z=z, cx=cx, cy=cy, clamp=clamp)
    rgb = still if still.mode == "RGB" else still.convert("RGB")
    if dst == (0.0, 0.0, float(L.W), float(L.H)):
        return _sample_window(rgb, src, (L.W, L.H))
    x0, y0 = int(round(dst[0])), int(round(dst[1]))
    dw, dh = int(round(dst[2])) - x0, int(round(dst[3])) - y0
    out = Image.new("RGB", (L.W, L.H), PALETTE["letterbox"])
    out.paste(_sample_window(rgb, src, (dw, dh)), (x0, y0))
    return out


def _path_point(points, e: float) -> dict:
    """Position ``e`` (0..1) along a polyline of framings, each leg weighted by
    how far the camera travels on it (log zoom plus centre distance); zoom is
    geometric along a leg so its speed reads even."""
    legs = []
    for a, b in zip(points, points[1:]):
        d = abs(math.log(b["z"] / a["z"])) + abs(b.get("x", 0.5) - a.get("x", 0.5)) + abs(b.get("y", 0.5) - a.get("y", 0.5))
        legs.append(max(d, 1e-9))
    pos = clamp01(e) * sum(legs)
    for (a, b), d in zip(zip(points, points[1:]), legs):
        if pos <= d:
            u = pos / d
            return {"z": a["z"] * (b["z"] / a["z"]) ** u,
                    "x": a.get("x", 0.5) + (b.get("x", 0.5) - a.get("x", 0.5)) * u,
                    "y": a.get("y", 0.5) + (b.get("y", 0.5) - a.get("y", 0.5)) * u}
        pos -= d
    return {"z": points[-1]["z"], "x": points[-1].get("x", 0.5), "y": points[-1].get("y", 0.5)}


def rostrum_framing(t: float, dur: float, frm: dict, to: dict, via=()) -> dict:
    """The framing {"z", "x", "y"} at time t of a rostrum move. With no
    ``via`` it is the kit's straight move (z, x and y linear in the rostrum
    curve); with ``via`` it runs the polyline frm, *via, to."""
    e = rostrum(t, dur)
    if not via:
        return {"z": frm["z"] + (to["z"] - frm["z"]) * e,
                "x": frm.get("x", 0.5) + (to.get("x", 0.5) - frm.get("x", 0.5)) * e,
                "y": frm.get("y", 0.5) + (to.get("y", 0.5) - frm.get("y", 0.5)) * e}
    return _path_point([frm, *via, to], e)


def rostrum_move(still: Image.Image, L: Layout, t: float, dur: float, frm: dict, to: dict, *,
                 via=(), clamp: str = "frame") -> Image.Image:
    """Ken Burns between two framings {"z", "x", "y"} on the rostrum curve,
    optionally through ``via`` framings, clamped as ``still_view`` says."""
    f = rostrum_framing(t, dur, frm, to, via)
    return fit_still(still, L, z=f["z"], cx=f["x"], cy=f["y"], clamp=clamp)


# --------------------------------------------------------------------------
# Tables and the demo.
# --------------------------------------------------------------------------


def preset_table() -> str:
    rows = ["| preset | k | c | m | zeta | overshoot | settle (s) | 24 fps | 25 fps | 30 fps | says |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for s in PRESETS:
        rows.append(f"| `{s.name}` | {s.k:g} | {s.c:g} | {s.m:g} | {s.zeta:.3f} | {100 * s.overshoot():.2f}% | {s.settle_time():.3f} | {s.frames(24)} | {s.frames(25)} | {s.frames(30)} | {s.says} |")
    return "\n".join(rows)


def _demo(out_dir: Path, media: Path, fps: int = 24, seconds: float = 6.0, every: int = 5, size=(1280, 720)) -> None:
    """A 6 s strip: shot A (ARCHIVE, rostrum push) with the watermark settling
    and a flagged lower third; a cut to shot B (RECONSTRUCTED, 4-frame class
    fade); a dip to black; a chapter card. PNG every ``every`` frames."""
    fonts = Fonts()
    L = Layout(*size)
    out_dir.mkdir(parents=True, exist_ok=True)
    a = Image.open(media / "S-038.jpg").convert("RGB")
    b = Image.open(media / "S-036.jpg").convert("RGB")
    # Demo text is layout sample only: never attribute invented words to a real
    # person or document (GRAMMAR section 1). Dates are the year depicted.
    shots = [dict(start=0.0, cls="ARCHIVE", label=mark_label("ARCHIVE", "1947")),
             dict(start=3.0, cls="RECONSTRUCTED", label=mark_label("RECONSTRUCTED", "1947", "stabilised")),
             dict(start=5.0, cls="CARD", label="")]
    lt_lines = ["Sample speaker", "Role, year (layout sample)",
                "Source title, archive  ·  read by a computer voice"]
    flag = "Account of a named government, year (layout sample)"
    cue = "Sample subtitle, line one of two,\nfor layout only."
    dip_start, dip = 4.5, 0.5
    n = int(round(seconds * fps))
    for f in range(0, n, every):
        t = f / fps
        if t < 3.0:
            frame = rostrum_move(a, L, t, 3.0, {"z": 1.0}, {"z": 1.12})
        elif t < 5.0:
            frame = rostrum_move(b, L, t - 3.0, 2.0, {"z": 1.15, "x": 0.35}, {"z": 1.15, "x": 0.65})
        else:
            frame = Image.new("RGB", size, PALETTE["black"])
        frame = frame.convert("RGBA")
        if t < 5.0:
            lvl = dip_level(t - dip_start, dip) if dip_start <= t < dip_start + dip else 1.0
            if lvl < 1.0:
                arr = np.asarray(frame, dtype=np.float32)
                arr[..., :3] *= lvl
                frame = Image.fromarray(arr.astype(np.uint8))
            frame = lower_third_frame(frame, t, start=0.4, end=4.4, lines=lt_lines, fonts=fonts, flag=flag)
            if 0.4 <= t < 4.4:
                top = lower_third_top(L, lt_lines, fonts, flag=flag)
                frame = subtitle_frame(frame, cue, fonts.structure_medium, raise_above=top,
                                       alpha=fade_out(t, 4.4, 0.5) * fade_in(t, 0.4, 0.2))
            frame = watermark(frame, t, start=0.0, card_spans=[(5.0, 6.5)])
        else:
            frame = chapter_card_frame(frame, t, start=5.0, end=9.0, number=4, title="The roads",
                                       dates="August to November 1947", fonts=fonts)
        frame = mark_frame(frame, t, shots, fonts)
        frame.convert("RGB").save(out_dir / f"f{f:04d}.png")
    print(f"demo: {len(range(0, n, every))} frames -> {out_dir}")


def _youtube_watermark(path: Path) -> None:
    """150x150 transparent PNG for YouTube's branding watermark: the logomark in
    bone with its ember, no halo (YouTube draws it at its own low opacity)."""
    img = draw_logomark(150, halo=0.0)
    img.save(path)
    print(f"youtube watermark -> {path}")


KIT_DIR = Path(__file__).resolve().parents[2] / "design" / "brand-kit"


def main(here: Path | None = None, argv=None) -> None:
    """The kit CLI. ``--table`` prints the presets; otherwise it writes the
    YouTube watermark PNG and the demo strip into the brand-kit folder (build
    outputs, gitignored)."""
    import sys
    here = here or KIT_DIR
    argv = sys.argv[1:] if argv is None else argv
    if "--table" in argv:
        print(preset_table())
        for s in PRESETS:
            print(s.name, s.css_linear())
        return
    _youtube_watermark(here / "watermark-youtube-150.png")
    _demo(here / "demo", here / "_media")


if __name__ == "__main__":
    main()
