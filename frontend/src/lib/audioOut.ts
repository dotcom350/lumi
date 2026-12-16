/**
 * The AudioContext media sound goes through on displays that can't set an element's volume
 * (iOS). Browsers start an AudioContext only from a tap: every tap resumes it, so after the
 * first one (which the wake word asks for anyway) it keeps running.
 */

let ctx: AudioContext | null = null;

export function outputContext(): AudioContext | null {
  if (ctx) return ctx;
  if (typeof window === "undefined") return null;
  const Ctor = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Ctor) return null;
  ctx = new Ctor();
  const resume = () => {
    if (ctx && ctx.state !== "running" && ctx.state !== "closed") void ctx.resume().catch(() => undefined);
  };
  for (const type of ["pointerdown", "touchend", "click", "keydown"]) window.addEventListener(type, resume, { passive: true, capture: true });
  resume(); // allowed without a tap where the page already had one
  return ctx;
}
