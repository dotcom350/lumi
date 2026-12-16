import { useEffect, useState } from "react";

/** Ticks aligned to the wall clock (minimizes re-renders: once per second or minute). */
export function useNow(resolution: "second" | "minute" = "second") {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    let timer: number;
    const step = resolution === "second" ? 1000 : 60_000;
    const tick = () => {
      const d = new Date();
      setNow(d);
      timer = window.setTimeout(tick, step - (d.getTime() % step) + 5);
    };
    timer = window.setTimeout(tick, step - (Date.now() % step) + 5);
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
