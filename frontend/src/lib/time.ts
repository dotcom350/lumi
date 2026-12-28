import { useEffect, useState } from "react";

// The server's clock (kept right by the internet) minus this device's: a computer whose
// clock is set wrong by hand still shows the right time.
let skewMs = 0;
// The house's time zone (Admin > General): clocks and night mode follow it, not the device's.
let houseZone: string | undefined;

export function serverNow() {
  return Date.now() + skewMs;
}

export function setHouseZone(tz?: string | null) {
  houseZone = tz || undefined;
}

/** Ask the server for its time and keep the difference with this device's clock. */
export async function syncClock(fetcher: typeof fetch = fetch) {
  try {
    const t0 = Date.now();
    const r = await fetcher(`/api/health?c=${t0}`, { cache: "no-store" });
    const t1 = Date.now();
    const body = (await r.json()) as { time?: number };
    if (typeof body.time !== "number" || t1 - t0 > 5000) return;
    const skew = body.time * 1000 - (t0 + t1) / 2;
    skewMs = Math.abs(skew) < 1500 ? 0 : skew; // a second or so is the network, not a wrong clock
  } catch {
    /* offline: keep the last difference */
  }
}

export function startClockSync() {
  syncClock();
  window.setInterval(() => syncClock(), 10 * 60_000);
  document.addEventListener("visibilitychange", () => document.visibilityState === "visible" && syncClock());
}

/** A Date whose local fields show the house's wall clock at that instant (for hour maths). */
export function houseWall(d: Date, tz: string | undefined = houseZone): Date {
  if (!tz) return d;
  try {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone: tz, year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric", second: "numeric", hourCycle: "h23",
    }).formatToParts(d);
    const n = (type: string) => Number(parts.find((p) => p.type === type)?.value ?? 0);
    return new Date(n("year"), n("month") - 1, n("day"), n("hour") % 24, n("minute"), n("second"), d.getMilliseconds());
  } catch {
    return d;
  }
}

/** Ticks aligned to the wall clock (minimizes re-renders: once per second or minute). */
export function useNow(resolution: "second" | "minute" = "second") {
  const [now, setNow] = useState(() => new Date(serverNow()));
  useEffect(() => {
    let timer: number;
    const step = resolution === "second" ? 1000 : 60_000;
    const tick = () => {
      const d = new Date(serverNow());
      setNow(d);
      timer = window.setTimeout(tick, step - (d.getTime() % step) + 5);
    };
    timer = window.setTimeout(tick, step - (serverNow() % step) + 5);
    return () => clearTimeout(timer);
  }, [resolution]);
  return now;
}

export function formatClock(d: Date, format: "12h" | "24h", timeZone?: string) {
  const parts = new Intl.DateTimeFormat("en-US", {
    hour: "numeric",
    minute: "2-digit",
    hour12: format === "12h",
    hourCycle: format === "24h" ? "h23" : undefined,
    timeZone: timeZone || undefined,
  }).formatToParts(d);
  const hour = parts.find((p) => p.type === "hour")?.value ?? "";
  const minute = parts.find((p) => p.type === "minute")?.value ?? "";
  const period = parts.find((p) => p.type === "dayPeriod")?.value ?? "";
  return { hour: format === "24h" ? hour.padStart(2, "0") : hour, minute, period };
}

export function useAnimationFrame(active: boolean, cb: (t: number) => void) {
  useEffect(() => {
    if (!active) return;
    let id = requestAnimationFrame(function loop(t) {
      cb(t);
      id = requestAnimationFrame(loop);
    });
    return () => cancelAnimationFrame(id);
  }, [active, cb]);
}
