import { Pause, Play, RotateCcw } from "lucide-react";
import { motion } from "motion/react";
import { useEffect, useRef, useState } from "react";

import { useDisplay } from "@/lib/store";
import { cn } from "@/lib/utils";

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

/** Voice controls under a panel: wave · pause/play · wave, and a timeline you can tap or drag to go
 *  back (or forward) in the reading, with a button to hear it again from the start. */
export function SpeechBar({ progress }: { progress: number | null }) {
  const level = useDisplay((s) => s.levels.assistant);
  const ctl = useDisplay((s) => s.speechCtl);
  const paused = useDisplay((s) => s.speech.paused);
  const smooth = useRef(0);
  smooth.current = smooth.current * 0.6 + level * 0.4;
  const lang = useDisplay((s) => s.settings?.general.language);
  const es = lang === "es";
  const canSeek = !!ctl?.seek;

  // While a finger is on the timeline it shows where you are going; the jump happens on release.
  const track = useRef<HTMLDivElement>(null);
  const [drag, setDrag] = useState<number | null>(null);
  const dragging = useRef(false); // set at once (a tap's down and up can come in the same tick)
  const at = (e: React.PointerEvent) => {
    const r = track.current!.getBoundingClientRect();
    return Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
  };
  const shown = Math.max(0, Math.min(1, drag ?? progress ?? 0));

  return (
    <div className="flex flex-col items-center gap-5">
      <div className="flex items-center gap-6">
        <Wave level={paused ? 0 : smooth.current} />
        <button
          type="button"
          disabled={!ctl}
          onClick={() => {
            // Finished: play it again from the start.
            if (!paused && progress != null && progress >= 0.999 && ctl?.seek) return ctl.seek(0);
            if (paused) ctl?.resume();
            else ctl?.pause();
          }}
          aria-label={paused ? (es ? "Continuar" : "Resume") : es ? "Pausa" : "Pause"}
          className="grid h-16 w-16 place-items-center rounded-full border border-white/70 text-white shadow-[0_0_24px_rgb(196_181_253/0.35)] transition hover:bg-white/10 disabled:opacity-40"
        >
          {paused || !ctl || (progress != null && progress >= 0.999) ? <Play className="ml-0.5 h-6 w-6 fill-white" /> : <Pause className="h-6 w-6 fill-white" />}
        </button>
        <Wave level={paused ? 0 : smooth.current} mirror />
      </div>
      {progress != null && (
        <div className="flex items-center gap-4">
          <button
            type="button"
            disabled={!canSeek}
            onClick={() => ctl?.seek?.(0)}
            aria-label={es ? "Desde el principio" : "From the start"}
            className="grid h-10 w-10 place-items-center rounded-full text-white/75 transition hover:bg-white/10 hover:text-white disabled:opacity-30"
          >
            <RotateCcw className="h-5 w-5" strokeWidth={1.8} />
          </button>
          <div
            ref={track}
            role="slider"
            aria-label={es ? "Posición de la lectura" : "Reading position"}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(shown * 100)}
            className={cn("relative flex h-8 w-[min(60vw,34rem)] touch-none items-center", canSeek && "cursor-pointer")}
            onPointerDown={(e) => {
              if (!canSeek) return;
              try {
                e.currentTarget.setPointerCapture(e.pointerId);
              } catch {
                /* a tap made by a hand gesture has no real pointer */
              }
              dragging.current = true;
              setDrag(at(e));
            }}
            onPointerMove={(e) => dragging.current && setDrag(at(e))}
            onPointerUp={(e) => {
              if (!dragging.current) return;
              dragging.current = false;
              ctl?.seek?.(at(e));
              setDrag(null);
            }}
            onPointerCancel={() => {
              dragging.current = false;
              setDrag(null);
            }}
          >
            <div className={cn("relative w-full rounded-full bg-white/15 transition-[height]", drag != null ? "h-[5px]" : "h-[3px]")}>
              <motion.div
                className="absolute inset-y-0 left-0 rounded-full bg-gradient-to-r from-white/80 to-white"
                animate={{ width: `${shown * 100}%` }}
                transition={drag != null ? { duration: 0 } : { type: "spring", stiffness: 120, damping: 24 }}
              />
              <motion.div
                className={cn("absolute top-1/2 -translate-x-1/2 -translate-y-1/2 rounded-full bg-white shadow-[0_0_12px_white]", drag != null ? "h-5 w-5" : "h-3 w-3")}
                animate={{ left: `${shown * 100}%` }}
                transition={drag != null ? { duration: 0 } : { type: "spring", stiffness: 120, damping: 24 }}
              />
            </div>
          </div>
          <span className="w-10" aria-hidden />
        </div>
      )}
    </div>
  );
}
