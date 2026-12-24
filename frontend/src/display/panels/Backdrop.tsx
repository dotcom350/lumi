import { motion, useReducedMotion } from "motion/react";

import { cn } from "@/lib/utils";

/** Film grain (SVG noise), tiled over the panels' dark background. */
const GRAIN =
  "url(\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' height='160'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.85' numOctaves='3' stitchTiles='stitch'/%3E%3CfeColorMatrix values='0 0 0 0 1 0 0 0 0 1 0 0 0 0 1 0 0 0 .55 0'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E\")";

const lite = () => typeof document !== "undefined" && document.documentElement.classList.contains("lite");

/**
 * What a full-screen view sits on: the screen behind it, blurred and darkened (with a dark
 * gradient where the browser can't blur), optional soft lights in two colours, and grain.
 * `dim` 0–1: how dark (timers ~0.45, reading and markets ~0.8).
 */
export function Backdrop({
  dim = 0.5,
  blur = 28,
  glow,
  grain = false,
  className,
}: {
  dim?: number;
  /** px of backdrop blur */
  blur?: number;
  glow?: [string, string];
  grain?: boolean;
  className?: string;
}) {
  const reduced = useReducedMotion() || lite();
  // It fades in and out by itself: never put it inside an element whose opacity animates, because
  // an ancestor's opacity, filter, mask or blend mode (also a child's mix-blend-mode, which isolates
  // its parent) cuts the backdrop blur off from the screen behind.
  return (
    <motion.div
      className={cn("pointer-events-none absolute inset-0 overflow-hidden", className)}
      aria-hidden
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      transition={{ duration: 0.6 }}
    >
      <div
        className="absolute inset-0"
        style={{
          backgroundColor: `rgb(4 5 10 / ${dim})`,
          backdropFilter: `blur(${blur}px) saturate(140%)`,
          WebkitBackdropFilter: `blur(${blur}px) saturate(140%)`,
        }}
      />
      {/* Where backdrop blur isn't available the dark gradient alone keeps text readable. */}
      <div
        className="absolute inset-0 supports-[backdrop-filter]:hidden"
        style={{ background: `radial-gradient(120% 90% at 50% 40%, rgb(18 20 34 / ${dim}), rgb(2 2 6 / ${Math.min(1, dim + 0.35)}))` }}
      />
      {glow && (
        <>
          <motion.div
            className="absolute -left-[15%] top-[10%] h-[70vmin] w-[70vmin] rounded-full blur-[90px]"
            style={{ background: `radial-gradient(circle, ${glow[0]}, transparent 65%)` }}
            animate={reduced ? { opacity: 0.55 } : { opacity: [0.35, 0.6, 0.35], x: [0, 40, 0], y: [0, -30, 0] }}
            transition={{ duration: 14, repeat: Infinity, ease: "easeInOut" }}
          />
          <motion.div
            className="absolute -right-[10%] bottom-[5%] h-[80vmin] w-[80vmin] rounded-full blur-[100px]"
            style={{ background: `radial-gradient(circle, ${glow[1]}, transparent 65%)` }}
            animate={reduced ? { opacity: 0.5 } : { opacity: [0.3, 0.55, 0.3], x: [0, -50, 0], y: [0, 25, 0] }}
            transition={{ duration: 17, repeat: Infinity, ease: "easeInOut" }}
          />
        </>
      )}
      {grain && <div className="absolute inset-0 opacity-[0.06]" style={{ backgroundImage: GRAIN }} />}
    </motion.div>
  );
}
