import { Hand as HandIcon, Moon, Pause, Play, SkipBack, SkipForward, Sun, Undo2, Volume1, Volume2 } from "lucide-react";
import { AnimatePresence, motion, useMotionValue, useSpring } from "motion/react";
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from "react";

import { mediaPlaying, useDisplay, voiceActive } from "@/lib/store";

import { api } from "@/lib/api";
import { isNight } from "@/lib/appearance";
import type { DeviceConfig } from "@/lib/types";
import { cn } from "@/lib/utils";

import { nowPlaying, useMediaControl } from "../media";
import { setNight } from "../NightControl";
import { type CursorState, type GestureEvent, GestureInterpreter, type HoldState, pinchAmount } from "./hands";
import type { HoloHand, HoloSource } from "./HandHologram";
import { hasCamera, HandTracker } from "./tracker";

const HandHologram = lazy(() => import("./HandHologram"));

type P3 = { x: number; y: number; z: number };
/** Camera to screen, unclamped (the drawn hand may reach past the edges); depth in the same scale. */
const place = (p: { x: number; y: number; z?: number }): P3 => ({
  x: ((1 - p.x - 0.18) / 0.64) * innerWidth,
  y: ((p.y - 0.12) / 0.6) * innerHeight,
  z: ((p.z ?? 0) / 0.64) * innerWidth,
});

/** Frames for the hologram, outside React (it draws at the screen's rate). */
function emitter(): HoloSource & { emit: (h: HoloHand[]) => void } {
  const subs = new Set<(h: HoloHand[]) => void>();
  return {
    subscribe: (fn) => {
      subs.add(fn);
      return () => subs.delete(fn);
    },
    emit: (h) => subs.forEach((fn) => fn(h)),
  };
}
const INTERACTIVE = 'button, a[href], [role="button"], [role="slider"], [role="switch"], [role="tab"], input, select, label';

const hit = (x: number, y: number) => ((document.elementFromPoint(x, y) as HTMLElement | null)?.closest(INTERACTIVE) as HTMLElement | null) ?? null;
const RINGS = [12, 24, 38];

/**
 * Where a tap would land: the button, slider or link under the point, or else the nearest one a
 * little way off (small things are hard to hit with a hand in the air), with the point moved onto it.
 */
function targetAt(x: number, y: number): { el: HTMLElement; x: number; y: number } | null {
  const direct = hit(x, y);
  if (direct) return { el: direct, x, y };
  let best: { el: HTMLElement; x: number; y: number; d: number } | null = null;
  for (const r of RINGS) {
    for (let k = 0; k < 12; k++) {
      const el = hit(x + Math.cos((k / 12) * Math.PI * 2) * r, y + Math.sin((k / 12) * Math.PI * 2) * r);
      if (!el) continue;
      const b = el.getBoundingClientRect();
      const cx = Math.min(b.right - 2, Math.max(b.left + 2, x));
      const cy = Math.min(b.bottom - 2, Math.max(b.top + 2, y));
      const d = Math.hypot(cx - x, cy - y);
      if (!best || d < best.d) best = { el, x: cx, y: cy, d };
    }
    if (best) return best;
  }
  return null;
}

const isRange = (el: HTMLElement): el is HTMLInputElement => el instanceof HTMLInputElement && el.type === "range";

/** A fingertip resting here holds on and drags (a slider, a list, the reading's text) instead of tapping. */
function draggableAt(x: number, y: number): boolean {
  const t = targetAt(x, y);
  if (t) return t.el.matches('[role="slider"]') || isRange(t.el);
  const el = document.elementFromPoint(x, y) as HTMLElement | null;
  if (el?.closest("[data-hand-scroll]")) return true;
  const sc = scrollerAt(x, y);
  return !!sc && sc !== document.scrollingElement;
}

