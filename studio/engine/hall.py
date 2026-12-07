"""GRAMMAR A58 (2): the score as an acoustically mastered stereo performance, always (founder ruling 2026-12-06).

The score is note data played on CC0 and CC BY instrument samples. Each instrument (or section) is rendered dry and
mono by the score tools, one stem per player; this module seats every player at a real position on a modelled stage,
in a modelled room, and records them with a real microphone technique. Physics and engineering, not effects:

1. **Seating.** A layout per cue's instrumentation (``LAYOUTS``: an orchestra in American seating, a chamber group in
   an arc, a soloist), a position per player in metres (``x`` across the stage, + to the listener's right; ``d``
   back from the stage's front edge; ``z`` height of the instrument), any of them declared in the score data
   (``seating.players``). The resolved seating is written into the take's manifest (``performance``), so the score
   data records where every player sat.
2. **The room** (``ROOMS``): a shoebox of stated size whose floor, walls and ceiling carry octave-band absorption
   coefficients (125 Hz to 8 kHz). Its reverberation time per band is Sabine's, with air absorption (4mV) in it.
3. **The microphones**: an ORTF pair (two cardioids 17 cm apart, 110 degrees between their axes, aimed at the stage's
   centre), so a player's place is heard through both inter-channel cues a real pair captures: the level difference
   (each cardioid's 0.5 + 0.5 cos(angle)) and the time difference (the path to each capsule, at 343.2 m/s).
4. **Early reflections**: the image-source method for a rectangular room (Allen and Berkley 1979), every image whose
   path is within the room's mixing time (sqrt(V) ms, Polack) of the direct sound, each with its surfaces' pressure
   reflection factors sqrt(1 - alpha(f)), spherical spreading 1/r, its capsules' directivity at its own angle of
   arrival, and air absorption over its whole path (ISO 9613-1, 20 C, 50% RH). Built in the frequency domain, so
   every delay is exact, not rounded to a sample.
5. **The late tail**: a feedback delay network (Jot and Chaigne 1991): 16 delay lines of mutually prime lengths around
   the room's mean free path, a 16 x 16 Hadamard feedback matrix (lossless, maximally diffusing), and in each line a
   3-tap linear-phase absorption filter whose gain per pass gives the room's own reverberation time at 500 Hz and
   4 kHz. Two orthogonal output taps give two uncorrelated tails, then mixed per frequency to the diffuse-field
   coherence of the ORTF pair itself ((3 + cos 110 deg) / 4 for two coincident cardioids, times sinc(k d) for the
   17 cm spacing), so the tail is as wide as that pair would hear it in that room and no wider. Its level is
   Sabine's diffuse energy for the room (4 pi c / V per second, decaying at its RT60, times 1/3 for a cardioid's
   random-energy efficiency), crossfaded in at the mixing time. ``tail: {kind: ir, ...}`` instead convolves a stereo
   hall impulse response, pinned by sha256 with a licence on the allowlist (CC0, CC BY, MIT).
6. **Mastering**: one linked gain and a linear-phase 20 Hz high-pass identical on both channels. No compression, no
   width processing, nothing that collapses in mono; the engine's own master limiter catches peaks (A15).
7. **The room tone**: a real recording, centred and decorrelated (stereo.decorrelate), at -72 dBFS RMS or under in
   each channel, never looped (a recording shorter than the take is refused).

``python -m studio.engine.hall perform --stems <dir> --seating <json> --out <take.wav>`` renders a take from dry stems;
``python -m studio.engine.hall check <wav> [--spans score.spans.json] [--rests score.rests.json]`` runs the stereo lints
(A58 (3)) on a score WAV before it reaches a film. Pure numpy."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path

import numpy as np

from studio.engine import stereo as ST

RATE = ST.RATE
C_SOUND = 343.2                    # m/s in air at 20 C: 331.3 * sqrt(1 + 20 / 273.15)
BANDS = (125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0)
TEMP_C, HUMIDITY = 20.0, 50.0      # ISO 9613-1 air absorption at these
HOUSE_MODEL = "hall-1"             # the spatial model's version, recorded in every performance

# Octave-band absorption coefficients (125 Hz to 8 kHz), the usual textbook values for these surfaces
# (Beranek, Concert Halls and Opera Houses; Kuttruff, Room Acoustics)
SURFACES = {
    "seats_upholstered": (0.49, 0.66, 0.80, 0.88, 0.82, 0.70, 0.65),   # an empty hall's upholstered seating
    "seats_light": (0.36, 0.47, 0.57, 0.62, 0.62, 0.60, 0.58),         # a recital room's lighter seating
    "plaster_masonry": (0.12, 0.10, 0.08, 0.07, 0.06, 0.06, 0.06),
    "wood_panel": (0.20, 0.14, 0.10, 0.08, 0.08, 0.08, 0.08),
    "plaster_ceiling": (0.14, 0.10, 0.06, 0.05, 0.04, 0.04, 0.04),
    "wood_floor": (0.15, 0.11, 0.10, 0.07, 0.06, 0.07, 0.07),
}

# A room: width (x), length (y) and height (z) in m; the surfaces; where the stage's front edge is (y, from the back
# wall of the audience end) and how deep the stage is. The stage is at the room's far end (y up to L).
ROOMS = {
    "hall": {"dims": (24.0, 36.0, 13.0), "floor": "seats_upholstered", "walls": "plaster_masonry",
             "ceiling": "plaster_ceiling", "stage_depth": 12.0,
             "what": "a mid-size shoebox concert hall, 24 x 36 x 13 m (11,232 m3), RT60 about 1.9 s at 1 kHz"},
    "chamber": {"dims": (14.0, 22.0, 8.0), "floor": "seats_light", "walls": "wood_panel",
                "ceiling": "plaster_ceiling", "stage_depth": 7.0,
                "what": "a recital room, 14 x 22 x 8 m (2,464 m3), RT60 about 1.5 s at 1 kHz"},
}

# The pair: ORTF (two cardioids, 17 cm apart, 110 degrees). Where it stands: centred, ``back`` m in front of the
# stage's front edge, ``h`` m high, aimed at a point on the stage.
ORTF = {"spacing_m": 0.17, "angle_deg": 110.0, "pattern": "cardioid"}
MIC_PLACE = {"orchestra": {"back": 3.0, "h": 3.6, "aim": (0.0, 5.0, 1.4)},
             "chamber": {"back": 1.6, "h": 2.4, "aim": (0.0, 2.5, 1.2)},
             "solo": {"back": 1.2, "h": 2.0, "aim": (0.0, 1.5, 1.1)}}

# Seating (x across, + right as the listener faces the stage; d back from the stage's front edge; z height), m
LAYOUTS = {
    "orchestra": {
        "violins_1": (-5.0, 2.0, 1.2), "violins_2": (-2.0, 3.6, 1.2), "violas": (2.0, 3.6, 1.2),
        "cellos": (4.5, 2.4, 1.0), "basses": (6.5, 5.0, 1.3), "harp": (-6.5, 5.5, 1.3), "piano": (-4.0, 6.5, 1.1),
        "flute": (-1.5, 6.0, 1.6), "oboe": (1.5, 6.0, 1.6), "clarinet": (-1.5, 7.5, 1.9), "bassoon": (1.5, 7.5, 1.9),
        "horn": (-3.5, 9.0, 2.2), "trumpet": (1.0, 9.5, 2.2), "trombone": (3.0, 9.5, 2.2), "tuba": (5.0, 9.5, 2.2),
        "timpani": (-1.0, 10.5, 2.4), "percussion": (1.5, 10.5, 2.4), "vibes": (3.0, 10.0, 2.4),
        "harmonium": (-5.0, 8.0, 1.6), "tanpura": (0.6, 1.5, 0.9), "voice": (0.0, 1.0, 1.6),
    },
    "chamber": {
        "violins_1": (-2.0, 1.4, 1.2), "violins_2": (-0.8, 2.5, 1.2), "violas": (0.8, 2.5, 1.2),
        "cellos": (2.0, 1.4, 1.0), "basses": (2.8, 3.2, 1.3), "piano": (-1.6, 3.8, 1.1), "harp": (-2.7, 3.2, 1.2),
        "flute": (-0.6, 3.5, 1.5), "oboe": (0.2, 3.9, 1.5), "clarinet": (0.9, 3.6, 1.5), "bassoon": (1.6, 3.9, 1.4),
        "horn": (2.4, 4.4, 1.5), "trumpet": (-2.2, 4.6, 1.6), "trombone": (-1.2, 4.9, 1.6), "tuba": (0.6, 5.0, 1.5),
        "timpani": (-0.4, 5.2, 1.3), "percussion": (0.6, 5.3, 1.3), "vibes": (1.9, 4.6, 1.2),
        "harmonium": (-1.0, 2.0, 1.0), "tanpura": (0.0, 2.2, 0.9), "voice": (0.0, 1.2, 1.6),
    },
    "solo": {},                     # everyone at the centre, SOLO_AT
}
SOLO_AT = (0.0, 1.5, 1.2)
# A player's id or name read as a section: suffixes of articulation dropped, plurals and synonyms folded
ALIASES = {"violin": "violins_1", "violins": "violins_1", "violin1": "violins_1", "violin_1": "violins_1",
           "violins1": "violins_1", "violin2": "violins_2", "violin_2": "violins_2", "violins2": "violins_2",
           "viola": "violas", "cello": "cellos", "bass": "basses", "contrabass": "basses", "double_bass": "basses",
           "flutes": "flute", "oboes": "oboe", "clarinets": "clarinet", "bassoons": "bassoon", "horns": "horn",
           "french_horn": "horn", "trumpets": "trumpet", "trombones": "trombone", "timps": "timpani",
           "vibraphone": "vibes", "glockenspiel": "percussion", "celesta": "piano", "upright_piano": "piano",
           "pianos": "piano", "organ": "harmonium", "drone": "tanpura", "tambura": "tanpura", "voices": "voice"}
ARTICULATION = re.compile(r"(_(pizz|pizzicato|arco|bowed|trem|tremolo|sus|sustain|stacc|staccato|legato|harm|"
                          r"harmonics|mute|muted|solo|ens|ensemble|lo|hi|low|high|soft|loud|pp|p|mp|mf|f|ff|\d+))+$")

TAIL_LINES = 16
TAIL_SKIP_S = 0.12                  # the FDN's own build-up, dropped: the tail enters already dense
XFADE_S = 0.010                     # early reflections hand over to the tail over this
LEAD_GUARD = 64                     # samples kept before the first direct sound (its exact delay rings a little)
IR_LICENCES = ("CC0", "CC0-1.0", "CC BY", "CC BY 3.0", "CC BY 4.0", "CC-BY-3.0", "CC-BY-4.0", "MIT")
ROOM_TONE_MAX_DBFS = -72.0          # the score-clean rule (founder: "score must be clean")
HP_HZ, HP_TAPS = 20.0, 8191         # the mastering bus's subsonic high-pass, linear phase


class HallError(ValueError):
    """A performance that cannot be rendered as declared (a player with no seat, a pin that does not match)."""


# --------------------------------------------------------------------------
# Air and room
# --------------------------------------------------------------------------

def air_db_per_m(f, temp_c: float = TEMP_C, rh: float = HUMIDITY) -> np.ndarray:
    """ISO 9613-1 (1993) pure-tone atmospheric absorption, dB per metre, at ``f`` Hz, sea-level pressure."""
    f = np.asarray(f, np.float64)
    T, T0, T01 = temp_c + 273.15, 293.15, 273.16
    psat = 10 ** (-6.8346 * (T01 / T) ** 1.261 + 4.6151)
    h = rh * psat                                       # molar concentration of water vapour, %, at pa = pr
    fro = 24.0 + 4.04e4 * h * (0.02 + h) / (0.391 + h)
    frn = (T / T0) ** -0.5 * (9.0 + 280.0 * h * math.exp(-4.170 * ((T / T0) ** (-1 / 3) - 1)))
    return 8.686 * f ** 2 * (1.84e-11 * (T / T0) ** 0.5 + (T / T0) ** -2.5 * (
        0.01275 * math.exp(-2239.1 / T) / (fro + f ** 2 / fro) + 0.1068 * math.exp(-3352.0 / T) / (frn + f ** 2 / frn)))


def _band_interp(values, f) -> np.ndarray:
    """Octave-band values at frequencies f, interpolated on log frequency, flat beyond the end bands."""
    f = np.maximum(np.asarray(f, np.float64), 1.0)
    return np.interp(np.log2(f), np.log2(BANDS), np.asarray(values, np.float64))


def room_spec(room: str | dict) -> dict:
    r = ROOMS.get(room) if isinstance(room, str) else room
    if not r:
        raise HallError(f"unknown room {room!r} (rooms: {', '.join(ROOMS)})")
    return dict(r, name=room if isinstance(room, str) else r.get("name", "declared"))


def acoustics(room: str | dict) -> dict:
    """The room's volume, surface, mean free path, Sabine RT60 per band (air included), mixing time and critical
    distance at 1 kHz."""
    r = room_spec(room)
    W, L, H = r["dims"]
    V = W * L * H
    areas = {"floor": W * L, "ceiling": W * L, "walls": 2 * (W * H + L * H)}
    S = sum(areas.values())
    rt = []
    for k, f in enumerate(BANDS):
        A = sum(areas[s] * SURFACES[r[s]][k] for s in areas)
        m = air_db_per_m(f) / (10 * math.log10(math.e))        # intensity attenuation, nepers per m
        rt.append(0.161 * V / (A + 4 * m * V))
    t_mix = min(0.12, max(0.04, math.sqrt(V) / 1000.0))
    A1k = 0.161 * V / rt[3]
    return {"volume_m3": round(V, 1), "surface_m2": round(S, 1), "mean_free_path_m": round(4 * V / S, 3),
            "rt60_s": {f"{int(f)}": round(x, 3) for f, x in zip(BANDS, rt)}, "rt60": rt, "mixing_time_s": round(t_mix, 4),
            "critical_distance_m": round(math.sqrt(A1k / (16 * math.pi)), 3)}


# --------------------------------------------------------------------------
# Seating and microphones
# --------------------------------------------------------------------------

def section_of(name: str) -> str:
    """A player's id as a section of LAYOUTS: lowercased, articulation suffixes dropped, synonyms folded."""
    k = re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_")
    for _ in range(3):
        k2 = ARTICULATION.sub("", k)
        if k2 == k:
            break
        k = k2
    return ALIASES.get(k, k)


