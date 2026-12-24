import { useEffect } from "react";

import { mediaPlaying, useDisplay } from "@/lib/store";

const CHECK_MS = 2 * 60_000;
const QUIET_POLL_MS = 15_000;
const TRIED_KEY = "lumi.update-tried";

/** The hashed main script this page runs (/assets/index-abc123.js); null in development. */
function currentScript(): string | null {
  const el = document.querySelector<HTMLScriptElement>('script[type="module"][src*="/assets/"]');
  return el ? new URL(el.src, location.href).pathname : null;
}

async function latestScript(): Promise<string | null> {
  const html = await (await fetch(location.pathname, { cache: "no-store" })).text();
  const m = html.match(/<script[^>]+type="module"[^>]+src="([^"]+\/assets\/[^"]+)"/);
  return m ? new URL(m[1], location.href).pathname : null;
}

/** Nothing on screen would be cut off by a reload: no conversation, nothing ringing or playing. */
function quiet(): boolean {
  const s = useDisplay.getState();
  return s.talk === "off" && !s.ringing && !mediaPlaying(s.media);
}

let reloading = false;

/**
 * Reload once into `target`. Never twice in a row for the same version: a browser that keeps
 * serving the old page from its cache would otherwise reload forever.
 */
function reloadInto(target: string): void {
  if (reloading) return;
  try {
    if (sessionStorage.getItem(TRIED_KEY) === target) return;
    sessionStorage.setItem(TRIED_KEY, target);
  } catch {
    return; // no session storage: don't risk a loop
  }
  reloading = true;
  const url = new URL(location.href);
  url.searchParams.set("v", target.replace(/^.*\/|\.js$/g, "")); // a new URL: no cached copy
  location.replace(url.toString());
}

/**
 * A display stays open for days: when a new version is deployed it reloads itself, once, at a
 * quiet moment, so new features (and fixes) reach it without anyone touching the tablet.
 */
export function useAutoUpdate(): void {
  const open = useDisplay((s) => s.status === "open");
  useEffect(() => {
    const here = new URL(location.href);
    if (here.searchParams.has("v")) {
      here.searchParams.delete("v"); // the cache-busting mark of the last update
      history.replaceState(null, "", here.pathname + here.search + here.hash);
    }
    const mine = currentScript();
    if (!mine) return;
    let target: string | null = null;
    let stopped = false;
    const check = async () => {
      if (stopped || reloading) return;
      try {
        if (!target) {
          const latest = await latestScript();
          if (latest && latest !== mine) target = latest;
        }
        if (target && quiet()) reloadInto(target);
      } catch {
        /* offline: try again later */
      }
    };
    void check(); // also right after (re)connecting: the server may just have been updated
    const slow = window.setInterval(() => void check(), CHECK_MS);
    // Waiting for a quiet moment: look again now and then (not on every change on screen).
    const fast = window.setInterval(() => target && void check(), QUIET_POLL_MS);
    return () => {
      stopped = true;
      clearInterval(slow);
      clearInterval(fast);
    };
  }, [open]);
}
