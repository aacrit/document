// "The film could not load" only after the film was given another try
// (web/src/recover.ts, wired in web/src/player.ts). On 2026-12-11 one 429 on
// a film's byte range stopped Chrome's pipeline with MEDIA_ERR_NETWORK and
// the player showed the error at once; a second load played fine.
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { isTransient, recoverNetworkErrors, RETRY_DELAYS_MS } from "../web/src/recover";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

class FakeVideo extends EventTarget {
  error: { code: number } | null = null;
  networkState = 1;
  paused = true;
  currentTime = 0;
  loads = 0;
  plays = 0;
  load() {
    this.loads += 1;
    this.error = null;
    this.networkState = 2;
    this.paused = true;
  }
  play() {
    this.plays += 1;
    this.paused = false;
    this.fire("play");
    return Promise.resolve();
  }
  fire(type: string) {
    this.dispatchEvent(new Event(type));
  }
  /** Plays to `t`, as the element reports it. */
  playTo(t: number) {
    this.play();
    this.fire("playing");
    this.currentTime = t;
    this.fire("timeupdate");
  }
  failNetwork() {
    this.error = { code: 2 };
    this.fire("error");
  }
}

function setup(opts: { source?: EventTarget } = {}) {
  const video = new FakeVideo();
  const timers: { fn: () => void; ms: number }[] = [];
  let gaveUp = 0;
  const retries: number[] = [];
  const attempts = recoverNetworkErrors(video, {
    source: opts.source,
    onGiveUp: () => (gaveUp += 1),
    onRetry: (n) => retries.push(n),
    schedule: (fn, ms) => timers.push({ fn, ms }),
  });
  const runTimers = () => {
    while (timers.length) timers.shift()!.fn();
  };
  return { video, timers, runTimers, retries, attempts, gaveUp: () => gaveUp };
}

describe("a film that fails mid-stream is reloaded where it was", () => {
  it("reloads after a network read error, seeks back and plays on", () => {
    const { video, timers, runTimers, gaveUp } = setup();
    video.playTo(1297.4);
    video.failNetwork();
    expect(gaveUp()).toBe(0);
    expect(timers.map((t) => t.ms)).toEqual([RETRY_DELAYS_MS[0]]);
    runTimers();
    expect(video.loads).toBe(1);
    video.fire("loadedmetadata");
    expect(video.currentTime).toBe(1297.4);
    expect(video.paused).toBe(false);
  });

  it("a paused film comes back paused", () => {
    const { video, runTimers } = setup();
    video.playTo(30);
    video.paused = true;
    video.fire("pause");
    video.failNetwork();
    runTimers();
    const plays = video.plays;
    video.fire("loadedmetadata");
    expect(video.currentTime).toBe(30);
    expect(video.plays).toBe(plays);
  });

  it("a seek that fails comes back at the seek's target", () => {
    const { video, runTimers } = setup();
    video.playTo(10);
    video.currentTime = 900;
    video.fire("seeking");
    video.failNetwork();
    runTimers();
    video.fire("loadedmetadata");
    expect(video.currentTime).toBe(900);
  });

  it("tries RETRY_DELAYS_MS.length times, the last past the WAF's 10 s block, then shows the error", () => {
    const { video, timers, retries, gaveUp } = setup();
    expect(RETRY_DELAYS_MS.length).toBeGreaterThanOrEqual(2);
    expect(RETRY_DELAYS_MS.at(-1)).toBeGreaterThan(10_000);
    video.playTo(5);
    const waits: number[] = [];
    for (let i = 0; i < RETRY_DELAYS_MS.length; i++) {
      video.failNetwork();
      const t = timers.shift()!;
      waits.push(t.ms);
      t.fn();
    }
    expect(waits).toEqual([...RETRY_DELAYS_MS]);
    expect(retries).toEqual([1, 2, 3]);
    expect(gaveUp()).toBe(0);
    video.failNetwork();
    expect(gaveUp()).toBe(1);
    expect(timers).toHaveLength(0);
    // Shown once, however many errors follow.
    video.failNetwork();
    expect(gaveUp()).toBe(1);
  });

  it("the film playing again earns the next failure a full set of tries", () => {
    const { video, runTimers, attempts } = setup();
    video.playTo(5);
    video.failNetwork();
    runTimers();
    video.fire("loadedmetadata");
    expect(attempts()).toBe(1);
    video.fire("playing");
    expect(attempts()).toBe(0);
  });

  it("a first request that fails (the <source> fires, no MediaError) is retried too", () => {
    const source = new EventTarget();
    const { video, timers, runTimers, gaveUp } = setup({ source });
    video.networkState = 3;
    source.dispatchEvent(new Event("error"));
    expect(timers).toHaveLength(1);
    // The same failure seen on the video as well schedules nothing more.
    video.fire("error");
    expect(timers).toHaveLength(1);
    runTimers();
    expect(video.loads).toBe(1);
    expect(gaveUp()).toBe(0);
  });

  it("a decode error or an unsupported file is shown at once", () => {
    for (const code of [3, 4]) {
      const { video, timers, gaveUp } = setup();
      video.error = { code };
      video.fire("error");
      expect(gaveUp()).toBe(1);
      expect(timers).toHaveLength(0);
    }
    expect(isTransient({ error: { code: 2 }, networkState: 2 })).toBe(true);
    expect(isTransient({ error: null, networkState: 3 })).toBe(true);
    expect(isTransient({ error: { code: 4 }, networkState: 3 })).toBe(false);
  });

  it("the player wires it, and no longer shows the error on the first 'error' event", () => {
    const src = readFileSync(path.join(root, "web/src/player.ts"), "utf8");
    expect(src).toContain("recoverNetworkErrors(video");
    expect(src).not.toMatch(/video\.addEventListener\("error",/);
  });
});