def auto_layout(players) -> str:
    """The layout a cue's instrumentation asks for: one player a soloist, up to eight a chamber group, more an
    orchestra."""
    n = len(list(players))
    return "solo" if n <= 1 else "chamber" if n <= 8 else "orchestra"


def resolve_seating(players, seating: dict | None = None) -> dict:
    """Every player's seat: declared in ``seating.players`` ({x, d, z}), else its section's place in the layout
    (``seating.layout``, or auto_layout). A player with no declared seat whose section the layout does not know is
    refused: the engine never guesses where an unknown instrument sits. Returns the resolved seating, as recorded in
    the take's manifest."""
    seating = dict(seating or {})
    players = list(players)
    layout = seating.get("layout") or auto_layout(players)
    if layout not in LAYOUTS:
        raise HallError(f"unknown layout {layout!r} (layouts: {', '.join(LAYOUTS)})")
    room = seating.get("room") or ("hall" if layout == "orchestra" else "chamber")
    declared = seating.get("players") or {}
    out, unknown = {}, []
    for p in players:
        d = declared.get(p)
        if d is not None:
            try:
                x, dd, z = float(d["x"]), float(d["d"]), float(d.get("z", 1.2))
            except (KeyError, TypeError, ValueError):
                raise HallError(f"seating.players.{p}: a seat is {{x, d, z}} in metres") from None
            out[p] = {"x": x, "d": dd, "z": z, "from": "declared"}
            continue
        sec = section_of(p)
        if layout == "solo":
            x, dd, z = SOLO_AT
        elif sec in LAYOUTS[layout]:
            x, dd, z = LAYOUTS[layout][sec]
        else:
            unknown.append(f"{p} (read as {sec})")
            continue
        out[p] = {"x": x, "d": dd, "z": z, "from": f"{layout}:{sec}" if layout != "solo" else "solo"}
    if unknown:
        raise HallError(f"no seat for {', '.join(unknown)} in the {layout} layout: declare it in seating.players "
                        "as {x, d, z} in metres")
    # players of one section seated at one place are spread a little across it, as real desks are (0.6 m apart)
    by_seat: dict = {}
    for p, s in out.items():
        if s["from"] != "declared":
            by_seat.setdefault((s["x"], s["d"]), []).append(p)
    for group in by_seat.values():
        if len(group) > 1 and layout != "solo":
            for i, p in enumerate(sorted(group)):
                out[p]["x"] = round(out[p]["x"] + (i - (len(group) - 1) / 2) * 0.6, 3)
    return {"layout": layout, "room": room, "mic": "ortf", "players": out}


