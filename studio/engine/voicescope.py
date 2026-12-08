"""GRAMMAR 6.2 refined (founder ruling 2026-12-07; Agentique doctrine/decisions/2026-12-07-voices-camera-sound.md and
Fable's Plan 1, "Voices"): the narrator's own timbre never reads a quote.

Ken Burns's split, as law: the narrator is never a witness. Whoever narrates (the founder's real read, his clone,
or a computer narrator), that voice never carries a testimony, reading, quote or transcript line, and no voice of
the founder's (his real voice or any clone of it) ever does, in any film. ``voice-scope`` refuses it at plan time,
in a draft as in a final render: it is a truth lint (the credit "Quoted words are read by a computer voice" would
otherwise be false).

The readings' credit states (R-V2, as far as the founder has ruled): ``computer`` (today's sentence), ``archival``
(the recording itself) and ``converted``, the third state, kept for the conversion pilot on the next film and unused
until then: the founder's performance with its timbre converted to a registry voice, disclosed in Fable's wording.
A ``converted`` voice is refused unless it carries the pilot's passed blind test, and it carries only a man's words
(the founder's rulings: men's words only, gated by a 5-listener blind test). Human volunteer readers are not ruled
in ("not now"), so there is no ``human`` reading state.

Pure functions; ``render.build_plan`` lints with ``scope_problems`` and ``render.readings_doc`` prints
``reading_credit``.
"""

from __future__ import annotations

import re

QUOTE_KINDS = ("testimony", "reading", "quote", "transcript")     # a line whose words are someone else's
READ_KINDS = ("computer", "converted", "archival")
COMPUTER_CREDIT = "Read by a computer voice. No recording of {name} was used."
COMPUTER_CREDIT_RECORDED = "Read by a computer voice."           # A56 refined: his own recording plays elsewhere
CONVERTED_CREDIT = ("Performed by void's founder in a synthetic voice. No recording of {name} was used and no "
                    "likeness was attempted.")
CONVERTED_CREDIT_RECORDED = "Performed by void's founder in a synthetic voice. No likeness was attempted."
ARCHIVAL_CREDIT = "original recording"
BLIND_TEST_MIN_LISTENERS = 5         # R-V5: 5 listeners,
BLIND_TEST_MAX_SAME_SHARE = 0.2      # ... "same speaker as the narrator?" yes from at most 1 in 5
# A voice of the founder's: his real read (the human engine, class human) or a clone of it (class clone, or a voice
# or id that names the founder or Void's voice).
_FOUNDER = re.compile(r"founder|void'?s[-_ ]?voice|\bclone\b|^clone[-_]|[-_]clone\b", re.I)


def founder_voice(v: dict | None) -> bool:
    """A cast voice that is the founder's own timbre: the human engine (his real read), class human or clone, or a
    voice or id naming the founder, Void's voice or a clone. A ``converted`` voice is a registry timbre performed by
    him, not his timbre, and is judged by ``converted_problems`` instead."""
    v = v or {}
    if v.get("kind") == "converted":
        return False
    if v.get("engine") == "human" or v.get("class") in ("human", "clone"):
        return True
    return any(_FOUNDER.search(str(v.get(k) or "")) for k in ("id", "voice", "engine"))


def _voices(play: dict) -> dict:
    return {v.get("id"): v for v in (play.get("cast") or {}).get("voices", []) if v.get("id")}


def _lines(play: dict):
    for part in play.get("parts", []):
        for ln in part.get("lines", []):
            yield ln


def narrator_ids(play: dict) -> set[str]:
    """The voices that narrate: ``v-narrator`` and every voice a narration line is read by."""
    ids = {"v-narrator"}
    for ln in _lines(play):
        if ln.get("kind") == "narration" and ln.get("read_by"):
            ids.add(ln["read_by"])
    return ids


def is_quote(ln: dict) -> bool:
    return ln.get("kind") in QUOTE_KINDS or ln.get("quote") is True