/** Move a native range input (volume, song position) to where the hand is along it. */
function setRange(el: HTMLInputElement, x: number) {
  const b = el.getBoundingClientRect();
  const min = Number(el.min || 0);
  const max = Number(el.max || 100);
  const step = Number(el.step || 1) || 1;
  const frac = Math.min(1, Math.max(0, (x - b.left) / Math.max(1, b.width)));
  const v = Math.round((min + frac * (max - min)) / step) * step;
  if (String(v) === el.value) return;
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(el, String(v));
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

/** The nearest thing under the point that scrolls up and down. */
function scrollerAt(x: number, y: number): HTMLElement | null {
  for (let el = document.elementFromPoint(x, y) as HTMLElement | null; el; el = el.parentElement) {
    const s = getComputedStyle(el);
    if (/(auto|scroll)/.test(s.overflowY) && el.scrollHeight > el.clientHeight + 4) return el;
  }
  const root = document.scrollingElement as HTMLElement | null;
  return root && root.scrollHeight > root.clientHeight + 4 ? root : null;
}

/** A tap at a point, as a finger would make it (pointer, mouse and click events). */
function tapAt(x: number, y: number) {
  const el = document.elementFromPoint(x, y) as HTMLElement | null;
  if (!el) return;
  const init = { bubbles: true, cancelable: true, composed: true, clientX: x, clientY: y, view: window, button: 0 };
  const pointer = { ...init, pointerId: 1, pointerType: "mouse", isPrimary: true };
  el.dispatchEvent(new PointerEvent("pointerdown", { ...pointer, buttons: 1 }));
  el.dispatchEvent(new MouseEvent("mousedown", { ...init, buttons: 1 }));
  el.dispatchEvent(new PointerEvent("pointerup", pointer));
  el.dispatchEvent(new MouseEvent("mouseup", init));
  el.dispatchEvent(new MouseEvent("click", init));
  if (el.matches("input, select, textarea")) el.focus();
}

/** One pointer event on an element (the slider being dragged keeps getting them, wherever the hand is). */
function pointer(el: HTMLElement, type: string, x: number, y: number, buttons: number) {
  el.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, composed: true, clientX: x, clientY: y, pointerId: 1, pointerType: "mouse", isPrimary: true, button: 0, buttons }));
}

interface Toast {
  id: number;
  icon: React.ReactNode;
  label: string;
}

/**
 * Hand gestures with the camera (Admin > Devices > Hand gestures): a cursor that follows your
 * finger, taps, smooth scrolling, and media controls. See ./hands.ts for the gestures.
 */
/** The graphics card the browser draws with (for the diagnostics: a software renderer is slow). */
function webglRenderer(): string {
  try {
    const gl = document.createElement("canvas").getContext("webgl");
    if (!gl) return "no webgl";
    const ext = gl.getExtension("WEBGL_debug_renderer_info");
    const name = ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
    gl.getExtension("WEBGL_lose_context")?.loseContext();
    return String(name).slice(0, 120);
  } catch {
    return "unknown";
  }
}