def _room_xyz(room: dict, seat: dict) -> np.ndarray:
    W, L, H = room["dims"]
    front = L - room["stage_depth"]
    x, d, z = seat["x"], seat["d"], seat["z"]
    p = np.array([W / 2 + x, front + d, z])
    if not (0.2 <= p[0] <= W - 0.2 and front <= p[1] <= L - 0.2 and 0.2 <= p[2] <= H - 0.2):
        raise HallError(f"a seat at x {x}, d {d}, z {z} is off the stage of the {room.get('name')} "
                        f"({W:g} m wide, stage {room['stage_depth']:g} m deep, {H:g} m high)")
    return p


def mic_pair(room: dict, layout: str) -> dict:
    """The ORTF pair in room coordinates: its centre, each capsule's position and unit axis (L first)."""
    W, L, H = room["dims"]
    front = L - room["stage_depth"]
    place = MIC_PLACE.get(layout, MIC_PLACE["chamber"])
    c = np.array([W / 2, front - place["back"], place["h"]])
    ax, ad, az = place["aim"]
    aim = np.array([W / 2 + ax, front + ad, az]) - c
    aim /= np.linalg.norm(aim)
    half = math.radians(ORTF["angle_deg"] / 2)
    caps = []
    for sgn in (-1.0, 1.0):                                  # L is toward -x (the listener's left)
        a = sgn * half
        # rotate the aim about z by a (positive a turns toward +x when facing +y)
        rot = np.array([[math.cos(a), math.sin(a), 0.0], [-math.sin(a), math.cos(a), 0.0], [0.0, 0.0, 1.0]])
        axis = rot @ aim
        caps.append({"pos": c + np.array([sgn * ORTF["spacing_m"] / 2, 0.0, 0.0]), "axis": axis / np.linalg.norm(axis)})
    return {"centre": c, "caps": caps, "place": place}


