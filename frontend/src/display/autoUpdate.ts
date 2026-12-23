import { useEffect } from "react";

import { mediaPlaying, useDisplay } from "@/lib/store";

const CHECK_MS = 2 * 60_000;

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

/**
 * A display stays open for days: when a new version is deployed it reloads itself, at a quiet
 * moment, so new features (and fixes) reach it without anyone touching the tablet.
 */
export function useAutoUpdate(): void {
  const status = useDisplay((s) => s.status);
  useEffect(() => {
    const mine = currentScript();
    if (!mine) return;
    let pending = false;
    let stopped = false;
    const check = async () => {
      if (stopped) return;
      try {
        if (!pending) {
          const latest = await latestScript();
          pending = !!latest && latest !== mine;
        }
        if (pending && quiet()) location.reload();
      } catch {
        /* offline: try again later */
      }
    };
    void check(); // also right after (re)connecting: the server may just have been updated
    const id = window.setInterval(() => void check(), CHECK_MS);
    const offQuiet = useDisplay.subscribe((s, prev) => {
      if (pending && (s.talk !== prev.talk || s.ringing !== prev.ringing || s.media !== prev.media) && quiet()) location.reload();
    });
    return () => {
      stopped = true;
      clearInterval(id);
      offQuiet();
    };
  }, [status === "open"]); // eslint-disable-line react-hooks/exhaustive-deps
}