def converted_problems(v: dict, speaker: dict | None) -> list[str]:
    """A ``converted`` voice (the pilot's third credit state) reads a line only once the pilot's blind test has
    passed (R-V5: at least 5 listeners, "same speaker as the narrator?" yes from at most 1 in 5), only a man's words
    (the founder's ruling: men's words only; an unsigned body has no gender and is not a man), and names its
    performer."""
    out = []
    bt = v.get("blind_test") if isinstance(v.get("blind_test"), dict) else None
    if not bt:
        out.append("a converted voice reads nothing until the conversion pilot's blind test passes (founder, 2026-12-07)")
    else:
        n, same = bt.get("listeners"), bt.get("same_as_narrator")
        if not isinstance(n, int) or n < BLIND_TEST_MIN_LISTENERS:
            out.append(f"the blind test needs {BLIND_TEST_MIN_LISTENERS} listeners or more (has {n!r})")
        elif not isinstance(same, int) or same > BLIND_TEST_MAX_SAME_SHARE * n + 1e-9:
            out.append(f"the blind test heard the narrator in it: {same!r} of {n} said same speaker (at most 1 in 5)")
        if bt.get("passed") is not True:
            out.append("the blind test is not recorded as passed")
    if (speaker or {}).get("gender") != "m":
        out.append("a converted voice carries a man's words only (founder, 2026-12-07); a woman's words keep a "
                   "woman-presenting computer voice")
    if not v.get("performer"):
        out.append("a converted voice names its performer")
    return out


def scope_problems(play: dict) -> list[dict]:
    """``voice-scope``: every testimony, reading, quote or transcript line (or a line marked ``quote: true``) read by
    a narrator's voice or by any voice of the founder's (founder_voice), and every converted voice that may not yet
    read (converted_problems). Returns [{unit, voice, problem}]."""
    voices = _voices(play)
    narrators = narrator_ids(play)
    speakers = {s.get("id"): s for s in (play.get("cast") or {}).get("speakers", [])}
    out = []
    for ln in _lines(play):
        if not is_quote(ln) or not ln.get("read_by"):
            continue
        vid = ln["read_by"]
        v = voices.get(vid) or {}
        if vid in narrators:
            out.append({"unit": ln.get("id"), "voice": vid, "problem": "the narrator's voice reads a quote: the narrator "
                        "is never a witness (6.2 refined); cast a reader's voice for the speaker"})
        elif founder_voice(v):
            out.append({"unit": ln.get("id"), "voice": vid, "problem": "a voice of the founder's (his real read or a "
                        "clone) reads a quote: his timbre never reads one (6.2 refined)"})
        elif v.get("kind") == "converted":
            for p in converted_problems(v, speakers.get(ln.get("speaker"))):
                out.append({"unit": ln.get("id"), "voice": vid, "problem": p})
        elif v.get("kind") not in (None, "computer"):
            out.append({"unit": ln.get("id"), "voice": vid,
                        "problem": f"a reading voice's kind is computer or converted, not {v.get('kind')!r}"})
    return out


def read_kinds(play: dict) -> dict:
    """Each testimony line's credit state: ``archival`` (it plays its own recording), ``converted`` (read by a
    converted voice) or ``computer``."""
    voices = _voices(play)
    out = {}
    for ln in _lines(play):
        if ln.get("kind") != "testimony":
            continue
        if not ln.get("read_by"):
            out[ln["id"]] = "archival"
        elif (voices.get(ln["read_by"]) or {}).get("kind") == "converted":
            out[ln["id"]] = "converted"
        else:
            out[ln["id"]] = "computer"
    return out


def reading_credit(kind: str, name: str, *, recorded: bool = False) -> str:
    """The credit a reading prints in the sources data (A56), by its state. ``recorded``: the film plays this
    speaker's own recording elsewhere (A56 refined), so "No recording of <name> was used" is never said."""
    if kind == "archival":
        return ARCHIVAL_CREDIT
    if kind == "converted":
        return CONVERTED_CREDIT_RECORDED if recorded else CONVERTED_CREDIT.format(name=name)
    return COMPUTER_CREDIT_RECORDED if recorded else COMPUTER_CREDIT.format(name=name)