def cardioid(cos_theta) -> np.ndarray:
    return 0.5 + 0.5 * np.asarray(cos_theta, np.float64)


# --------------------------------------------------------------------------
# Early reflections: the image-source method
# --------------------------------------------------------------------------

def images(room: dict, src: np.ndarray, max_dist: float) -> list[dict]:
    """Every image of ``src`` in the shoebox whose distance to the room's point nearest the pair could fall within
    ``max_dist`` m: its position and how many times it met each surface (Allen and Berkley 1979)."""
    W, L, H = room["dims"]
    dims = (W, L, H)
    out = []
    ranges = [range(-int(math.ceil(max_dist / (2 * D))) - 1, int(math.ceil(max_dist / (2 * D))) + 2) for D in dims]
    for nx in ranges[0]:
        for ny in ranges[1]:
            for nz in ranges[2]:
                for qx in (0, 1):
                    for qy in (0, 1):
                        for qz in (0, 1):
                            pos, hits = [], {}
                            for ax, (n, q, D) in enumerate(zip((nx, ny, nz), (qx, qy, qz), dims)):
                                pos.append((1 - 2 * q) * src[ax] + 2 * n * D)
                                hits[ax] = (abs(n - q), abs(n))      # reflections off the wall at 0 and at D
                            out.append({"pos": np.array(pos), "hits": hits, "order": sum(a + b for a, b in hits.values())})
    return out


def reflection_factors(room: dict, f: np.ndarray) -> dict:
    """Each surface's pressure reflection factor sqrt(1 - alpha(f)) on the frequency grid f."""
    return {s: np.sqrt(1 - _band_interp(SURFACES[room[s]], f)) for s in ("walls", "floor", "ceiling")}


def _reflection(beta: dict, hits: dict) -> np.ndarray:
    """The product of the pressure reflection factors of every surface an image met (the floor is z = 0)."""
    k_walls = hits[0][0] + hits[0][1] + hits[1][0] + hits[1][1]
    return beta["walls"] ** k_walls * beta["floor"] ** hits[2][0] * beta["ceiling"] ** hits[2][1]


def early_ir(room: str | dict, seat: dict, layout: str, *, rate: int = RATE, t_mix: float | None = None) -> tuple[np.ndarray, dict]:
    """One player's direct sound and early reflections at the ORTF pair, as an (n, 2) impulse response in which
    sample 0 is the moment the note is played (a unit source: amplitude 1 at 1 m). Every path within the mixing time
    of the direct sound (to the nearer capsule) is summed in the frequency domain with its exact delay; the result is
    windowed off over XFADE_S at the mixing time, where the tail takes over. Returns it and the paths' record."""
    r = room_spec(room)
    ac = acoustics(r)
    t_mix = ac["mixing_time_s"] if t_mix is None else t_mix
    src = _room_xyz(r, seat)
    pair = mic_pair(r, layout)
    d0 = min(float(np.linalg.norm(src - cap["pos"])) for cap in pair["caps"])
    t_end = d0 / C_SOUND + t_mix + XFADE_S
    imgs = [im for im in images(r, src, C_SOUND * t_end + 1.0)
            if float(np.linalg.norm(im["pos"] - pair["centre"])) <= C_SOUND * t_end + 0.2]
    n = int(math.ceil(t_end * rate)) + 64
    nfft = 1 << int(math.ceil(math.log2(2 * n)))
    f = np.fft.rfftfreq(nfft, 1.0 / rate)
    air = air_db_per_m(f)
    beta = reflection_factors(r, f)
    spec = np.zeros((2, len(f)), np.complex128)
    paths = []
    for im in imgs:
        refl = _reflection(beta, im["hits"])
        rec = {"order": im["order"], "pos": [round(float(v), 3) for v in im["pos"]], "caps": []}
        for k, cap in enumerate(pair["caps"]):
            v = im["pos"] - cap["pos"]
            dist = float(np.linalg.norm(v))
            tau = dist / C_SOUND
            if tau > t_end:
                continue
            cos_t = float(np.dot(v / dist, cap["axis"])) if dist > 0 else 1.0       # the arrival against the axis
            g = cardioid(cos_t) / max(dist, 0.05)
            spec[k] += g * refl * 10 ** (-air * dist / 20) * np.exp(-2j * np.pi * f * tau)
            rec["caps"].append({"tau_s": round(tau, 6), "dist_m": round(dist, 4), "directivity": round(float(cardioid(cos_t)), 4)})
        if rec["caps"]:
            paths.append(rec)
    h = np.fft.irfft(spec, nfft, axis=1)[:, :n].T
    # the window: whole until the mixing time after the direct sound, a half-cosine off over XFADE_S
    t = np.arange(n) / rate
    a0 = d0 / C_SOUND + t_mix - XFADE_S / 2
    w = np.clip((t - a0) / XFADE_S, 0.0, 1.0)
    h *= (0.5 + 0.5 * np.cos(np.pi * w))[:, None]
    direct = sorted(paths, key=lambda p: p["order"])[0]
    return h.astype(np.float64), {"paths": len(paths), "max_order": max(p["order"] for p in paths), "direct": direct,
                                  "first_order": [p for p in paths if p["order"] == 1], "t_mix_s": t_mix,
                                  "src": [round(float(v), 3) for v in src]}


