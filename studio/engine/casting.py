"""GRAMMAR 6.2 refined, casting (founder ruling 2026-12-07, ~00:15: "more natural sounding AI voices that are more apt
and accurate accent, gender, tone wise to the individual being read about, always with a credit in the end like Ken
Burns does").

The casting registry (``studio/casting.json``) gives every real person a film reads one voice, the same in every film:
an open-licence local model and a voice built from a written description (gender, age at the time, a natural regional
English, register) and a fixed seed, never from any real person's audio. ``casting`` lints a film the registry casts:

  - every reading line (a testimony line with ``read_by``; archival audio plays as itself) has a registry person for
    its speaker in this film, and that person has exactly one voice;
  - gender: the voice presents the person's gender, and the person's gender is the cast's (a woman's words are read by
    a woman's voice);
  - one voice per person: within a film, two speakers never share a voice; across the registry a voice belongs to one
    person, and so does the synthetic reference a voice is carried from (``reference_sha256``: two people on the same
    reference are the same voice, whatever their ids say); and a speaker's lines in a film all carry one ``read_by``.

``voices_credit`` writes the end credits' Voices list, Burns-style: each person read, and "AI voice; no recording of
<name> was used.", except a speaker whose own recording the film plays (A56 refined), who is credited "AI voice." and
listed under Recordings, and an unnamed or collective speaker (a member from the floor, an unsigned report), credited
"AI voice.".

Pure functions over dicts; ``load`` is the only reader of the file.
"""

from __future__ import annotations

import json
from pathlib import Path

REGISTRY = Path(__file__).resolve().parents[1] / "casting.json"
CREDIT = "AI voice; no recording of {name} was used."
CREDIT_PLAIN = "AI voice."
GENDERS = ("m", "f")


def load(path: str | Path | None = None) -> dict:
    p = Path(path or REGISTRY)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"people": {}}


def _lines(play: dict):
    for part in play.get("parts", []):
        for ln in part.get("lines", []):
            yield ln


def reading_lines(play: dict):
    """A reading: a testimony line a voice reads (``read_by``), not a recording playing as itself."""
    for ln in _lines(play):
        if ln.get("kind") == "testimony" and ln.get("read_by") and not ln.get("archival_audio") and not ln.get("clip"):
            yield ln


def cast_of(play: dict, registry: dict) -> dict:
    """speaker id -> (person key, person) for this film's slug."""
    slug = play.get("slug")
    out = {}
    for key, p in (registry.get("people") or {}).items():
        sp = (p.get("films") or {}).get(slug)
        for s in ([sp] if isinstance(sp, str) else (sp or [])):
            out[s] = (key, p)
    return out


def applies(play: dict, registry: dict) -> bool:
    """The registry casts this film when any person in it names the film's slug."""
    return bool(cast_of(play, registry))


def voice_id(p: dict) -> str | None:
    v = p.get("voice") or {}
    return v.get("id")


def problems(play: dict, registry: dict) -> list[dict]:
    """``casting``: [{unit, problem}] for a film the registry casts; [] otherwise."""
    cast = cast_of(play, registry)
    if not cast:
        return []
    speakers = {s.get("id"): s for s in (play.get("cast") or {}).get("speakers", [])}
    out, read_by_of, seen_voice = [], {}, {}
    # the registry itself: one voice per person, a voice per one person
    owners = {}
    for key, p in (registry.get("people") or {}).items():
        v = p.get("voice")
        if not isinstance(v, dict) or not v.get("id"):
            continue
        owners.setdefault(v["id"], []).append(key)
    refs = {}
    for key, p in (registry.get("people") or {}).items():
        if (p.get("voice") or {}).get("status") == "recast-pending":
            continue                       # a voice ruled for recast reads no line (checked below) and owns no reference yet
        r = (p.get("voice") or {}).get("reference_sha256")
        if r:
            refs.setdefault(r, []).append(key)
    for r, ks in refs.items():
        if len(ks) > 1:
            out.append({"unit": "registry", "problem": f"reference {r} carries {len(ks)} people ({', '.join(sorted(ks))}): "
                                                       "one synthetic reference is one voice, and belongs to one person"})
    for vid, ks in owners.items():
        if len(ks) > 1:
            out.append({"unit": "registry", "problem": f"voice {vid} is cast for {len(ks)} people ({', '.join(sorted(ks))}); "
                                                       "one voice belongs to one person"})
    for ln in reading_lines(play):
        sp = ln.get("speaker")
        if sp not in cast:
            out.append({"unit": ln.get("id"), "problem": f"speaker {sp!r} has no registry voice for {play.get('slug')!r}: "
                                                         "add the person to studio/casting.json"})
            continue
        key, p = cast[sp]
        v = p.get("voice") if isinstance(p.get("voice"), dict) else None
        if not v or not v.get("id") or not v.get("engine"):
            out.append({"unit": ln.get("id"), "problem": f"{key} has no voice in the registry"})
            continue
        if v.get("status") == "recast-pending":
            out.append({"unit": ln.get("id"), "problem": f"{key}'s voice is ruled for recast (status recast-pending) and "
                                                         "reads nothing until it is recast"})
            continue
        g_cast, g_person, g_voice = (speakers.get(sp) or {}).get("gender"), p.get("gender"), v.get("presents")
        if g_cast in GENDERS and g_person != g_cast:
            out.append({"unit": ln.get("id"), "problem": f"{key}: the registry's gender {g_person!r} is not the cast's {g_cast!r}"})
        if g_voice not in GENDERS or (g_person in GENDERS and g_voice != g_person):
            out.append({"unit": ln.get("id"), "problem": f"{key}: the voice presents {g_voice!r}, the person is {g_person!r}; "
                                                         "a woman's words are read by a woman's voice, a man's by a man's"})
        rb = ln["read_by"]
        if read_by_of.setdefault(sp, rb) != rb:
            out.append({"unit": ln.get("id"), "problem": f"{sp} is read by {read_by_of[sp]} and {rb}: one voice per person"})
        other = seen_voice.setdefault(v["id"], sp)
        if other != sp and cast.get(other, (None,))[0] != key:
            out.append({"unit": ln.get("id"), "problem": f"voice {v['id']} reads both {other} and {sp} in this film"})
    return out


def voices_credit(play: dict, registry: dict) -> list[str]:
    """The end credits' Voices list: each person read, in the order the film first reads them."""
    cast = cast_of(play, registry)
    if not cast:
        return []
    speakers = {s.get("id"): s for s in (play.get("cast") or {}).get("speakers", [])}
    recorded = {ln.get("speaker") for ln in _lines(play)
                if ln.get("kind") == "testimony" and (ln.get("archival_audio") or ln.get("clip"))}
    out, done = [], set()
    for ln in reading_lines(play):
        sp = ln.get("speaker")
        if sp not in cast or cast[sp][0] in done:
            continue
        key, p = cast[sp]
        done.add(key)
        name = (speakers.get(sp) or {}).get("name") or p.get("name") or sp
        if sp in recorded or key in {cast[r][0] for r in recorded if r in cast}:
            out.append(f"{name}  {CREDIT_PLAIN} The recording listed under Recordings is {name}'s own.")
        elif p.get("unnamed"):
            out.append(f"{name}  {CREDIT_PLAIN}")
        else:
            out.append(f"{name}  {CREDIT.format(name=name)}")
    return out
