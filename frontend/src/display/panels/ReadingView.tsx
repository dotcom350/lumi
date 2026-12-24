import { X } from "lucide-react";
import { motion, useReducedMotion } from "motion/react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import { useDisplay, voiceActive } from "@/lib/store";
import type { ReadingPanel } from "@/lib/types";

import { align, fold } from "./align";
import { Backdrop } from "./Backdrop";
import { SpeechBar } from "./SpeechBar";

const BRIGHT = 9; // words behind the voice that still glow
const REVEAL_AFTER_MS = 2500; // the voice stopped but words are still hidden (said differently): show the rest

interface Word {
  text: string;
  key: string;
  index: number; // in reading order across the main text and the sections
}

/** Did the voice name the reference ("Is. 53:5" -> "Isaías 53:5", "Isaías cincuenta y tres")? Its book's
 *  first letters, or its first number, in what has been said. */
function mentions(reference: string, said: string): boolean {
  const spoken = said.split(/\s+/).map(fold).filter(Boolean);
  const ref = reference.split(/[\s.:,;-]+/).map(fold).filter(Boolean);
  const book = ref.find((w) => /^\p{L}/u.test(w));
  const num = ref.find((w) => /^\d+$/.test(w));
  if (book && spoken.some((w) => w.length >= book.length && w.startsWith(book.slice(0, Math.max(2, Math.min(book.length, 4)))))) return true;
  return !!num && spoken.includes(num);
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
  const speaking = useDisplay(voiceActive);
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

  // Only replies from when this panel opened on count. The position only moves forward while the
  // voice reads; going back on the timeline (less said than before) starts it again from there.
  const startTurn = useRef(speech.turn);
  const lastText = useRef("");
  const [read, setRead] = useState(0);
  useEffect(() => {
    startTurn.current = useDisplay.getState().speech.turn;
    lastText.current = "";
    setRead(0);
  }, [panel.id]);
  useEffect(() => {
    if (speech.turn < startTurn.current) return;
    const n = align(target, speech.text);
    const back = speech.text.length < lastText.current.length;
    lastText.current = speech.text;
    setRead((r) => (back ? n : Math.max(r, n)));
    if (back) setRevealed(false);
  }, [speech.text, speech.turn, target]);

  // Nothing shows until the voice starts; the words then appear as they are read.
  const voiceStarted = speech.turn >= startTurn.current && speech.text.trim().length > 0;
  const [revealed, setRevealed] = useState(false);
  useEffect(() => setRevealed(false), [panel.id]);
  useEffect(() => {
    if (!voiceStarted || speaking || revealed) return;
    const id = window.setTimeout(() => setRevealed(true), REVEAL_AFTER_MS);
    return () => clearTimeout(id);
  }, [voiceStarted, speaking, revealed]);
  const done = read >= target.length;
  const allClear = done || revealed;
  // The passage's name is being said (the voice has started, the text itself not yet): show it big.
  const heroRef = !!panel.reference && voiceStarted && read === 0 && !allClear && mentions(panel.reference, speech.text);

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

  // You can move the text yourself (finger, mouse wheel, or a hand: pinch and move up or down);
  // a few seconds after you let go it follows the voice again.
  const [manual, setManual] = useState<number | null>(null);
  const lastTouch = useRef(0);
  const drag = useRef<{ start: number; base: number } | null>(null);
  const scrollTo = (next: number) => {
    const vp = viewport.current;
    const box = content.current;
    if (!vp || !box || box.scrollHeight <= vp.clientHeight) return;
    lastTouch.current = Date.now();
    setManual(Math.max(vp.clientHeight - box.scrollHeight - 24, Math.min(0, next)));
  };
  useEffect(() => {
    if (manual == null) return;
    const id = window.setInterval(() => {
      if (!drag.current && Date.now() - lastTouch.current > 8000) setManual(null);
    }, 1000);
    return () => clearInterval(id);
  }, [manual]);
  useEffect(() => {
    const vp = viewport.current;
    if (!vp) return;
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      scrollTo((manualRef.current ?? yRef.current) - e.deltaY);
    };
    vp.addEventListener("wheel", wheel, { passive: false });
    return () => vp.removeEventListener("wheel", wheel);
  });
  const manualRef = useRef(manual);
  manualRef.current = manual;
  const yRef = useRef(y);
  yRef.current = y;
  const shownY = manual ?? y;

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
    // Not read yet: hidden; the next couple of words start to fade in just before their turn.
    const ahead = w.index - read;
    if (read > 0 && ahead < 2) return { opacity: ahead === 0 ? 0.35 : 0.15, filter: reduced ? undefined : "blur(4px)" };
    return { opacity: 0, filter: reduced ? undefined : "blur(8px)" };
  };

  const words = (list: Word[]) =>
    list.map((w) => (
      <span key={w.index} ref={w.index === Math.max(0, read - 1) ? active : undefined} className="reading-word" style={style(w)}>
        {w.text}{" "}
      </span>
    ));

  const progress = target.length ? read / target.length : null;

  return (
    <motion.div className="fixed inset-0 z-[55] text-white" exit={{ opacity: 1 }} transition={{ duration: 0.6 }} role="dialog" aria-label={panel.title}>
      <Backdrop dim={0.42} blur={44} glow={["rgb(56 189 248 / .30)", "rgb(167 139 250 / .32)"]} grain />
      <motion.div className="absolute inset-0 flex flex-col" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 0.6 }}>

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
        onPointerDown={(e) => {
          drag.current = { start: e.clientY, base: manual ?? y };
        }}
        onPointerMove={(e) => drag.current && e.buttons && scrollTo(drag.current.base + (e.clientY - drag.current.start))}
        onPointerUp={() => (drag.current = null)}
        onPointerCancel={() => (drag.current = null)}
        data-hand-scroll
        className="relative mx-auto w-full max-w-[min(64rem,88vw)] flex-1 touch-none overflow-hidden"
        style={{ maskImage: "linear-gradient(to bottom, transparent, black 9%, black 88%, transparent)", WebkitMaskImage: "linear-gradient(to bottom, transparent, black 9%, black 88%, transparent)" }}
      >
        {/* When the voice names the passage ("Isaías 53:5"), it shows big in the middle, then settles
            above the text as the reading of the text begins. */}
        {panel.reference && heroRef && (
          <div className="pointer-events-none absolute inset-0 z-10 grid place-items-center">
            <motion.p
              layoutId={`ref-${panel.id}`}
              className="text-center text-[clamp(3rem,12vmin,9rem)] font-semibold leading-none tracking-[-0.02em] text-violet-50"
              style={{ textShadow: "0 0 60px rgb(196 181 253 / .85), 0 0 18px rgb(165 243 252 / .6)" }}
              initial={{ opacity: 0, scale: 0.85, filter: "blur(12px)" }}
              animate={{ opacity: 1, scale: 1, filter: "blur(0px)" }}
              transition={{ type: "spring", stiffness: 120, damping: 20 }}
            >
              {panel.reference}
            </motion.p>
          </div>
        )}
        <motion.div
          ref={content}
          className="px-2 py-[6vh]"
          animate={{ y: shownY }}
          transition={manual != null ? { type: "spring", stiffness: 260, damping: 34 } : { type: "spring", stiffness: 60, damping: 20, mass: 1 }}
        >
          {panel.reference && !heroRef && (
            <motion.p
              layoutId={`ref-${panel.id}`}
              className="mb-4 w-fit text-[clamp(1.1rem,3vmin,1.8rem)] font-semibold text-violet-100"
              style={{ textShadow: "0 0 22px rgb(196 181 253 / .7)" }}
              initial={{ opacity: 0 }}
              animate={{ opacity: voiceStarted || allClear ? 1 : 0 }}
              transition={{ type: "spring", stiffness: 120, damping: 20 }}
            >
              {panel.reference}
            </motion.p>
          )}
          <p className="text-[clamp(1.9rem,6.2vmin,4.6rem)] font-medium leading-[1.16] tracking-[-0.01em] text-white/90">{words(blocks.main)}</p>
          {blocks.sections.map((s) => (
            <section key={s.label} className="mt-[5vh]">
              <motion.span
                className="mb-4 inline-block rounded-full border border-white/25 px-5 py-1.5 text-[clamp(0.7rem,1.6vmin,0.95rem)] uppercase tracking-[0.35em] text-white/80"
                animate={{ opacity: allClear || read >= (s.words[0]?.index ?? 0) ? 1 : 0 }}
                transition={{ duration: 0.8 }}
              >
                {s.label}
              </motion.span>
              <p className="text-[clamp(1.25rem,3.6vmin,2.5rem)] leading-[1.4] text-white/85">{words(s.words)}</p>
            </section>
          ))}
        </motion.div>
      </div>

      <footer className="relative pb-[max(1.75rem,env(safe-area-inset-bottom))] pt-3">
        <SpeechBar progress={progress} />
      </footer>
      </motion.div>
    </motion.div>
  );
}
