import { Hand as HandIcon, Moon, Pause, Play, SkipBack, SkipForward, Sun, Undo2, Volume1, Volume2 } from "lucide-react";
import { AnimatePresence, motion, useMotionValue, useSpring } from "motion/react";
import { useEffect, useRef, useState } from "react";

import { mediaPlaying, useDisplay, voiceActive } from "@/lib/store";

import { isNight } from "@/lib/appearance";

import { nowPlaying, useMediaControl } from "../media";
import { setNight } from "../NightControl";
import { type CursorState, type GestureEvent, GestureInterpreter } from "./hands";
import { hasCamera, HandTracker } from "./tracker";

const DWELL_MS = 1300; // holding the cursor still on a button taps it
const INTERACTIVE = 'button, a[href], [role="button"], [role="slider"], [role="switch"], [role="tab"], input, select, label';

/** Where a tap would land: the button (or link…) under the point, if any. */
function targetAt(x: number, y: number): HTMLElement | null {
  const el = document.elementFromPoint(x, y) as HTMLElement | null;
  return (el?.closest(INTERACTIVE) as HTMLElement | null) ?? null;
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

interface Toast {
  id: number;
  icon: React.ReactNode;
  label: string;
}

/**
 * Hand gestures with the camera (Admin > Devices > Hand gestures): a cursor that follows your
 * finger, taps, smooth scrolling, and media controls. See ./hands.ts for the gestures.
 */
export function HandControl() {
  const enabled = useDisplay((s) => !!s.device?.config.gestures);
  const lang = useDisplay((s) => s.settings?.general.language);
  const es = lang === "es";
  const control = useMediaControl();
  const controlRef = useRef(control);
  controlRef.current = control;

  const [cursor, setCursor] = useState<CursorState>({ x: 0.5, y: 0.5, visible: false, pressing: false, scrolling: false });
  const [dwell, setDwell] = useState(0);
  const [toast, setToast] = useState<Toast | null>(null);
  const [tracking, setTracking] = useState(false);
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
    let dwellOn: HTMLElement | null = null;
    let dwellSince = 0;
    let dwellDone = false;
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
          tapAt(e.x * innerWidth, e.y * innerHeight);
          setTaps((n) => n + 1);
          break;
        case "scroll": {
          const c = brain.cursor;
          scroller = scrollerAt(c.x * innerWidth, c.y * innerHeight) ?? scroller;
          // Hand up, the page goes up as with a finger on glass; the movement is amplified.
          velocity = velocity * 0.5 + -e.dy * innerHeight * 1.6;
          if (!raf) raf = requestAnimationFrame(glide);
          break;
        }
        case "toggle":
          // The reading's voice first, then what plays.
          if (st.speechCtl && voiceActive(st)) {
            if (st.speech.paused) st.speechCtl.resume();
            else st.speechCtl.pause();
            say(st.speech.paused ? <Play /> : <Pause />, st.speech.paused ? (es ? "Continuar" : "Resume") : es ? "Pausa" : "Pause");
          } else if (st.media?.active || np) {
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
        case "night": {
          if (!st.settings) break;
          const on = !isNight(st.settings.appearance);
          void setNight({ on });
          say(on ? <Moon /> : <Sun />, on ? (es ? "Modo noche activado" : "Night mode on") : es ? "Modo noche desactivado" : "Night mode off");
          break;
        }
        case "back":
          if (st.panel || st.videoFull || st.timerFull || st.screen !== "auto") {
            window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
            if (st.timerFull) st.set({ timerFull: false });
            say(<Undo2 />, es ? "Atrás" : "Back");
          }
          break;
      }
    };

    const tracker = new HandTracker((hands, t) => {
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

      // Hover glow, and a tap after holding still on a button.
      const target = c.visible && !c.scrolling ? targetAt(px, py) : null;
      setHover(target);
      if (target !== dwellOn) {
        dwellOn = target;
        dwellSince = t;
        dwellDone = false;
      }
      if (target && !dwellDone && !c.pressing) {
        const p = Math.min(1, (t - dwellSince) / DWELL_MS);
        setDwell(p > 0.25 ? p : 0);
        if (p >= 1) {
          dwellDone = true;
          setDwell(0);
          tapAt(px, py);
          setTaps((n) => n + 1);
        }
      } else setDwell(0);
      if (events.some((e) => e.type === "click")) dwellDone = true;

      events.forEach(act);
    });

    void (async () => {
      if (!(await hasCamera())) {
        if (!cancelled) useDisplay.getState().notify(es ? "Gestos: este dispositivo no tiene cámara" : "Gestures: this device has no camera", "error");
        return;
      }
      if (cancelled) return;
      try {
        await tracker.start();
        if (!cancelled) setTracking(true);
      } catch (e) {
        if (cancelled) return;
        const denied = (e as Error).name === "NotAllowedError";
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
    })();

    return () => {
      cancelled = true;
      tracker.stop();
      cancelAnimationFrame(raf);
      setHover(null);
      setTracking(false);
      setCursor((c) => ({ ...c, visible: false }));
    };
  }, [enabled, es, mx, my]);

  useEffect(() => {
    if (!toast) return;
    const id = window.setTimeout(() => setToast(null), 1300);
    return () => clearTimeout(id);
  }, [toast]);

  if (!enabled) return null;
  const R = 22;
  const C = 2 * Math.PI * R;
  return (
    <>
      {/* The camera is on: a small hand at the corner (and the gesture just recognised). */}
      {tracking && (
        <div className="pointer-events-none fixed left-4 top-4 z-[79] grid h-8 w-8 place-items-center rounded-full bg-black/25 text-white/50 backdrop-blur-md" aria-hidden>
          <HandIcon className="h-4 w-4" />
        </div>
      )}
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
        {cursor.visible && (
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
              {dwell > 0 && (
                <svg className="absolute -translate-x-1/2 -translate-y-1/2" width={2 * R + 8} height={2 * R + 8} viewBox={`0 0 ${2 * R + 8} ${2 * R + 8}`}>
                  <circle cx={R + 4} cy={R + 4} r={R} fill="none" stroke="rgb(165 243 252)" strokeWidth={3} strokeLinecap="round" strokeDasharray={C} strokeDashoffset={C * (1 - dwell)} transform={`rotate(-90 ${R + 4} ${R + 4})`} />
                </svg>
              )}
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