def placement(room: str | dict, seat: dict, layout: str) -> dict:
    """A seat as the pair hears its direct sound: azimuth (degrees, + right), distance, and the inter-channel level
    and time differences (ILD in dB, + when L is louder; ITD in microseconds, + when R arrives later)."""
    r = room_spec(room)
    src = _room_xyz(r, seat)
    pair = mic_pair(r, layout)
    g, tau = [], []
    for cap in pair["caps"]:
        v = src - cap["pos"]
        dist = float(np.linalg.norm(v))
        g.append(cardioid(float(np.dot(v / dist, cap["axis"]))) / dist)
        tau.append(dist / C_SOUND)
    v = src - pair["centre"]
    az = math.degrees(math.atan2(v[0], v[1]))
    return {"azimuth_deg": round(az, 2), "distance_m": round(float(np.linalg.norm(v)), 3),
            "ild_db": round(20 * math.log10(g[0] / g[1]), 3), "itd_us": round((tau[1] - tau[0]) * 1e6, 2)}


# --------------------------------------------------------------------------
# The late tail: a feedback delay network, or a pinned impulse response
# --------------------------------------------------------------------------

def hadamard(n: int) -> np.ndarray:
    h = np.ones((1, 1))
    while h.shape[0] < n:
        h = np.block([[h, h], [h, -h]])
    return h


def _primes_near(targets) -> list[int]:
    def is_prime(k):
        if k < 2:
            return False
        for p in range(2, int(k ** 0.5) + 1):
            if k % p == 0:
                return False
        return True
    out = []
    for t in targets:
        k = int(round(t))
        while not is_prime(k) or k in out:
            k += 1
        out.append(k)
    return out


def fdn_delays(room: str | dict, rate: int = RATE) -> list[int]:
    """TAIL_LINES mutually prime delay lengths (samples) spread geometrically over 0.6 to 1.6 mean free paths."""
    mfp = acoustics(room)["mean_free_path_m"] / C_SOUND * rate
    return _primes_near(mfp * 0.6 * (1.6 / 0.6) ** (np.arange(TAIL_LINES) / (TAIL_LINES - 1)))


def _absorption_fir(m: int, rt_lo: float, rt_hi: float, rate: int, f_lo: float = 500.0, f_hi: float = 4000.0):
    """The 3-tap linear-phase filter [c, d, c] (one sample of delay) whose gain per pass through a line of m samples
    is the RT60's at f_lo and f_hi: H(w) = d + 2c cos(w)."""
    g1 = 10 ** (-3.0 * m / (rate * rt_lo))
    g2 = 10 ** (-3.0 * m / (rate * rt_hi))
    w1, w2 = 2 * math.pi * f_lo / rate, 2 * math.pi * f_hi / rate
    c = (g1 - g2) / (2 * (math.cos(w1) - math.cos(w2)))
    d = g1 - 2 * c * math.cos(w1)
    if d + 2 * c >= 0.9999:                                   # never a gain of 1 or more at DC
        s = 0.9999 / (d + 2 * c)
        c, d = c * s, d * s
    return c, d


def fdn_tail(room: str | dict, seconds: float, *, rate: int = RATE) -> np.ndarray:
    """The FDN's impulse response, two orthogonal outputs (n, 2), uncorrelated with one another, from the moment of
    the impulse (block processing: no line is shorter than a block, so each block's outputs are already written)."""
    ac = acoustics(room)
    rt_lo = float(np.interp(math.log2(500), np.log2(BANDS), ac["rt60"]))
    rt_hi = float(np.interp(math.log2(4000), np.log2(BANDS), ac["rt60"]))
    m = fdn_delays(room, rate)
    k = len(m)
    A = hadamard(k) / math.sqrt(k)
    H = hadamard(k)
    b = H[0] / math.sqrt(k)
    o = np.stack([H[1], H[2]]) / math.sqrt(k)
    taps = [_absorption_fir(mi, rt_lo, rt_hi, rate) for mi in m]
    cc = np.array([t[0] for t in taps])[:, None]
    dd = np.array([t[1] for t in taps])[:, None]
    n = int(round(seconds * rate))
    T = n + 2
    y = np.zeros((k, T + 2))                 # delay-line outputs, two samples of history in front
    s = np.zeros((k, T))                     # what enters each line
    s[:, 0] = b
    eff = np.array(m) - 1                    # the filter's one sample of delay is taken from the line
    B = int(eff.min())
    for t0 in range(0, T, B):
        t1 = min(T, t0 + B)
        for i in range(k):
            a, bb = t0 - eff[i], t1 - eff[i]
            if bb <= 0:
                continue
            lo = max(a, 0)
            y[i, 2 + lo + eff[i]: 2 + bb + eff[i]] = s[i, lo:bb]
        yy = y[:, t0: t1 + 2]                                # y[t-2 .. t] around the block
        f = cc * yy[:, 2:] + dd * yy[:, 1:-1] + cc * yy[:, :-2]
        s[:, t0:t1] += A @ f
    out = (o @ y[:, 2: 2 + n]).T
    return out


