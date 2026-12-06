// Three-state voice disclosure (RH-11, founder ruling 2026-12-04): who reads the narration, said from sources.json.
// A human read never calls the narrator a machine and keeps the readings' disclosure; a clone and a computer voice
// keep "computer voice". Tested in both directions. studio/tests/test_rh11_human_narrator.py holds the engine's
// credit and description.py to the same words.
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { CLONE_NOTE, HUMAN_NOTE, filmNotes, narratorClassOf, parseSources, voiceSentence } from "../web/src/film-data";
import { checkCustody, checkFiles } from "../scripts/lint-size.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const raw = () => JSON.parse(readFileSync(path.join(root, "tests/fixtures/sources-trailer.json"), "utf8"));
const film = parseSources(raw());

const HUMAN = "Narrated by void's founder. Quoted words are read by a computer voice.";
const CLONE = "Narrated by Void's voice, a computer voice cloned from its founder's own, with consent";
const COMPUTER = "Narrated by a computer voice";

describe("the narrator's class", () => {
  it("is the stated class, else read from the engine or the credit", () => {
    expect(narratorClassOf("human")).toBe("human");
    expect(narratorClassOf("clone")).toBe("clone");
    expect(narratorClassOf(null, "human")).toBe("human");
    expect(narratorClassOf(null, null, HUMAN)).toBe("human");
    expect(narratorClassOf(null, null, CLONE)).toBe("clone");
    expect(narratorClassOf(null, "kokoro", COMPUTER)).toBe("computer");
    expect(narratorClassOf(null, null, "Narrated by Tara")).toBeUndefined();
  });
});

describe("voiceSentence, three classes", () => {
  it("a human read: the narrator is the founder, never a computer voice; the readings still are", () => {
    const s = voiceSentence(film.readings, HUMAN)!;
    expect(s).toBe("The narrator is void's founder; the readings are computer voices; no recording is imitated.");
    expect(s).not.toMatch(/narrator (?:is|and)[^;]*computer/i);
    const own = film.readings.map((r, i) => (i === 0 ? { ...r, credit: "original recording" } : r));
    expect(voiceSentence(own, HUMAN)).toBe(
      "The narrator is void's founder; the readings are computer voices, except one original recording; no recording is imitated.",
    );
    expect(voiceSentence([], HUMAN)).toBe("The narrator is void's founder.");
  });

  it("a computer voice is never credited to the founder or a clone", () => {
    for (const s of [voiceSentence(film.readings, COMPUTER)!, voiceSentence([], COMPUTER)!]) {
      expect(s).toMatch(/computer voice/);
      expect(s).not.toMatch(/founder|clone/i);
    }
  });

  it("a clone says it is a computer voice, cloned, with consent", () => {
    const s = voiceSentence(film.readings, CLONE)!;
    expect(s).toMatch(/computer voice cloned from its founder's own, with consent/);
    expect(s).toMatch(/the readings are computer voices/);
    expect(voiceSentence([], CLONE)).toBe(`The narrator is Void's voice, a computer voice cloned from its founder's own, with consent.`);
  });
});

describe("filmNotes, three classes", () => {
  const withNarrator = (narrator: Record<string, unknown>) => {
    const j = raw();
    j.narration = [{ id: "N1", start_s: 1, text: "Words." }];
    j.narrator = narrator;
    return filmNotes(parseSources(j));
  };

  it("a human read is noted as the founder's, and its readers are still named as computer voices", () => {
    const n = withNarrator({ credit: HUMAN, engine: "human", voice: "founder", class: "human" });
    expect(n.voices[0]).toBe(HUMAN_NOTE);
    expect(n.voices[0]).not.toMatch(/computer/i);
  });

  it("a clone is noted as a computer voice cloned with consent", () => {
    const n = withNarrator({ credit: CLONE, engine: "clone", voice: "void", class: "clone" });
    expect(n.voices[0]).toBe(CLONE_NOTE);
  });

  it("a computer voice keeps its note", () => {
    const n = withNarrator({ credit: COMPUTER, engine: "kokoro", voice: "af_aoede", class: "computer" });
    expect(n.voices[0]).toMatch(/^Narration: a computer voice/);
  });
});

describe("custody (lint-size)", () => {
  // the takes folder's path is built here, never written whole, so this file passes its own lint
  const takes = ["C:", "void-takes", "film", "x", "T_1.wav"].join("/");

  it("refuses a tracked text that names the takes folder, and passes timing", () => {
    const files: Record<string, string> = {
      "a.json": JSON.stringify({ wav: takes }),
      "b.py": `p = "${takes.replace(/\//g, "\\\\")}"`,
      "c.json": JSON.stringify({ lines: { "T:1": { sha256: "a".repeat(64), dur_s: 3.2, take: "film/x/T:1/abc/t01" } } }),
    };
    const v = checkCustody(Object.keys(files), (f: string) => files[f]);
    expect(v.map((x: string) => x.split(":")[0])).toEqual(["a.json", "b.py"]);
  });

  it("refuses every audio container, not only WAV and MP3", () => {
    const v = checkFiles(["t.flac", "t.aiff", "t.ogg", "t.opus", "t.m4a", "t.json"], () => ({ size: 1 }));
    expect(v.length).toBe(5);
  });
});
