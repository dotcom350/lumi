import { X } from "lucide-react";
import { motion, useReducedMotion } from "motion/react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { useDisplay } from "@/lib/store";
import type { ReadingPanel } from "@/lib/types";

import { align, fold } from "./align";
import { Backdrop } from "./Backdrop";
import { SpeechBar } from "./SpeechBar";

const BRIGHT = 9; // words behind the voice that still glow
const REVEAL_AFTER_MS = 6000; // no voice at all by then (speech off, a hiccup): show the whole text clearly

interface Word {
  text: string;
  key: string;
  index: number; // in reading order across the main text and the sections
}

function split(text: string, start: number): Word[] {
  return text
    .split(/\s+/)
    .filter(Boolean)
    .map((w, i) => ({ text: w, key: fold(w), index: start + i }));
}

/**
 * A skill read aloud, full screen: the words light up as the assistant says them, the ones already
 * read fade back, the ones to come stay blurred until their turn, and the text scrolls by itself so
 * the passage being read stays in the middle.
 */
export function ReadingView({ panel, onClose }: { panel: ReadingPanel; onClose: () => void }) {
  const speech = useDisplay((s) => s.speech);
  const reduced = useReducedMotion() || document.documentElement.classList.contains("lite");

  const blocks = useMemo(() => {
    const main = split(panel.text, 0);
    let next = main.length;
    const sections = panel.sections.map((s) => {
      const words = split(s.text, next);
      next += words.length;
      return { label: s.label, words };
    });
    return { main, sections, all: [...main, ...sections.flatMap((s) => s.words)] };
  }, [panel]);
  const target = useMemo(() => blocks.all.map((w) => w.key), [blocks]);

  // Only replies from when this panel opened on count; the position never moves back.
  const startTurn = useRef(speech.turn);
  const [read, setRead] = useState(0);
  useEffect(() => {
    startTurn.current = useDisplay.getState().speech.turn;
    setRead(0);
  }, [panel.id]);
  useEffect(() => {
    if (speech.turn < startTurn.current) return;
    const n = align(target, speech.text);
    setRead((r) => Math.max(r, n));
  }, [speech.text, speech.turn, target]);

  const [revealed, setRevealed] = useState(false);
  useEffect(() => {
    setRevealed(false);
    const id = window.setTimeout(() => setRevealed(true), REVEAL_AFTER_MS);
    return () => clearTimeout(id);
  }, [panel.id]);
  const voiceStarted = read > 0;
  const done = read >= target.length;
  const allClear = done || (revealed && !voiceStarted);

  // Keep the word being read in the middle of the screen.
  const viewport = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const active = useRef<HTMLSpanElement>(null);
  const [y, setY] = useState(0);
  useLayoutEffect(() => {
    const vp = viewport.current;
    const el = active.current;
    const box = content.current;
    if (!vp || !box) return;
    const fits = box.scrollHeight <= vp.clientHeight;
    if (fits || !el) return setY(fits ? (vp.clientHeight - box.scrollHeight) / 2 : 0);
    const center = vp.clientHeight * 0.42;
    const top = el.offsetTop + el.offsetHeight / 2;
    const min = vp.clientHeight - box.scrollHeight - 24;
    setY(Math.max(min, Math.min(0, center - top)));
  }, [read, blocks]);

  const style = (w: Word): React.CSSProperties => {
    if (allClear) return { opacity: w.index < read ? 0.92 : 0.85 };
    if (w.index < read) {
      const behind = read - 1 - w.index;
      if (behind < BRIGHT) {
        const glow = 1 - behind / BRIGHT;
        return {
          opacity: 1,
          color: "#fff",
          textShadow: reduced ? undefined : `0 0 ${18 * glow}px rgb(165 243 252 / ${0.55 * glow}), 0 0 ${42 * glow}px rgb(196 181 253 / ${0.45 * glow})`,
        };
      }
      return { opacity: Math.max(0.34, 0.8 - (behind - BRIGHT) * 0.025), color: "#d4d4e0" };
    }
    const ahead = w.index - read;
    if (ahead < 3) return { opacity: 0.6, filter: reduced ? undefined : "blur(1.5px)" };
    return { opacity: reduced ? 0.22 : 0.32, filter: reduced ? undefined : "blur(7px)" };
  };

  const words = (list: Word[]) =>
    list.map((w) => (
      <span key={w.index} ref={w.index === Math.max(0, read - 1) ? active : undefined} className="reading-word" style={style(w)}>
        {w.text}{" "}
      </span>
    ));

  const progress = target.length ? read / target.length : null;

  return (
    <motion.div
      className="fixed inset-0 z-[55] flex flex-col text-white"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      transition={{ duration: 0.6 }}
      role="dialog"
      aria-label={panel.title}
    >
      <Backdrop dim={0.84} glow={["rgb(56 189 248 / .30)", "rgb(167 139 250 / .32)"]} grain />

      <header className="relative flex flex-col items-center gap-2 px-16 pt-[max(1.75rem,env(safe-area-inset-top))] text-center">
        <motion.h1
          className="text-[clamp(0.85rem,2.1vmin,1.15rem)] font-medium uppercase tracking-[0.55em] text-white/85"
          initial={{ opacity: 0, letterSpacing: "0.2em" }}
          animate={{ opacity: 1, letterSpacing: "0.55em" }}
          transition={{ duration: 1.2, ease: "easeOut" }}
        >
          {panel.title}
        </motion.h1>
        {panel.subtitle && (
          <motion.p className="text-[clamp(0.85rem,2vmin,1.1rem)] tracking-[0.12em] text-white/60" initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 0.4 }}>
            {panel.subtitle}
          </motion.p>
        )}
        <button
          type="button"
          onClick={onClose}
          aria-label="Cerrar"
          className="absolute right-[max(1.25rem,env(safe-area-inset-right))] top-[max(1.25rem,env(safe-area-inset-top))] grid h-12 w-12 place-items-center rounded-full text-white/70 transition hover:bg-white/10 hover:text-white"
        >
          <X className="h-7 w-7" strokeWidth={1.5} />
        </button>
      </header>

      <div
        ref={viewport}
        className="relative mx-auto w-full max-w-[min(64rem,88vw)] flex-1 overflow-hidden"
        style={{ maskImage: "linear-gradient(to bottom, transparent, black 9%, black 88%, transparent)", WebkitMaskImage: "linear-gradient(to bottom, transparent, black 9%, black 88%, transparent)" }}
      >
        <motion.div ref={content} className="px-2 py-[6vh]" animate={{ y }} transition={{ type: "spring", stiffness: 60, damping: 20, mass: 1 }}>
          {panel.reference && (
            <motion.p
              className="mb-4 text-[clamp(1.1rem,3vmin,1.8rem)] font-semibold text-violet-100"
              style={{ textShadow: "0 0 22px rgb(196 181 253 / .7)" }}
              initial={{ opacity: 0, x: -12 }}
              animate={{ opacity: 1, x: 0 }}
              transition={{ delay: 0.3, duration: 0.8 }}
            >
              {panel.reference}
            </motion.p>
          )}
          <p className="text-[clamp(1.9rem,6.2vmin,4.6rem)] font-medium leading-[1.16] tracking-[-0.01em] text-white/90">{words(blocks.main)}</p>
          {blocks.sections.map((s) => (
            <section key={s.label} className="mt-[5vh]">
              <span className="mb-4 inline-block rounded-full border border-white/25 px-5 py-1.5 text-[clamp(0.7rem,1.6vmin,0.95rem)] uppercase tracking-[0.35em] text-white/80">
                {s.label}
              </span>
              <p className="text-[clamp(1.25rem,3.6vmin,2.5rem)] leading-[1.4] text-white/85">{words(s.words)}</p>
            </section>
          ))}
        </motion.div>
      </div>

      <footer className="relative pb-[max(1.75rem,env(safe-area-inset-bottom))] pt-3">
        <SpeechBar progress={progress} />
      </footer>
    </motion.div>
  );
}
