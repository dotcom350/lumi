import { AlarmClock, BellOff, Maximize2, Timer as TimerIcon, X } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import { useDisplay } from "@/lib/store";
import { useNow } from "@/lib/time";
import type { Lang, Timer } from "@/lib/types";

import { Backdrop } from "./panels/Backdrop";
import { voiceListener } from "./wake/listener";

const SHOW_ADDED_MS = 4000;
const RING_MAX_MS = 2 * 60_000;

const es = (lang: Lang) => lang === "es";
const isAlarm = (t: Timer) => t.kind === "alarm";

/** Time left on a timer: 4:59, 1:02:05. */
function left(t: Timer, now: number) {
  const s = Math.max(0, Math.round(t.ends_at - now));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}` : `${m}:${String(sec).padStart(2, "0")}`;
}

/** The real time of day the alarm rings, split so "a. m." can be drawn smaller than the numbers. */
function clockParts(t: Timer, lang: Lang, h24: boolean): [string, string] {
  const parts = new Date(t.ends_at * 1000)
    .toLocaleTimeString(es(lang) ? "es-ES" : "en-US", { hour: "numeric", minute: "2-digit", hour12: !h24 })
    .split(/\s+/);
  return [parts[0], parts.slice(1).join(" ")];
}

function clock(t: Timer, lang: Lang, h24: boolean) {
  return clockParts(t, lang, h24).join(" ").trim();
}

/** "rings in 7 h 5 min" / "suena en 7 h 5 min" (plus the day when it isn't today). */
function inText(t: Timer, now: number, lang: Lang) {
  const min = Math.max(0, Math.round((t.ends_at - now) / 60));
  const h = Math.floor(min / 60);
  const m = min % 60;
  const span = h ? `${h} h ${m} min` : `${m} min`;
  const at = new Date(t.ends_at * 1000);
  const today = new Date(now * 1000);
  const tomorrow = new Date(today.getTime() + 86_400_000);
  const same = (a: Date, b: Date) => a.toDateString() === b.toDateString();
  const day = same(at, today)
    ? es(lang) ? "hoy" : "today"
    : same(at, tomorrow)
      ? es(lang) ? "mañana" : "tomorrow"
      : at.toLocaleDateString(es(lang) ? "es-ES" : "en-US", { weekday: "long", day: "numeric", month: "long" });
  return es(lang) ? `${day} · suena en ${span}` : `${day} · rings in ${span}`;
}

function Kind({ t, className }: { t: Timer; className: string }) {
  return isAlarm(t) ? <AlarmClock className={`${className} text-amber-300`} /> : <TimerIcon className={`${className} text-sky-300`} />;
}

const kindName = (t: Timer, lang: Lang) => (isAlarm(t) ? (es(lang) ? "Alarma" : "Alarm") : es(lang) ? "Temporizador" : "Timer");
const cancel = (id: string) => api.del(`/api/timers/${id}`).catch(() => undefined);

/**
 * Timers and alarms on screen: a new one shows big for a moment, then stays in a corner on every
 * screen (tap it, or ask, for full screen); one that goes off rings full screen.
 */
export function TimersOverlay({ lang, corner }: { lang: Lang; corner: boolean }) {
  const timers = useDisplay((s) => s.timers);
  const added = useDisplay((s) => s.timerAdded);
  const ringing = useDisplay((s) => s.ringing);
  const full = useDisplay((s) => s.timerFull);
  const h24 = useDisplay((s) => s.settings?.general.clock_format === "24h");
  const set = useDisplay((s) => s.set);
  const now = useNow("second").getTime() / 1000;
  const [big, setBig] = useState<string | null>(null);

  useEffect(() => {
    if (!added) return;
    setBig(added);
    const id = window.setTimeout(() => {
      setBig(null);
      set({ timerAdded: null });
    }, SHOW_ADDED_MS);
    return () => clearTimeout(id);
  }, [added, set]);

  // Nothing left to show: the full screen view closes by itself.
  useEffect(() => {
    if (full && timers.length === 0 && !ringing) set({ timerFull: false });
  }, [full, timers.length, ringing, set]);

  const bigTimer = big && !full ? timers.find((t) => t.id === big) : undefined;

  return (
    <>
      {corner && !full && timers.length > 0 && !ringing && (
        <div className="pointer-events-none fixed right-[max(1rem,env(safe-area-inset-right))] top-[max(1rem,env(safe-area-inset-top))] z-40 flex flex-col items-end gap-2">
          {timers.slice(0, 4).map((t) =>
            t.id === big ? null : (
              <div
                key={t.id}
                className="pointer-events-auto flex items-center gap-2 rounded-full border border-white/15 bg-black/75 py-1.5 pl-3 pr-1.5 text-white shadow-lg backdrop-blur-md"
              >
                <button type="button" onClick={() => set({ timerFull: true })} className="flex items-center gap-2" aria-label={es(lang) ? "Pantalla completa" : "Full screen"}>
                  <Kind t={t} className="h-5 w-5" />
                  {t.label && <span className="max-w-[9rem] truncate text-base text-white/80">{t.label}</span>}
                  <span className="tabular text-2xl font-bold tracking-tight">{isAlarm(t) ? clock(t, lang, h24) : left(t, now)}</span>
                </button>
                <button type="button" aria-label={es(lang) ? "Cancelar" : "Cancel"} onClick={() => cancel(t.id)} className="grid h-9 w-9 place-items-center rounded-full text-white/60 hover:bg-white/10">
                  <X className="h-4 w-4" />
                </button>
              </div>
            ),
          )}
        </div>
      )}

      <AnimatePresence>
        {bigTimer && !ringing && (
          <motion.div
            key={bigTimer.id}
            className="pointer-events-none fixed inset-0 z-[55] grid place-items-center"
            initial={{ opacity: 0, scale: 0.85 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, scale: 0.9 }}
            transition={{ type: "spring", stiffness: 260, damping: 26 }}
          >
            <div className="flex flex-col items-center gap-3 rounded-[2.5rem] border border-white/15 bg-black/85 px-16 py-10 text-center text-white shadow-2xl backdrop-blur-xl">
              <span className="flex items-center gap-2 text-xl text-white/80">
                <Kind t={bigTimer} className="h-7 w-7" />
                {kindName(bigTimer, lang)}
                {bigTimer.label && <span className="text-white">· {bigTimer.label}</span>}
              </span>
              <BigNumber t={bigTimer} now={now} lang={lang} h24={h24} size="text-[clamp(5rem,18vmin,11rem)]" />
              {isAlarm(bigTimer) && <span className="text-xl text-amber-200/90">{inText(bigTimer, now, lang)}</span>}
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      <AnimatePresence>
        {full && timers.length > 0 && <FullScreen timers={timers} now={now} lang={lang} h24={h24} onClose={() => set({ timerFull: false })} />}
      </AnimatePresence>

      <AnimatePresence>{ringing && <Ringing key={ringing.id} timer={ringing} lang={lang} h24={h24} />}</AnimatePresence>
    </>
  );
}

/** A timer's real countdown, or the real time of day an alarm rings: large, white on black. */
function BigNumber({ t, now, lang, h24, size }: { t: Timer; now: number; lang: Lang; h24: boolean; size: string }) {
  if (!isAlarm(t)) return <span className={`tabular ${size} font-bold leading-none tracking-tight text-white`}>{left(t, now)}</span>;
  const [time, suffix] = clockParts(t, lang, h24);
  return (
    <span className={`tabular ${size} font-bold leading-none tracking-tight text-white`}>
      {time}
      {suffix && <span className="ml-[0.15em] text-[0.35em] font-semibold text-white/70">{suffix}</span>}
    </span>
  );
}

/** Full screen: the next one to go off huge, the others below; stays until closed or all are done. */
function FullScreen({ timers, now, lang, h24, onClose }: { timers: Timer[]; now: number; lang: Lang; h24: boolean; onClose: () => void }) {
  const [main, ...rest] = [...timers].sort((a, b) => a.ends_at - b.ends_at);
  const progress = isAlarm(main) ? null : Math.min(1, Math.max(0, 1 - (main.ends_at - now) / Math.max(1, main.duration_s)));

  return (
    <motion.div
      className="fixed inset-0 z-[65] flex flex-col text-white"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      role="dialog"
      aria-label={es(lang) ? "Temporizadores" : "Timers"}
    >
      <Backdrop dim={0.5} />
      <div className="relative flex items-center justify-between px-[max(1.5rem,env(safe-area-inset-left))] pt-[max(1.25rem,env(safe-area-inset-top))]">
        <span className="flex items-center gap-3 text-[clamp(1.25rem,3.5vmin,2rem)] text-white/80">
          <Kind t={main} className="h-[1.2em] w-[1.2em]" />
          {kindName(main, lang)}
          {main.label && <span className="font-semibold text-white">· {main.label}</span>}
        </span>
        <div className="flex gap-2">
          <button type="button" onClick={() => cancel(main.id)} className="rounded-full border border-white/25 px-5 py-2.5 text-lg text-white/85 hover:bg-white/10">
            {es(lang) ? "Cancelar" : "Cancel"}
          </button>
          <button type="button" onClick={onClose} aria-label={es(lang) ? "Cerrar" : "Close"} className="grid h-12 w-12 place-items-center rounded-full bg-white/10 hover:bg-white/20">
            <X className="h-6 w-6" />
          </button>
        </div>
      </div>

      <div className="relative flex flex-1 flex-col items-center justify-center gap-6 px-6">
        <BigNumber t={main} now={now} lang={lang} h24={h24} size="text-[clamp(7rem,32vmin,26rem)]" />
        {progress != null ? (
          <div className="h-3 w-[min(80vw,60rem)] overflow-hidden rounded-full bg-white/15">
            <div className="h-full rounded-full bg-sky-400 transition-[width] duration-1000 ease-linear" style={{ width: `${progress * 100}%` }} />
          </div>
        ) : (
          <span className="text-[clamp(1.25rem,4vmin,2.25rem)] text-amber-200/90">{inText(main, now, lang)}</span>
        )}
      </div>

      {rest.length > 0 ? (
        <div className="relative flex flex-wrap justify-center gap-3 px-6 pb-[max(1.5rem,env(safe-area-inset-bottom))]">
          {rest.slice(0, 4).map((t) => (
            <div key={t.id} className="flex items-center gap-3 rounded-2xl border border-white/15 bg-white/5 py-3 pl-4 pr-2">
              <Kind t={t} className="h-6 w-6" />
              {t.label && <span className="max-w-[10rem] truncate text-lg text-white/80">{t.label}</span>}
              <span className="tabular text-4xl font-bold tracking-tight">{isAlarm(t) ? clock(t, lang, h24) : left(t, now)}</span>
              <button type="button" onClick={() => cancel(t.id)} aria-label={es(lang) ? "Cancelar" : "Cancel"} className="grid h-10 w-10 place-items-center rounded-full text-white/60 hover:bg-white/10">
                <X className="h-5 w-5" />
              </button>
            </div>
          ))}
        </div>
      ) : (
        <p className="relative flex items-center justify-center gap-2 pb-[max(1.5rem,env(safe-area-inset-bottom))] text-base text-white/45">
          <Maximize2 className="h-4 w-4" /> {es(lang) ? "Di «cierra el temporizador» o toca la X" : "Say “close the timer” or tap X"}
        </p>
      )}
    </motion.div>
  );
}

/** A timer or alarm going off: full screen, a repeating tone, Stop (and Snooze for alarms). */
function Ringing({ timer, lang, h24 }: { timer: Timer; lang: Lang; h24: boolean }) {
  const set = useDisplay((s) => s.set);
  const stop = () => set({ ringing: null });
  const alarm = isAlarm(timer);

  useEffect(() => {
    // The microphone's context is already allowed to play (no tap needed); else a new one.
    let own: AudioContext | null = null;
    const ctx = voiceListener.audioContext ?? (own = new AudioContext());
    const out = ctx.createGain();
    out.gain.value = 0.35;
    out.connect(ctx.destination);
    const ring = () => {
      if (ctx.state !== "running") void ctx.resume().catch(() => undefined);
      const t0 = ctx.currentTime + 0.02;
      // Two short rising pairs, like a bedside alarm; timers a softer single pair.
      const notes = alarm ? [880, 1175, 880, 1175] : [988, 1319];
      notes.forEach((f, i) => {
        const o = ctx.createOscillator();
        const g = ctx.createGain();
        o.type = "sine";
        o.frequency.value = f;
        const at = t0 + i * 0.18;
        g.gain.setValueAtTime(0, at);
        g.gain.linearRampToValueAtTime(1, at + 0.015);
        g.gain.exponentialRampToValueAtTime(0.001, at + 0.16);
        o.connect(g).connect(out);
        o.start(at);
        o.stop(at + 0.17);
      });
    };
    ring();
    const every = window.setInterval(ring, alarm ? 1300 : 1600);
    const giveUp = window.setTimeout(stop, RING_MAX_MS);
    return () => {
      clearInterval(every);
      clearTimeout(giveUp);
      out.disconnect();
      if (own) void own.close().catch(() => undefined);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [timer.id]);

  const snooze = () => {
    void api.post("/api/timers/snooze", { minutes: 5, label: timer.label }).catch(() => undefined);
    stop();
  };

  return (
    <motion.div
      className="fixed inset-0 z-[70] grid place-items-center"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      role="alertdialog"
      aria-label={alarm ? "Alarm" : "Timer"}
      onClick={stop}
    >
      <Backdrop dim={0.6} />
      <div className="relative flex flex-col items-center gap-8 text-center text-white" onClick={(e) => e.stopPropagation()}>
        <motion.div
          className={`grid h-36 w-36 place-items-center rounded-full ${alarm ? "bg-amber-400/25 text-amber-200" : "bg-sky-400/25 text-sky-200"}`}
          animate={{ scale: [1, 1.12, 1] }}
          transition={{ duration: 1.2, repeat: Infinity }}
        >
          {alarm ? <AlarmClock className="h-16 w-16" /> : <TimerIcon className="h-16 w-16" />}
        </motion.div>
        <div>
          {alarm ? (
            <BigNumber t={timer} now={0} lang={lang} h24={h24} size="text-[clamp(5rem,20vmin,13rem)]" />
          ) : (
            <p className="text-[clamp(3rem,10vmin,6rem)] font-bold leading-tight">{es(lang) ? "¡Tiempo!" : "Time's up!"}</p>
          )}
          <p className="mt-3 text-[clamp(1.25rem,4vmin,2.25rem)] text-white/80">
            {timer.label || (alarm ? (es(lang) ? "Alarma" : "Alarm") : es(lang) ? "Temporizador terminado" : "Timer finished")}
          </p>
        </div>
        <div className="flex gap-3">
          <button type="button" onClick={stop} className="flex items-center gap-2 rounded-full bg-white px-10 py-5 text-xl font-semibold text-black">
            <BellOff className="h-6 w-6" /> {es(lang) ? "Detener" : "Stop"}
          </button>
          {alarm && (
            <button type="button" onClick={snooze} className="rounded-full border border-white/30 px-7 py-5 text-xl text-white">
              {es(lang) ? "5 min más" : "Snooze 5 min"}
            </button>
          )}
        </div>
        <p className="text-base text-white/50">{es(lang) ? "O di: «para la alarma»" : "Or say: “stop the alarm”"}</p>
      </div>
    </motion.div>
  );
}
