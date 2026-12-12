"""The speaker footer (founder ruling 2026-12-11, relayed by the CoS).

The founder: "for voiceovers the lower third should shrink into a small footer and appear every 15-20 seconds or
appropriate while its playing. Especially on longer ones. Its important for people to not miss it."

A speaker's lower third arrives in full as before (A16, A56: name and role). When it lets go, its name springs down
into a small footer at the bottom left (the name only: A56 keeps who is read by a computer voice in the sources data,
CoS 2026-12-11), which stays while that voice plays. On a voice longer than ``RECUR_AFTER_S`` the full lower third
comes back every 15 to 20 s, on a pause in the words (a line's start, else the word after a punctuation mark), and
shrinks again. Nothing here draws: ``plan`` returns the recurrences (full lower thirds, appended to the plan's own)
and the footer spans; ``motion.footer_frame`` draws a footer; ``unnamed`` is the ``voice-named`` lint's measure.

Pure: no I/O.
"""

from __future__ import annotations

RECUR_EVERY_S = (15.0, 20.0)      # the full lower third comes back this long after the last one started
RECUR_AFTER_S = 20.0              # ... on a voice longer than this
RUN_GAP_S = 3.0                   # one speaker's lines this close, with no other voice between, are one voice
TAIL_S = 0.5                      # the footer stays this long after the voice's last word
MIN_FOOTER_S = 1.0                # a footer span shorter than this is not drawn
UNNAMED_MAX_S = 20.0              # voice-named: no stretch of a named voice longer than this without its name
PUNCT = ".,;:!?—)"


def runs(voices: list[dict], name: str, at: float, reach: float) -> dict | None:
    """The voice a lower third names: ``voices`` [{id, name, start, end}] (every voiced line but the narrator's),
    the lines of ``name`` that play within [at - 1, at + reach], extended forward through that speaker's next lines
    while each starts within RUN_GAP_S of the last and no other voice starts between. {start, end, lines}."""
    vs = [dict(v, name=_key(v["name"])) for v in sorted(voices, key=lambda v: (v["start"], v["id"]))]
    name = _key(name)
    first = next((k for k, v in enumerate(vs) if v["name"] == name and v["end"] > at - 1.0
                  and v["start"] < at + reach), None)
    if first is None:
        return None
    got = [vs[first]]
    for v in vs[first + 1:]:
        if v["name"] != name:
            if v["start"] < got[-1]["end"] + RUN_GAP_S:
                break                     # another voice speaks between: the run ends
            continue
        if v["start"] - got[-1]["end"] > RUN_GAP_S:
            break
        got.append(v)
    return {"start": got[0]["start"], "end": max(v["end"] for v in got), "lines": [v["id"] for v in got]}


def _key(name) -> str:
    return " ".join(str(name or "").split()).lower()


def _busy(t0: float, t1: float, busy: list[tuple[float, float]]) -> bool:
    return any(a < t1 and b > t0 for a, b in busy)


def pause_at(words: list[dict], line_starts: list[float], lo: float, hi: float) -> float:
    """Where in [lo, hi] the full lower third comes back: a line's start, else the first word after a punctuation
    mark, else the word start nearest the window's middle, else the middle."""
    mid = (lo + hi) / 2.0
    ls = [t for t in line_starts if lo <= t <= hi]
    if ls:
        return min(ls, key=lambda t: abs(t - mid))
    after = [words[k + 1]["t"] for k in range(len(words) - 1)
             if str(words[k]["w"]).rstrip()[-1:] in PUNCT and lo <= words[k + 1]["t"] <= hi]
    if after:
        return min(after, key=lambda t: abs(t - mid))
    ws = [w["t"] for w in words if lo <= w["t"] <= hi]
    if ws:
        return min(ws, key=lambda t: abs(t - mid))
    return mid


def plan(lower_thirds: list[dict], voices: list[dict], words: list[dict], *, exit_s: float,
         busy: list[tuple[float, float]] = ()) -> tuple[list[dict], list[dict], list[dict]]:
    """(recurrences, footers, named): for each speaker lower third whose voice runs on past it, the full lower third
    again every RECUR_EVERY_S on a voice longer than RECUR_AFTER_S (never over ``busy``: another lower third or an
    overlay), and the footer between and after them until the voice ends. ``words`` [{w, t, line}] are every voiced
    word in time order. ``named`` lists each voice with what names it, for ``unnamed``."""
    rec, foot, named = [], [], []
    own = [(lt["start"], lt["end"]) for lt in lower_thirds]
    for lt in lower_thirds:
        if lt.get("kind") != "speaker" or not lt.get("lines"):
            continue
        name = lt["lines"][0]
        span = lt["end"] - lt["start"]
        run = runs(voices, name, lt["start"], span)
        if run is None:
            continue
        fulls = [dict(lt)]
        others = [iv for iv in own + list(busy) if iv != (lt["start"], lt["end"])]
        if run["end"] - run["start"] > RECUR_AFTER_S:
            ids = set(run["lines"])
            ws = [w for w in words if w.get("line") in ids]
            starts = [v["start"] for v in voices if v["id"] in ids]
            t = lt["start"]
            k = 0
            while True:
                at = pause_at(ws, starts, t + RECUR_EVERY_S[0], t + RECUR_EVERY_S[1])
                if at + span > run["end"] + 1e-6:
                    break
                if _busy(at, at + span, others):
                    t = at                 # skip this one: the next comes 15 to 20 s on
                    continue
                k += 1
                fulls.append(dict(lt, id=f"{lt['id']}~{k}", start=round(at, 4), end=round(at + span, 4),
                                  recur_of=lt["id"]))
                t = at
        rec += fulls[1:]
        segs = []
        for j, full in enumerate(fulls):
            a = full["end"] - exit_s
            b = fulls[j + 1]["start"] if j + 1 < len(fulls) else run["end"] + TAIL_S
            for x0, x1 in _free(a, b, others):
                if x1 - x0 >= MIN_FOOTER_S:
                    segs.append((x0, x1, abs(x0 - a) < 1e-9))
        for n, (x0, x1, shrink) in enumerate(segs):
            foot.append({"id": f"{lt['id']}.footer{n + 1}", "of": lt["id"], "name": name, "start": round(x0, 4),
                         "end": round(x1, 4), "shrink": shrink, "lines": lt["lines"], "kind": lt["kind"],
                         "flag": lt.get("flag")})
        named.append({"lower_third": lt["id"], "name": name, "start": run["start"], "end": run["end"],
                      "lines": run["lines"],
                      "spans": sorted([(f["start"], f["end"]) for f in fulls] + [(x0, x1) for x0, x1, _ in segs])})
    return rec, foot, named


def _free(a: float, b: float, busy) -> list[tuple[float, float]]:
    """[a, b) without the ``busy`` intervals."""
    out = [(a, b)]
    for s, e in sorted(busy):
        nxt = []
        for x0, x1 in out:
            if e <= x0 or s >= x1:
                nxt.append((x0, x1))
                continue
            if s > x0:
                nxt.append((x0, s))
            if e < x1:
                nxt.append((e, x1))
        out = nxt
    return out


def unnamed(start: float, end: float, spans: list[tuple[float, float]]) -> float:
    """The longest stretch of [start, end] that no span covers."""
    t, worst = start, 0.0
    for a, b in sorted(spans):
        if a > t:
            worst = max(worst, min(a, end) - t)
        t = max(t, b)
        if t >= end:
            break
    return max(worst, end - t)