def ortf_coherence(f: np.ndarray) -> np.ndarray:
    """The diffuse-field coherence of the ORTF pair: two coincident cardioids at 110 degrees ((3 + cos a) / 4 for
    0.5 + 0.5 cos patterns), times sinc(k d) for the 17 cm spacing (the spaced-omni term; an approximation)."""
    g0 = (3 + math.cos(math.radians(ORTF["angle_deg"]))) / 4
    kd = 2 * math.pi * np.asarray(f, np.float64) * ORTF["spacing_m"] / C_SOUND
    return g0 * np.sinc(kd / math.pi)


def _coherent(ab: np.ndarray, rate: int) -> np.ndarray:
    """Two uncorrelated tails (n, 2) mixed per frequency to the pair's coherence: L = A, R = g A + sqrt(1 - g^2) B."""
    n = len(ab)
    nfft = 1 << int(math.ceil(math.log2(n)))
    A = np.fft.rfft(ab[:, 0], nfft)
    Bf = np.fft.rfft(ab[:, 1], nfft)
    g = ortf_coherence(np.fft.rfftfreq(nfft, 1.0 / rate))
    Rf = g * A + np.sqrt(np.clip(1 - g ** 2, 0, 1)) * Bf
    return np.stack([np.fft.irfft(A, nfft)[:n], np.fft.irfft(Rf, nfft)[:n]], axis=1)


def check_ir_pin(tail: dict, base: Path | None = None) -> Path:
    """A stereo hall IR may only be used pinned: its file's sha256 as declared, a licence on IR_LICENCES, its source
    and url named, two channels. Returns the file; raises HallError naming what is wrong."""
    problems = []
    for k in ("file", "sha256", "licence", "source", "url"):
        if not tail.get(k):
            problems.append(f"tail.{k} is missing")
    lic = str(tail.get("licence") or "")
    if lic and lic not in IR_LICENCES:
        problems.append(f"tail.licence {lic!r} is not on the allowlist ({', '.join(IR_LICENCES)})")
    if problems:
        raise HallError("the hall IR is not pinned: " + "; ".join(problems))
    p = Path(tail["file"])
    if not p.is_absolute() and base is not None:
        p = Path(base) / p
    if not p.is_file():
        raise HallError(f"the hall IR {p} is not on this machine")
    got = hashlib.sha256(p.read_bytes()).hexdigest()
    if got != tail["sha256"]:
        raise HallError(f"the hall IR {p} hashes to {got}, not the pinned {tail['sha256']}")
    import soundfile as sf
    if sf.info(str(p)).channels != 2:
        raise HallError(f"the hall IR {p} is not stereo: a hall's tail is two channels")
    return p


def tail_ir(room: str | dict, layout: str, *, tail: dict | None = None, base: Path | None = None,
            rate: int = RATE) -> tuple[np.ndarray, dict]:
    """The late tail as an (n, 2) impulse response from the moment of the note, starting at the mixing time after
    the room's typical direct sound (crossfaded in over XFADE_S), at Sabine's diffuse level for the room: the energy
    per second 4 pi c / V at time t, times exp(-13.8155 t / RT60(1 kHz)), times 1/3 (a cardioid's random-energy
    efficiency). From the FDN, or from a pinned stereo IR (``tail: {kind: ir, file, sha256, licence, source, url}``)."""
    r = room_spec(room)
    ac = acoustics(r)
    pair = mic_pair(r, layout)
    W, L, H = r["dims"]
    stage = np.array([W / 2, L - r["stage_depth"] + MIC_PLACE.get(layout, MIC_PLACE["chamber"])["aim"][1], 1.2])
    t0 = float(np.linalg.norm(stage - pair["centre"])) / C_SOUND + ac["mixing_time_s"] - XFADE_S / 2
    rt_max = max(ac["rt60"])
    secs = min(6.0, 1.2 * rt_max)
    rec = {"kind": "fdn", "lines": TAIL_LINES, "delays": fdn_delays(r, rate), "matrix": "Hadamard 16 / 4",
           "absorption": "3-tap linear-phase FIR per line, RT60 matched at 500 Hz and 4 kHz",
           "coherence": "ORTF diffuse-field: (3 + cos 110 deg) / 4 x sinc(k d), d = 0.17 m"}
    if tail and tail.get("kind") == "ir":
        p = check_ir_pin(tail, base)
        import soundfile as sf
        x, sr = sf.read(str(p), dtype="float64", always_2d=True)
        x = np.stack([ST._resample(x[:, 0], sr, rate), ST._resample(x[:, 1], sr, rate)], axis=1).astype(np.float64)
        on = int(np.flatnonzero(np.abs(x).max(axis=1) >= 0.1 * np.abs(x).max())[0])
        x = x[on + int(ac["mixing_time_s"] * rate):]                 # its own early part is the image model's
        body = x[: int(secs * rate)]
        rec = {"kind": "ir", "file": str(p), "sha256": tail["sha256"], "licence": tail["licence"],
               "source": tail["source"], "url": tail["url"]}
    else:
        body = _coherent(fdn_tail(r, secs + TAIL_SKIP_S, rate=rate)[int(TAIL_SKIP_S * rate):], rate)
    # level: Sabine's diffuse energy over the first 50 ms after t0, the window the scale is read on
    tau_e = ac["rt60"][3] / 13.8155
    w = int(0.05 * rate)
    t = t0 + np.arange(w) / rate
    target = (4 * math.pi * C_SOUND / ac["volume_m3"]) / rate * np.exp(-t / tau_e).sum() / 3.0
    have = float(np.mean(np.sum(body[:w] ** 2, axis=0)))
    body = body * math.sqrt(target / have) if have > 0 else body
    fade = np.clip((np.arange(len(body)) + 0.5) / (XFADE_S * rate), 0, 1)
    body = body * (0.5 - 0.5 * np.cos(np.pi * fade))[:, None]
    start = int(round(t0 * rate))
    out = np.zeros((start + len(body), 2))
    out[start:] = body
    rec.update(start_s=round(t0, 4), seconds=round(len(body) / rate, 3))
    return out, rec


