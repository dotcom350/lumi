import type { Settings } from "./types";
import { isChromium, isWebKit } from "./platform";
import { houseWall, serverNow } from "./time";

/** Apply glass tokens from settings to the document root. */
export function applyAppearance(s: Settings["appearance"], wallpaperLuminance: number | null) {
  const root = document.documentElement;
  const lum = wallpaperLuminance ?? 0.35;
  // Brighter wallpapers get a darker scrim and slightly denser glass so white text keeps >= 4.5:1.
  const scrim = Math.min(0.6, Math.max(0.12, (lum - 0.25) * 0.9 + 0.18));
  root.style.setProperty("--scrim", scrim.toFixed(3));
  root.style.setProperty("--glass-alpha", s.glass_transparency.toFixed(3));
  // Glass has no fill, so bright wallpapers are dimmed inside the blur instead (keeps white text >= 4.5:1).
  root.style.setProperty("--glass-dim", Math.min(0.95, Math.max(0.68, 1 - (lum - 0.2) * 0.6)).toFixed(3));
  root.style.setProperty("--glass-blur", `${s.background_blur}px`);
  root.style.setProperty("--glass-intensity", s.glass_intensity.toFixed(2));
  root.style.setProperty("--glass-edge", (0.25 + s.glass_intensity * 0.45).toFixed(2));
  root.style.setProperty("--glass-saturate", `${Math.round(120 + s.glass_intensity * 80)}%`);
  // A tight contact shadow defines glyph edges on busy photos; the wide one lifts text off bright areas.
  root.style.setProperty(
    "--text-shadow",
    lum > 0.55
      ? "0 1px 2px rgb(0 0 0 / 0.45), 0 2px 26px rgb(0 0 0 / 0.5)"
      : "0 1px 2px rgb(0 0 0 / 0.3), 0 2px 20px rgb(0 0 0 / 0.32)",
  );
  root.classList.toggle("lite", s.lite_mode);
  const dark = s.theme === "dark" || (s.theme === "auto" && matchMedia("(prefers-color-scheme: dark)").matches);
  root.classList.toggle("dark", dark);
  root.classList.toggle("light-glass", !dark);
}

/** True when the browser can refract the backdrop through an SVG filter (Chromium). */
export function supportsRefraction() {
  try {
    // Only Chromium renders SVG filters on the backdrop; WebKit would drop the blur too.
    return isChromium && (CSS.supports("backdrop-filter", "url(#a)") || CSS.supports("-webkit-backdrop-filter", "url(#a)"));
  } catch {
    return false;
  }
}

export function isNight(s: Settings["appearance"], now = new Date(serverNow())) {
  const parse = (v: string) => {
    const [h, m] = v.split(":").map(Number);
    return (h || 0) * 60 + (m || 0);
  };
  // Hours are the house's (Admin > General > Time zone), whatever zone this device is set to.
  const wall = houseWall(now);
  // Asked by voice: on until the next night end, off until the next night start.
  const at = s.night_override_at ? new Date(s.night_override_at) : null;
  if (s.night_override && at && !Number.isNaN(at.getTime())) {
    const until = nextClock(houseWall(at), parse(s.night_override === "on" ? s.night_end : s.night_start));
    if (wall < until) return s.night_override === "on";
  }
  if (s.night_mode === "on") return true;
  if (s.night_mode === "off") return false;
  const mins = wall.getHours() * 60 + wall.getMinutes();
  const start = parse(s.night_start);
  const end = parse(s.night_end);
  return start > end ? mins >= start || mins < end : mins >= start && mins < end;
}

/** A night mode asked by voice, the button or a gesture, still in force: "on" / "off", else null. */
export function nightOverride(s: Settings["appearance"], now = new Date(serverNow())): "on" | "off" | null {
  const at = s.night_override_at ? new Date(s.night_override_at) : null;
  if (!s.night_override || !at || Number.isNaN(at.getTime())) return null;
  const [h, m] = (s.night_override === "on" ? s.night_end : s.night_start).split(":").map(Number);
  return houseWall(now) < nextClock(houseWall(at), (h || 0) * 60 + (m || 0)) ? s.night_override : null;
}

/** The first moment after `from` when the local clock shows `mins` (minutes past midnight). */
export function nextClock(from: Date, mins: number) {
  const d = new Date(from);
  d.setHours(Math.floor(mins / 60), mins % 60, 0, 0);
  if (d <= from) d.setDate(d.getDate() + 1);
  return d;
}

/** Device performance heuristic for auto-lite mode on weak hardware. */
export function isLowPowerDevice() {
  // WebKit caps hardwareConcurrency (privacy) and iPads have capable GPUs: never "low power".
  if (isWebKit) return false;
  const cores = navigator.hardwareConcurrency ?? 4;
  const mem = (navigator as any).deviceMemory ?? 4;
  return cores <= 2 || mem <= 1;
}