export function HandControl({ send }: { send?: (msg: unknown) => void }) {
  const sendRef = useRef(send);
  sendRef.current = send;
  const enabled = useDisplay((s) => !!s.device?.config.gestures);
  const style = useDisplay((s) => s.device?.config.gesture_cursor ?? "hand");
  const anchor = useDisplay((s) => s.device?.config.gesture_anchor ?? "index");
  const anchorRef = useRef(anchor);
  anchorRef.current = anchor;
  const holdMs = useDisplay((s) => s.device?.config.gesture_hold_ms ?? 2000);
  const holdRef = useRef(holdMs);
  holdRef.current = holdMs;
  const holo = useMemo(emitter, []);
  const lang = useDisplay((s) => s.settings?.general.language);
  const es = lang === "es";
  const control = useMediaControl();
  const controlRef = useRef(control);
  controlRef.current = control;

  const [cursor, setCursor] = useState<CursorState>({ x: 0.5, y: 0.5, visible: false, pressing: false, scrolling: false });
  const [handsIn, setHandsIn] = useState(0);
  const [hold, setHold] = useState<HoldState | null>(null);
  // Night mode resting: the screen stays black with the clock (gestures still work, unseen).
  const resting = useDisplay((s) => s.nightRest);
  const [toast, setToast] = useState<Toast | null>(null);
  const [taps, setTaps] = useState(0);

  // The cursor glides: one spring for the dot, softer ones for its trail.
  const mx = useMotionValue(0);
  const my = useMotionValue(0);
  const x = useSpring(mx, { stiffness: 900, damping: 60, mass: 0.6 });
  const y = useSpring(my, { stiffness: 900, damping: 60, mass: 0.6 });
  const tx1 = useSpring(mx, { stiffness: 260, damping: 30 });
  const ty1 = useSpring(my, { stiffness: 260, damping: 30 });
  const tx2 = useSpring(mx, { stiffness: 120, damping: 24 });
  const ty2 = useSpring(my, { stiffness: 120, damping: 24 });

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    const brain = new GestureInterpreter();
    let hover: HTMLElement | null = null;
    let smooth: P3[][] = [];
    let sliding: HTMLElement | null = null;
    let wasPressing = false;
    let velocity = 0; // scroll, px per frame (keeps gliding after the hand stops)
    let scroller: HTMLElement | null = null;
    let raf = 0;
    let toastId = 0;

    const say = (icon: React.ReactNode, label: string) => setToast({ id: ++toastId, icon, label });

    const setHover = (el: HTMLElement | null) => {
      if (el === hover) return;
      hover?.removeAttribute("data-hand-hover");
      el?.setAttribute("data-hand-hover", "");
      hover = el;
    };

    const glide = () => {
      raf = 0;
      if (!scroller || Math.abs(velocity) < 0.3) return;
      scroller.scrollTop += velocity;
      velocity *= 0.93;
      raf = requestAnimationFrame(glide);
    };

    const act = (e: GestureEvent) => {
      const st = useDisplay.getState();
      const np = nowPlaying(st.media);
      switch (e.type) {
        case "click":
          {
            const t = targetAt(e.x * innerWidth, e.y * innerHeight);
            if (t) tapAt(t.x, t.y);
            else tapAt(e.x * innerWidth, e.y * innerHeight);
          }
          setTaps((n) => n + 1);
          break;
        case "scroll": {
          const c = brain.cursor;
          const sx = c.x * innerWidth;
          const sy = c.y * innerHeight;
          const found = scrollerAt(sx, sy);
          // Hand up, the page goes up as with a finger on glass; the movement is amplified.
          const delta = -e.dy * innerHeight * 1.6;
          if (!found) {
            // Things that move themselves (the reading's text) take a wheel instead.
            document.elementFromPoint(sx, sy)?.dispatchEvent(new WheelEvent("wheel", { deltaY: delta, clientX: sx, clientY: sy, bubbles: true, cancelable: true }));
            break;
          }
          scroller = found;
          velocity = velocity * 0.5 + delta;
          if (!raf) raf = requestAnimationFrame(glide);
          break;
        }
        case "toggle":
          // Music only: a hand raised in front of a reading must not stop it (its own button does).
          if (st.panel || (st.speechCtl && voiceActive(st))) break;
          if (st.media?.active || np) {
            const playing = mediaPlaying(st.media);
            void controlRef.current("toggle");
            say(playing ? <Pause /> : <Play />, playing ? (es ? "Pausa" : "Pause") : es ? "Reproducir" : "Play");
          }
          break;
        case "next":
        case "previous":
          if (!np) break;
          void controlRef.current(e.type);
          say(e.type === "next" ? <SkipForward /> : <SkipBack />, e.type === "next" ? (es ? "Siguiente" : "Next") : es ? "Anterior" : "Previous");
          break;
        case "pause_all":
          st.speechCtl?.pause();
          if (mediaPlaying(st.media)) void controlRef.current("pause");
          say(<Pause />, es ? "Todo en pausa" : "All paused");
          break;
        case "volume": {
          if (!np) break;
          const v = Math.max(0, Math.min(100, Math.round(((np.volume ?? 50) + e.step * 8) / 2) * 2));
          void controlRef.current("volume", v);
          say(e.step > 0 ? <Volume2 /> : <Volume1 />, `${es ? "Volumen" : "Volume"} ${v}%`);
          break;
        }
        case "wake":
          // A wave: as if its name had been said.
          window.dispatchEvent(new Event("lumi:talk"));
          say(<HandIcon />, es ? "Te escucho" : "Listening");
          break;
        case "night": {
          if (!st.settings) break;
          const on = !isNight(st.settings.appearance);
          void setNight({ on });
          say(on ? <Moon /> : <Sun />, on ? (es ? "Modo noche activado" : "Night mode on") : es ? "Modo noche desactivado" : "Night mode off");
          break;
        }
        case "back":
          // A reading or a chart stays until you close it yourself (its close button, a pinch on it, or by voice).
          if (st.panel) break;
          if (st.videoFull || st.timerFull || st.screen !== "auto") {
            window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
            if (st.timerFull) st.set({ timerFull: false });
            say(<Undo2 />, es ? "Atrás" : "Back");
          }
          break;
      }
    };

    const tracker = new HandTracker((hands, t) => {
      brain.anchor = anchorRef.current;
      brain.holdMs = holdRef.current;
      brain.canDrag = (fx, fy) => draggableAt(fx * innerWidth, fy * innerHeight);
      const events = brain.frame(hands, t);
      const c = brain.cursor;
      const st = useDisplay.getState();
      if (hands.length && (st.sleeping || c.visible)) {
        // A hand in view counts as activity: the screen wakes and stays on.
        if (st.sleeping) st.set({ sleeping: false });
        window.dispatchEvent(new Event("pointermove"));
      }
      const px = c.x * innerWidth;
      const py = c.y * innerHeight;
      if (c.visible) {
        mx.set(px);
        my.set(py);
      }
      setCursor((prev) =>
        prev.visible === c.visible && prev.pressing === c.pressing && prev.scrolling === c.scrolling && prev.x === c.x && prev.y === c.y ? prev : { ...c },
      );

      // A hold being made (play / pause, back, night): a ring fills until it acts.
      const h = brain.hold;
      setHold((prev) =>
        !h
          ? null
          : prev && prev.kind === h.kind && Math.abs(prev.progress - h.progress) < 0.02 && Math.abs(prev.x - h.x) < 0.003 && Math.abs(prev.y - h.y) < 0.003
            ? prev
            : { ...h },
      );

      // What a pinch would tap lights up.
      setHover(sliding ?? (c.visible && !c.scrolling ? (targetAt(px, py)?.el ?? null) : null));

      // The hands in view, for the hologram (smoothed: the camera's points shiver a little).
      const next = hands.map((h, i) =>
        h.landmarks.map((p, j) => {
          const q = place(p);
          const old = smooth[i]?.[j];
          return old ? { x: old.x + (q.x - old.x) * 0.6, y: old.y + (q.y - old.y) * 0.6, z: old.z + (q.z - old.z) * 0.6 } : q;
        }),
      );
      holo.emit(next.map((pts, i) => ({ pts, pinch: pinchAmount(hands[i]) })));
      if (next.length !== smooth.length) {
        // A hand in view wakes a night screen at rest, so the hand is seen and can be used.
        if (next.length && useDisplay.getState().nightRest) window.dispatchEvent(new Event("lumi:wake"));
        setHandsIn(next.length);
        useDisplay.getState().set({ gestures: next.length ? "hand" : "on" });
      }
      smooth = next;

      // A pinch on a slider (the reading's timeline): hold and move to drag it, as with a finger.
      if (c.pressing && !wasPressing) {
        // the slider under the hand, or the nearest one just off it (they are thin)
        const t = targetAt(px, py);
        const el = t && (t.el.matches('[role="slider"]') || isRange(t.el)) ? t.el : null;
        if (el && t) {
          sliding = el;
          pointer(el, "pointerdown", t.x, t.y, 1);
          if (isRange(el)) setRange(el, t.x);
        }
      }
      let slid = false;
      if (sliding && c.pressing) {
        const b = sliding.getBoundingClientRect();
        const y = Math.min(b.bottom - 2, Math.max(b.top + 2, py)); // stays on the track
        pointer(sliding, "pointermove", px, y, 1);
        if (isRange(sliding)) setRange(sliding, px);
      }
      if (sliding && !c.pressing) {
        pointer(sliding, "pointerup", px, py, 0);
        sliding = null;
        slid = true;
      }
      wasPressing = c.pressing;

      (sliding || slid ? events.filter((e) => e.type !== "click" && e.type !== "scroll") : events).forEach(act);
    });

    let statsTimer = 0;
    let stuckTimer = 0;
    // Start a moment after the page settles: the language and the device arrive just after loading
    // and restart this; opening the camera, closing it and opening it again at once can hang it.
    const startTimer = window.setTimeout(() => void begin(), 1200);
    const begin = async () => {
      sendRef.current?.({ type: "gestures", event: "starting", lastError: navigator.userAgent.slice(0, 160) });
      if (!(await hasCamera())) {
        sendRef.current?.({ type: "gestures", event: "no_camera" });
        if (!cancelled) useDisplay.getState().notify(es ? "Gestos: este dispositivo no tiene cámara" : "Gestures: this device has no camera", "error");
        return;
      }
      if (cancelled) return;
      const report = (event: string, extra: Record<string, unknown> = {}) => sendRef.current?.({ type: "gestures", event, ...extra });
      // Starting can hang (a permission prompt nobody sees, a busy camera, the GPU): say where.
      stuckTimer = window.setInterval(() => report("stuck", { lastError: tracker.stage }), 20_000);
      try {
        await tracker.start();
        clearInterval(stuckTimer);
        if (cancelled) return; // started again meanwhile: that one reports
        report("started", { ...tracker.takeStats(), gpu: webglRenderer() });
        statsTimer = window.setInterval(() => report("stats", { ...tracker.takeStats() }), 15_000);
        if (!cancelled) {
          useDisplay.getState().set({ gestures: "on" });
          say(<HandIcon />, es ? "Gestos activados: muestra la mano" : "Gestures on: show your hand");
        }
      } catch (e) {
        if (cancelled) return;
        clearInterval(stuckTimer);
        const denied = (e as Error).name === "NotAllowedError";
        report("start_failed", { lastError: `${(e as Error).name}: ${(e as Error).message}`.slice(0, 200) });
        useDisplay
          .getState()
          .notify(
            denied
              ? es
                ? "Gestos: no hay permiso para usar la cámara"
                : "Gestures: camera permission denied"
              : es
                ? "Gestos: no se pudo iniciar la cámara"
                : "Gestures: the camera couldn't start",
            "error",
          );
      }
    };

    return () => {
      cancelled = true;
      clearTimeout(startTimer);
      clearInterval(statsTimer);
      clearInterval(stuckTimer);
      tracker.stop();
      cancelAnimationFrame(raf);
      setHover(null);
      setHandsIn(0);
      holo.emit([]);
      useDisplay.getState().set({ gestures: "off" });
      setCursor((c) => ({ ...c, visible: false }));
    };
  }, [enabled, es, mx, my, holo]);

  useEffect(() => {
    if (!toast) return;
    const id = window.setTimeout(() => setToast(null), 1300);
    return () => clearTimeout(id);
  }, [toast]);

  if (!enabled) return null;
  return (
    <>
      {/* Your hands, as a hologram that moves with them (the index fingertip is the pointer). */}
      {style !== "pointer" && !resting && (
        <Suspense fallback={null}>
          <HandHologram source={holo} dim={false} />
        </Suspense>
      )}
      <AnimatePresence>
        {hold && <HoldRing key={hold.kind} hold={hold} es={es} />}
      </AnimatePresence>
      <AnimatePresence>
        {toast && (
          <motion.div
            key={toast.id}
            className="pointer-events-none fixed left-1/2 top-[8vh] z-[81] flex -translate-x-1/2 items-center gap-3 rounded-full border border-white/20 bg-black/35 px-6 py-3 text-lg text-white backdrop-blur-xl [&_svg]:h-6 [&_svg]:w-6"
            initial={{ opacity: 0, y: -10, scale: 0.9 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: -6, scale: 0.96 }}
            transition={{ type: "spring", stiffness: 380, damping: 28 }}
          >
            {toast.icon}
            <span>{toast.label}</span>
          </motion.div>
        )}
      </AnimatePresence>

      <AnimatePresence>
        {cursor.visible && !resting && (style !== "hand" || handsIn === 0) && (
          <motion.div className="pointer-events-none fixed inset-0 z-[80]" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.25 }} aria-hidden>
            {/* trail */}
            <motion.div className="absolute left-0 top-0 h-5 w-5 rounded-full bg-violet-300/25 blur-[3px]" style={{ x: tx2, y: ty2, translateX: "-50%", translateY: "-50%" }} />
            <motion.div className="absolute left-0 top-0 h-6 w-6 rounded-full bg-cyan-200/30 blur-[2px]" style={{ x: tx1, y: ty1, translateX: "-50%", translateY: "-50%" }} />
            {/* cursor */}
            <motion.div className="absolute left-0 top-0" style={{ x, y }}>
              <motion.div
                className="absolute -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white/90 shadow-[0_0_22px_rgb(165_243_252/.7),inset_0_0_10px_rgb(196_181_253/.5)]"
                animate={{ width: cursor.scrolling ? 30 : cursor.pressing ? 26 : 40, height: cursor.scrolling ? 52 : cursor.pressing ? 26 : 40, backgroundColor: cursor.pressing ? "rgba(255,255,255,0.55)" : "rgba(255,255,255,0.08)" }}
                transition={{ type: "spring", stiffness: 500, damping: 30 }}
                style={{ backdropFilter: "blur(2px)" }}
              />
              <span className="absolute h-2 w-2 -translate-x-1/2 -translate-y-1/2 rounded-full bg-white shadow-[0_0_10px_white]" />
              {taps > 0 && (
                <motion.span
                  key={taps}
                  className="absolute h-10 w-10 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white"
                  initial={{ scale: 0.6, opacity: 0.9 }}
                  animate={{ scale: 2.2, opacity: 0 }}
                  transition={{ duration: 0.5 }}
                />
              )}
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>
    </>
  );
}