# --------------------------------------------------------------------------
# The performance
# --------------------------------------------------------------------------

def _conv2(x: np.ndarray, h2: np.ndarray) -> np.ndarray:
    """A mono signal through a two-channel IR, (n, 2), as long as x plus the IR's tail."""
    n = len(x) + len(h2) - 1
    out = np.zeros((n, 2), np.float32)
    for c in range(2):
        y = ST.fft_convolve(np.pad(np.asarray(x, np.float64), (0, len(h2) - 1)), h2[:, c])
        out[:, c] = y
    return out


def perform(stems: dict, seating: dict | None = None, *, tail: dict | None = None, base: Path | None = None,
            rate: int = RATE) -> tuple[np.ndarray, dict]:
    """The performance: every player's dry stem (mono, the same clock) at its seat in the room, heard by the ORTF
    pair: its own direct sound and early reflections, plus the room's shared tail on the sum of what was played.
    The common delay to the nearest player is removed, so the score keeps the note data's clock to within the
    players' depth. Returns the stereo take (as long as the longest stem; the tail past it is the room's own ring,
    kept up to its length) and the performance record for the take's manifest."""
    if not stems:
        raise HallError("no stems to perform")
    st = resolve_seating(stems.keys(), seating)
    r = room_spec(st["room"])
    ac = acoustics(r)
    lay = st["layout"]
    early, placed = {}, {}
    for p, seat in st["players"].items():
        h, info = early_ir(r, seat, lay, rate=rate)
        early[p] = h
        placed[p] = dict(placement(r, seat, lay), paths=info["paths"], max_order=info["max_order"],
                         direct_s=info["direct"]["caps"][0]["tau_s"], _caps=info["direct"]["caps"])
    # the common delay: to the nearest player's direct sound, less LEAD_GUARD samples for the exact delay's ringing
    lead = max(0, int(math.floor(min(min(c["tau_s"] for c in placed[p]["_caps"]) for p in placed) * rate)) - LEAD_GUARD)
    for p in placed:
        placed[p].pop("_caps")
    tail_h, tail_rec = tail_ir(r, lay, tail=tail, base=base, rate=rate)
    n = max(len(np.asarray(x)) for x in stems.values())
    total = np.zeros((n + max(len(tail_h), max(len(h) for h in early.values())), 2), np.float32)
    dry = np.zeros(n, np.float32)
    for p, x in stems.items():
        x = np.asarray(x, np.float64)
        y = _conv2(x, early[p])
        total[: len(y)] += y
        dry[: len(x)] += x
    y = _conv2(dry, tail_h)
    total[: len(y)] += y
    total = total[lead:]
    keep = n + int(round(min(6.0, 1.2 * max(ac["rt60"])) * rate))
    out = total[:keep].astype(np.float32)
    record = {"model": HOUSE_MODEL, "layout": lay, "room": {"name": st["room"], "dims_m": list(r["dims"]),
              "floor": r["floor"], "walls": r["walls"], "ceiling": r["ceiling"], "what": r.get("what"),
              **{k: v for k, v in ac.items() if k != "rt60"}},
              "mic": dict(ORTF, place={k: (list(v) if isinstance(v, tuple) else v) for k, v in mic_pair(r, lay)["place"].items()}),
              "air": {"standard": "ISO 9613-1", "temp_c": TEMP_C, "rh_pct": HUMIDITY},
              "players": {p: dict(st["players"][p], **placed[p]) for p in st["players"]},
              "tail": tail_rec, "lead_removed_s": round(lead / rate, 4), "rate": rate}
    return out, record


def master(st: np.ndarray, gain_db: float = 0.0, *, rate: int = RATE) -> np.ndarray:
    """The mastering bus: a linear-phase subsonic high-pass (HP_HZ) and one gain, identical on both channels. Nothing
    else: no compression, no width."""
    hp = ST.highpass_fir(HP_HZ, HP_TAPS, rate)
    lag = (HP_TAPS - 1) // 2
    out = np.empty_like(np.asarray(st, np.float32))
    for c in range(2):
        y = ST.fft_convolve(np.pad(np.asarray(st[:, c], np.float64), (0, lag)), hp)
        out[:, c] = y[lag:] * 10 ** (gain_db / 20)
    return out


def room_tone(recording: np.ndarray, n: int, *, dbfs: float = ROOM_TONE_MAX_DBFS) -> np.ndarray:
    """A real room-tone recording (mono) under a take of n samples, centred and decorrelated, each channel at dbfs
    RMS. Never looped: a recording shorter than the take is refused."""
    x = np.asarray(recording, np.float64)
    if len(x) < n:
        raise HallError(f"the room tone is {len(x) / RATE:.1f} s and the take {n / RATE:.1f} s: a room tone is never "
                        "looped (no loops); record or choose a longer one")
    x = x[:n]
    st = ST.from_ms(x, ST.decorrelate(x))
    rms = math.sqrt(float(np.mean(np.asarray(st, np.float64) ** 2, axis=0).max()))
    return (st * (10 ** (dbfs / 20) / rms if rms > 0 else 0.0)).astype(np.float32)


