// A film that fails to read mid-stream gets another try before the viewer
// sees "The film could not load".
//
// A <video> reads its film in byte ranges, one per seek. If one range comes
// back as anything but 206 (a 429 from the zone's WAF or the Worker's rate
// limit, a dropped connection), Chrome stops the whole pipeline with
// MEDIA_ERR_NETWORK ("PIPELINE_ERROR_READ: FFmpegDemuxer: data source
// error") and never asks again. On 2026-12-11 that was a fatal error on the
// first load of a film page. So: reload the film where it was, and play on if
// it was playing, up to RETRY_DELAYS_MS.length times. The last wait is past
// the WAF's 10 s block, so a viewer who scrubbed hard gets the film back.
// Anything else (a file the browser cannot decode) is shown at once.

/** Waits before each new try. The last one outlasts the zone WAF's 10 s mitigation. */
export const RETRY_DELAYS_MS = [1000, 4000, 11000] as const;

/** MediaError.MEDIA_ERR_NETWORK */
const NETWORK = 2;
/** HTMLMediaElement.NETWORK_NO_SOURCE: every <source> failed to load. */
const NO_SOURCE = 3;

export interface RecoverableVideo extends EventTarget {
  readonly error: { code: number } | null;
  readonly networkState: number;
  readonly paused: boolean;
  currentTime: number;
  load(): void;
  play(): Promise<void> | void;
}

export interface RecoverOptions {
  /** The <source> element, whose own "error" is what a failed first request fires. */
  source?: EventTarget | null;
  /** No more tries, or an error a reload cannot fix. */
  onGiveUp: () => void;
  /** A try is waiting or loading (the frame can say it is busy). */
  onRetry?: (attempt: number) => void;
  delays?: readonly number[];
  schedule?: (fn: () => void, ms: number) => unknown;
}

/** True for a failure another request could fix: a network read error, or a source that failed to fetch. */
export function isTransient(video: Pick<RecoverableVideo, "error" | "networkState">): boolean {
  if (video.error) return video.error.code === NETWORK;
  return video.networkState === NO_SOURCE;
}

/** Wires the retries onto `video`. Returns the number of tries made so far (for tests). */
export function recoverNetworkErrors(video: RecoverableVideo, opts: RecoverOptions): () => number {
  const delays = opts.delays ?? RETRY_DELAYS_MS;
  const schedule = opts.schedule ?? ((fn, ms) => setTimeout(fn, ms));
  let attempts = 0;
  // idle: playing or ready; waiting: a try is scheduled; loading: load() was called.
  let phase: "idle" | "waiting" | "loading" = "idle";
  let gaveUp = false;
  // Where the viewer is, and whether the film should be playing. Kept from
  // the events, because a failed element's own state is not to be trusted.
  let at = 0;
  let wanted = false;
  const quiet = () => phase === "idle";

  video.addEventListener("timeupdate", () => {
    if (quiet() && !video.error) at = video.currentTime;
  });
  video.addEventListener("seeking", () => {
    if (quiet()) at = video.currentTime;
  });
  video.addEventListener("play", () => {
    if (quiet()) wanted = true;
  });
  video.addEventListener("pause", () => {
    if (quiet() && !video.error) wanted = false;
  });
  // The film plays again: the next failure gets the full set of tries.
  video.addEventListener("playing", () => {
    if (quiet()) attempts = 0;
  });

  const resume = () => {
    video.removeEventListener("loadedmetadata", resume);
    if (at > 0) video.currentTime = at;
    phase = "idle";
    if (wanted) {
      const p = video.play();
      if (p && typeof p.catch === "function") p.catch(() => undefined);
    }
  };

  const onError = () => {
    // One failure can fire on both the <source> and the video, and a try
    // already scheduled covers it.
    if (gaveUp || phase === "waiting") return;
    if (phase === "loading") video.removeEventListener("loadedmetadata", resume);
    if (!isTransient(video) || attempts >= delays.length) {
      gaveUp = true;
      phase = "idle";
      opts.onGiveUp();
      return;
    }
    const delay = delays[attempts];
    attempts += 1;
    phase = "waiting";
    opts.onRetry?.(attempts);
    schedule(() => {
      phase = "loading";
      video.addEventListener("loadedmetadata", resume);
      video.load();
    }, delay);
  };

  video.addEventListener("error", onError);
  opts.source?.addEventListener("error", onError);
  return () => attempts;
}
