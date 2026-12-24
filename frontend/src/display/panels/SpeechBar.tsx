import { Pause, Play } from "lucide-react";
import { motion } from "motion/react";
import { useEffect, useRef, useState } from "react";

import { useDisplay } from "@/lib/store";

const BARS = 13;

/** One side of the voice wave: thin bars that follow the assistant's level, tallest near the button. */
function Wave({ level, mirror }: { level: number; mirror?: boolean }) {
  const [phase, setPhase] = useState(0);
  useEffect(() => {
    const id = window.setInterval(() => setPhase((p) => p + 1), 90);
    return () => clearInterval(id);
  }, []);
  return (
    <div className="flex h-10 items-center gap-[5px]" style={{ flexDirection: mirror ? "row-reverse" : "row" }} aria-hidden>
      {Array.from({ length: BARS }, (_, i) => {
        const near = (i + 1) / BARS; // 0 far … 1 next to the button
        const wobble = 0.55 + 0.45 * Math.abs(Math.sin(phase * 0.7 + i * 1.3));
        const h = 3 + near * near * (6 + level * 30) * wobble;
        return (
          <span
            key={i}
            className="w-[2px] rounded-full transition-[height] duration-100"
            style={{
              height: `${h}px`,
              background: `linear-gradient(to bottom, #a5f3fc, #c4b5fd)`,
              opacity: 0.25 + near * 0.75,
            }}
          />
        );
      })}
    </div>
  );
}

/** Voice controls under a panel: wave · pause/play · wave, and how far the reading has got. */
export function SpeechBar({ progress }: { progress: number | null }) {
  const level = useDisplay((s) => s.levels.assistant);
  const ctl = useDisplay((s) => s.speechCtl);
  const paused = useDisplay((s) => s.speech.paused);
  const smooth = useRef(0);
  smooth.current = smooth.current * 0.6 + level * 0.4;
  const lang = useDisplay((s) => s.settings?.general.language);
  const es = lang === "es";

  return (
    <div className="flex flex-col items-center gap-5">
      <div className="flex items-center gap-6">
        <Wave level={paused ? 0 : smooth.current} />
        <button
          type="button"
          disabled={!ctl}
          onClick={() => (paused ? ctl?.resume() : ctl?.pause())}
          aria-label={paused ? (es ? "Continuar" : "Resume") : es ? "Pausa" : "Pause"}
          className="grid h-16 w-16 place-items-center rounded-full border border-white/70 text-white shadow-[0_0_24px_rgb(196_181_253/0.35)] transition hover:bg-white/10 disabled:opacity-40"
        >
          {paused || !ctl ? <Play className="ml-0.5 h-6 w-6 fill-white" /> : <Pause className="h-6 w-6 fill-white" />}
        </button>
        <Wave level={paused ? 0 : smooth.current} mirror />
      </div>
      {progress != null && (
        <div className="relative h-[3px] w-[min(60vw,34rem)] rounded-full bg-white/15">
          <motion.div
            className="absolute inset-y-0 left-0 rounded-full bg-gradient-to-r from-white/80 to-white"
            animate={{ width: `${Math.max(0, Math.min(1, progress)) * 100}%` }}
            transition={{ type: "spring", stiffness: 120, damping: 24 }}
          />
          <motion.div
            className="absolute top-1/2 h-3 w-3 -translate-x-1/2 -translate-y-1/2 rounded-full bg-white shadow-[0_0_12px_white]"
            animate={{ left: `${Math.max(0, Math.min(1, progress)) * 100}%` }}
            transition={{ type: "spring", stiffness: 120, damping: 24 }}
          />
        </div>
      )}
    </div>
  );
}
