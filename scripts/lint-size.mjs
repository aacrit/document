#!/usr/bin/env node
// Fails on any tracked file over 5 MB, and on generated/committed paths that
// should never be in git (rule 8 in the root Agentique CLAUDE.md). Custody
// (RH-11, founder ruling 2026-12-04): no audio file of any kind is tracked, and
// no tracked text names the founder's takes folder; a human read reaches the
// repo only as timing (durations, extents, word times, hashes).

import { execFileSync } from "node:child_process";
import { readFileSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const MAX_FILE_BYTES = 5 * 1024 * 1024;

const FORBIDDEN_PATTERNS = [
  /^dist\//,
  /^\.wrangler\//,
  /(^|\/)node_modules\//,
  /\.tsbuildinfo$/,
  /(^|\/)cloudflare-env\.d\.ts$/,
  /\.(png|jpe?g|gif|webp|mp4|mov|mp3|wav|zip|sqlite3?|db)$/i,
  // every other audio container: a take never enters git, whatever it is wrapped in
  /\.(flac|aiff?|ogg|oga|opus|m4a|aac|wma|w64|caf|rf64|bwf)$/i,
];

// A path into the takes folder (on the system drive, or a home or UNC path to it): local to the laptop, never
// committed. This file names the folder only inside the pattern, where no separator precedes it.
const TAKES_PATH = /(?:[A-Za-z]:|~|\\\\[^\s\\/]+)?[\\/]+void[-_ ]takes(?:[\\/]|$)/im;
// Files read for the custody scan: text only (a font or an icon is not read).
const TEXT_FILE = /\.(?:py|mjs|cjs|js|ts|json|jsonl|ya?ml|md|txt|html|css|toml|ini|cfg|sh|cmd|ps1|vtt|csv)$/i;

export function checkCustody(files, readFn = (f) => readFileSync(f, "utf8")) {
  const violations = [];
  for (const file of files) {
    if (!file || !TEXT_FILE.test(file)) continue;
    let text;
    try {
      text = readFn(file);
    } catch {
      continue;
    }
    const m = TAKES_PATH.exec(text);
    if (m) {
      const line = text.slice(0, m.index).split("\n").length;
      violations.push(`${file}:${line}: names the takes folder (${m[0].trim()}); a human read is committed as timing only`);
    }
  }
  return violations;
}

export function checkFiles(files, statFn = statSync) {
  const violations = [];
  for (const file of files) {
    if (!file) continue;
    for (const pattern of FORBIDDEN_PATTERNS) {
      if (pattern.test(file)) {
        violations.push(`${file}: matches forbidden generated/binary path pattern ${pattern}`);
      }
    }
    try {
      const size = statFn(file).size;
      if (size > MAX_FILE_BYTES) {
        violations.push(`${file}: ${(size / (1024 * 1024)).toFixed(2)} MB exceeds the 5 MB limit`);
      }
    } catch {
      // File tracked but missing on disk (e.g. deleted-but-staged); nothing to size-check.
    }
  }
  return violations;
}

function listTrackedFiles(repoRoot) {
  const out = execFileSync("git", ["ls-files"], { cwd: repoRoot, encoding: "utf8" });
  return out.split("\n").filter(Boolean);
}

function main() {
  const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
  const files = listTrackedFiles(repoRoot).map((f) => f.replace(/\\/g, "/"));
  const violations = [
    ...checkFiles(files, (f) => statSync(path.join(repoRoot, f))),
    ...checkCustody(files, (f) => readFileSync(path.join(repoRoot, f), "utf8")),
  ];

  if (violations.length > 0) {
    console.error("lint-size: violations found\n" + violations.map((v) => `  - ${v}`).join("\n"));
    process.exit(1);
  }
  console.log(`lint-size: ${files.length} tracked files OK`);
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main();