# --------------------------------------------------------------------------
# The stereo lints on a score WAV (offline)
# --------------------------------------------------------------------------

def check(st: np.ndarray, *, spans: list[dict] | None = None, rests: list[dict] | None = None,
          rate: int = RATE) -> dict:
    """A58 (3) on a score: the whole take's correlation (at least 0) and every span's correlation and mono fold
    (at most 3 dB lost); the floor (score-clean): every rest's quietest second at most ROOM_TONE_MAX_DBFS in each
    channel (no rest map: the floor is not judged, and ``floors`` is empty). ``ok`` and the problems."""
    st = np.asarray(st, np.float32)
    if st.ndim != 2 or st.shape[1] != 2:
        return {"ok": False, "problems": ["the score is not stereo: A58 asks for an acoustically mastered stereo "
                                          "performance (python -m studio.engine.hall perform)"]}
    whole = ST.measure(st)
    problems = []
    if whole["judged"] and (whole["correlation"] or 0.0) < ST.CORR_MIN:
        problems.append(f"the take's correlation is {whole['correlation']:+.3f}, under {ST.CORR_MIN:g}")
    secs = [{"id": s["id"], "start_s": float(s["start"] if "start" in s else s["start_s"]),
             "end_s": float(s["end"] if "end" in s else s["end_s"])} for s in (spans or [])] or \
        [{"id": "take", "start_s": 0.0, "end_s": len(st) / rate}]
    rows, bad = ST.sections_ok(st, secs, rate=rate)
    problems += bad
    w = rate
    floors = []
    for rst in rests or []:                         # the floor is judged where the score rests, nowhere else
        a = int(float(rst.get("start", rst.get("start_s", 0.0))) * rate)
        b = min(len(st), int(float(rst.get("end", rst.get("end_s", 0.0))) * rate))
        lv = [max(10 * math.log10(max(float(np.mean(np.asarray(st[i:i + w, c], np.float64) ** 2)), 1e-30))
                  for c in range(2)) for i in range(a, b - w + 1, w // 2)]
        if lv:
            q = min(lv)
            floors.append({"id": rst.get("id"), "floor_dbfs": round(q, 2)})
            if q > ROOM_TONE_MAX_DBFS + 0.5:
                problems.append(f"rest {rst.get('id')}: its quietest second is {q:.1f} dBFS, over "
                                f"{ROOM_TONE_MAX_DBFS:g} (score-clean)")
    return {"ok": not problems, "problems": problems, "whole": whole, "sections": rows, "floors": floors,
            "worst_windows": ST.worst_windows(st)}


def _read_json(p: str | None):
    if not p:
        return None
    d = json.loads(Path(p).read_text(encoding="utf-8"))
    return d.get("spans") or d.get("rests") or d if isinstance(d, dict) else d


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m studio.engine.hall", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("perform", help="render a stereo take from dry per-player stems")
    p.add_argument("--stems", required=True, help="a folder of dry mono WAVs, one per player, named by its id")
    p.add_argument("--seating", help="seating JSON: {layout, room, players: {id: {x, d, z}}, tail}")
    p.add_argument("--out", required=True)
    p.add_argument("--gain-db", type=float, default=0.0, help="the mastering bus's one linked gain")
    p.add_argument("--room-tone", help="a real room-tone recording (mono WAV) to run under the take at -72 dBFS")
    p.add_argument("--report", help="write the performance record (for the take's manifest) here")
    c = sub.add_parser("check", help="the stereo lints (A58 (3)) on a score WAV")
    c.add_argument("wav")
    c.add_argument("--spans")
    c.add_argument("--rests")
    c.add_argument("--json", dest="json_out")
    a = ap.parse_args(argv)
    import soundfile as sf
    if a.cmd == "perform":
        seating = json.loads(Path(a.seating).read_text(encoding="utf-8")) if a.seating else {}
        stems = {}
        for w in sorted(Path(a.stems).glob("*.wav")):
            mid, _, _ = ST.read_ms(w)
            stems[w.stem] = mid
        take, rec = perform(stems, seating, tail=seating.get("tail"), base=Path(a.seating).parent if a.seating else None)
        take = master(take, a.gain_db)
        if a.room_tone:
            tone, _, _ = ST.read_ms(a.room_tone)
            take = take + room_tone(tone, len(take))
            rec["room_tone"] = {"file": str(a.room_tone), "dbfs": ROOM_TONE_MAX_DBFS, "how": "centred, decorrelated"}
        rec["master"] = {"gain_db": a.gain_db, "highpass_hz": HP_HZ, "linked": True}
        sf.write(a.out, take, RATE, subtype="FLOAT")
        if a.report:
            Path(a.report).write_text(json.dumps(rec, indent=2), encoding="utf-8")
        print(json.dumps({k: rec[k] for k in ("model", "layout", "lead_removed_s")} | {"out": a.out}))
        return 0
    x, sr = sf.read(a.wav, dtype="float32", always_2d=True)
    if sr != RATE:
        x = np.stack([ST._resample(x[:, k], sr) for k in range(x.shape[1])], axis=1)
    rep = check(x if x.shape[1] == 2 else x[:, 0], spans=_read_json(a.spans), rests=_read_json(a.rests))
    if a.json_out:
        Path(a.json_out).write_text(json.dumps(rep, indent=2, default=str), encoding="utf-8")
    for prob in rep["problems"]:
        print(f"FAIL {prob}")
    print("ok" if rep["ok"] else f"{len(rep['problems'])} problems")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