async function setGestures(change: { enabled?: boolean; cursor?: "hand" | "pointer" | "both"; anchor?: "index" | "palm"; hold_ms?: number }) {
  const st = useDisplay.getState();
  if (!st.device) return;
  try {
    const config = await api.post<DeviceConfig>(`/api/devices/${st.device.id}/gestures`, change);
    const dev = useDisplay.getState().device;
    if (dev) st.set({ device: { ...dev, config } });
  } catch (e) {
    st.notify((e as Error).message, "error");
  }
}

function Choice<T extends string>({ value, options, onChange }: { value: T; options: [T, string][]; onChange: (v: T) => void }) {
  return (
    <div className="grid gap-1 rounded-2xl bg-white/5 p-1" style={{ gridTemplateColumns: `repeat(${options.length}, minmax(0, 1fr))` }}>
      {options.map(([v, label]) => (
        <button
          key={v}
          type="button"
          onClick={() => onChange(v)}
          className={cn("h-10 rounded-xl px-2 text-sm font-medium transition", v === value ? "bg-white/20 text-white shadow" : "text-white/60 hover:text-white")}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

/**
 * Next to the microphone: hand gestures. Lit (and waving) while it sees a hand; a tap opens its
 * options: on / off, how your hand shows (a hologram, a pointer, both), where the pointer sits.
 */
export function GestureBadge() {
  const state = useDisplay((s) => s.gestures);
  const config = useDisplay((s) => s.device?.config);
  const es = useDisplay((s) => s.settings?.general.language) === "es";
  const [camera, setCamera] = useState(false);
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => void hasCamera().then(setCamera), []);
  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => !box.current?.contains(e.target as Node) && setOpen(false);
    window.addEventListener("pointerdown", away);
    return () => window.removeEventListener("pointerdown", away);
  }, [open]);
  if (!config || (!camera && !config.gestures)) return null;

  const on = !!config.gestures;
  const seen = state === "hand";
  const label = !on ? (es ? "Gestos desactivados" : "Gestures off") : seen ? (es ? "Mano detectada" : "Hand detected") : es ? "Gestos activados" : "Gestures on";
  return (
    <div ref={box} className="relative">
      <motion.button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="glass grid h-14 w-14 place-items-center rounded-full"
        aria-label={label}
        title={label}
        animate={
          seen
            ? { color: "rgb(165 243 252)", boxShadow: "0 0 26px rgb(165 243 252 / .65)" }
            : { color: on ? "rgba(255,255,255,0.85)" : "rgba(255,255,255,0.4)", boxShadow: "0 0 0 rgb(0 0 0 / 0)" }
        }
        transition={{ type: "spring", stiffness: 300, damping: 20 }}
      >
        <motion.span className="relative" animate={seen ? { rotate: [0, 20, -12, 16, 0], scale: 1.12 } : { rotate: 0, scale: 1 }} transition={{ duration: 0.9 }}>
          <HandIcon className="h-6 w-6" />
          {!on && <span className="absolute left-1/2 top-1/2 h-[2px] w-8 -translate-x-1/2 -translate-y-1/2 -rotate-45 rounded bg-current" />}
        </motion.span>
      </motion.button>
      <AnimatePresence>
        {open && (
          <motion.div
            className="glass absolute bottom-[calc(100%+0.75rem)] right-0 w-[min(22rem,90vw)] rounded-3xl p-5 text-white"
            initial={{ opacity: 0, y: 10, scale: 0.96 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 8, scale: 0.97 }}
            transition={{ type: "spring", stiffness: 380, damping: 30 }}
          >
            <div className="flex items-center justify-between gap-3">
              <div>
                <p className="text-lg font-semibold">{es ? "Gestos con la mano" : "Hand gestures"}</p>
                <p className="text-sm text-white/65">{label}</p>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={on}
                onClick={() => void setGestures({ enabled: !on })}
                className={cn("h-8 w-14 rounded-full p-1 transition", on ? "bg-emerald-400/80" : "bg-white/20")}
              >
                <span className={cn("block h-6 w-6 rounded-full bg-white shadow transition", on && "translate-x-6")} />
              </button>
            </div>
            {on && (
              <>
                <p className="mb-2 mt-5 text-sm text-white/70">{es ? "Cómo se ve tu mano" : "How your hand shows"}</p>
                <Choice
                  value={config.gesture_cursor ?? "hand"}
                  options={[
                    ["hand", es ? "Mano" : "Hand"],
                    ["pointer", es ? "Puntero" : "Pointer"],
                    ["both", es ? "Ambos" : "Both"],
                  ]}
                  onChange={(cursor) => void setGestures({ cursor })}
                />
                <p className="mb-2 mt-4 text-sm text-white/70">{es ? "Dónde apunta" : "Where it points"}</p>
                <Choice
                  value={config.gesture_anchor ?? "index"}
                  options={[
                    ["index", es ? "Punta del índice" : "Index fingertip"],
                    ["palm", es ? "Centro de la mano" : "Middle of the hand"],
                  ]}
                  onChange={(anchor) => void setGestures({ anchor })}
                />
                <p className="mb-2 mt-4 text-sm text-white/70">{es ? "Mano abierta quieta para pausa / play" : "Open hand held for pause / play"}</p>
                <Choice
                  value={String(config.gesture_hold_ms ?? 2000)}
                  options={[
                    ["1000", "1 s"],
                    ["1500", "1.5 s"],
                    ["2000", "2 s"],
                    ["3000", "3 s"],
                  ]}
                  onChange={(v) => void setGestures({ hold_ms: Number(v) })}
                />
                <ul className="mt-4 space-y-1 text-xs leading-relaxed text-white/55">
                  <li>{es ? "Un dedo arriba: apuntar. Dejarlo quieto 1 segundo sobre algo: tocarlo (se llena un anillo en la punta)." : "One finger up: point. Rest it on something for a second: tap it (a ring fills at the fingertip)."}</li>
                  <li>{es ? "Sobre una barra, una lista o un texto: queda agarrado, mueve el dedo para arrastrar y déjalo quieto para soltar." : "On a slider, a list or a text: it holds on; move to drag, rest to let go."}</li>
                  <li>{es ? "Pellizco (pulgar e índice): tocar al momento. Pellizco y mover: desplazar." : "Pinch (thumb and index): tap at once. Pinch and move: scroll."}</li>
                  <li>{es ? "Saludar con la mano: Nova te escucha." : "Wave your hand: Nova listens."}</li>
                  <li>{es ? `Mano abierta quieta ${(config.gesture_hold_ms ?? 2000) / 1000} s (se llena un anillo): pausa o reproduce. Deslizar: siguiente o anterior.` : `Open hand held still ${(config.gesture_hold_ms ?? 2000) / 1000} s (a ring fills): pause or play. Swipe: next or previous.`}</li>
                  <li>{es ? "Pulgar arriba o abajo: volumen. Dos manos abiertas, igual de tiempo: pausa todo." : "Thumb up or down: volume. Both hands open, as long: pause all."}</li>
                  <li>{es ? "Índice y meñique arriba, mantenido: modo noche." : "Index and little finger up, held: night mode."}</li>
                </ul>
              </>
            )}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

/** The ring that fills while a hand holds a gesture; at full it acts (and bursts away). */
function HoldRing({ hold, es }: { hold: HoldState; es: boolean }) {
  const playing = useDisplay((s) => mediaPlaying(s.media));
  if (hold.kind === "press" || hold.kind === "drag") return <PressRing hold={hold} />;
  const R = 44;
  const C = 2 * Math.PI * R;
  const icon =
    hold.kind === "back" ? <Undo2 /> : hold.kind === "night" ? <Moon /> : hold.kind === "pause_all" || playing ? <Pause /> : <Play />;
  const label =
    hold.kind === "back"
      ? es ? "Volver" : "Back"
      : hold.kind === "night"
        ? es ? "Modo noche" : "Night mode"
        : hold.kind === "pause_all"
          ? es ? "Pausar todo" : "Pause all"
          : playing
            ? es ? "Mantén para pausar" : "Hold to pause"
            : es ? "Mantén para reproducir" : "Hold to play";
  return (
    <motion.div
      className="pointer-events-none fixed z-[81] flex flex-col items-center"
      style={{ left: hold.x * innerWidth, top: hold.y * innerHeight, x: "-50%", y: "-50%" }}
      initial={{ opacity: 0, scale: 0.7 }}
      animate={{ opacity: 1, scale: 1 }}
      exit={{ opacity: 0, scale: hold.progress > 0.9 ? 1.5 : 0.8 }}
      transition={{ type: "spring", stiffness: 320, damping: 26 }}
      aria-hidden
    >
      <div className="relative grid h-28 w-28 place-items-center rounded-full bg-black/30 backdrop-blur-xl ">
        <svg className="absolute inset-0 -rotate-90" viewBox="0 0 100 100">
          <circle cx="50" cy="50" r={R} fill="none" stroke="rgba(255,255,255,0.18)" strokeWidth="5" />
          <circle
            cx="50"
            cy="50"
            r={R}
            fill="none"
            stroke="url(#hold-grad)"
            strokeWidth="5"
            strokeLinecap="round"
            strokeDasharray={C}
            strokeDashoffset={C * (1 - Math.min(1, hold.progress))}
            style={{ transition: "stroke-dashoffset 120ms linear", filter: "drop-shadow(0 0 6px rgba(140,210,255,0.9))" }}
          />
          <defs>
            <linearGradient id="hold-grad" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0%" stopColor="#7dd3fc" />
              <stop offset="100%" stopColor="#c4b5fd" />
            </linearGradient>
          </defs>
        </svg>
        <span className="text-white [&>svg]:h-9 [&>svg]:w-9">{icon}</span>
      </div>
      <span className="mt-2 rounded-full bg-black/35 px-3 py-1 text-sm text-white/90 backdrop-blur-xl">{label}</span>
    </motion.div>
  );
}

/** Around the fingertip: fills while it rests (a press at full), glows while holding on to drag. */
function PressRing({ hold }: { hold: HoldState }) {
  const R = 26;
  const C = 2 * Math.PI * R;
  const drag = hold.kind === "drag";
  return (
    <motion.div
      className="pointer-events-none fixed z-[81]"
      style={{ left: hold.x * innerWidth, top: hold.y * innerHeight, x: "-50%", y: "-50%" }}
      initial={{ opacity: 0, scale: 0.6 }}
      animate={{ opacity: 1, scale: drag ? 0.85 : 1 }}
      exit={{ opacity: 0, scale: hold.progress > 0.9 ? 1.6 : 0.7 }}
      transition={{ type: "spring", stiffness: 420, damping: 28 }}
      aria-hidden
    >
      <svg className="h-16 w-16 -rotate-90" viewBox="0 0 64 64">
        <circle cx="32" cy="32" r={R} fill={drag ? "rgba(125,211,252,0.18)" : "none"} stroke="rgba(255,255,255,0.22)" strokeWidth="3" />
        <circle
          cx="32"
          cy="32"
          r={R}
          fill="none"
          stroke={drag ? "#e0f2fe" : "#7dd3fc"}
          strokeWidth="3.5"
          strokeLinecap="round"
          strokeDasharray={C}
          strokeDashoffset={C * (1 - Math.min(1, hold.progress))}
          style={{ transition: "stroke-dashoffset 90ms linear", filter: "drop-shadow(0 0 5px rgba(140,210,255,0.95))" }}
        />
      </svg>
    </motion.div>
  );
}
