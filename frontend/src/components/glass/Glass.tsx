import { motion, type HTMLMotionProps } from "motion/react";
import * as React from "react";

import { cn } from "@/lib/utils";

type GlassProps = HTMLMotionProps<"div"> & { refract?: boolean; strong?: boolean };

/** A Liquid Glass surface. `refract` enables backdrop displacement where supported. */
export const Glass = React.forwardRef<HTMLDivElement, GlassProps>(({ className, refract = true, strong, ...props }, ref) => (
  <motion.div ref={ref} className={cn("glass", refract && "glass-refract", strong && "glass-strong", className)} {...props} />
));
Glass.displayName = "Glass";

type GlassButtonProps = React.ButtonHTMLAttributes<HTMLButtonElement> & { label: string; active?: boolean; size?: "sm" | "md" | "lg" | "xl" };

const sizes = { sm: "h-11 w-11", md: "h-14 w-14", lg: "h-[4.5rem] w-[4.5rem]", xl: "h-20 w-20" };

/** Circular glass control with a required accessible label (min 44px target). */
export const GlassButton = React.forwardRef<HTMLButtonElement, GlassButtonProps>(({ className, label, active, size = "md", children, ...props }, ref) => (
  <button
    ref={ref}
    type="button"
    aria-label={label}
    title={label}
    data-active={active ? "true" : undefined}
    aria-pressed={active}
    className={cn("glass-button glass-refract shrink-0", sizes[size], className)}
    {...props}
  >
    {children}
  </button>
));
GlassButton.displayName = "GlassButton";

/** Plain (no glass) icon button for primary transport controls, Apple Music style. */
export const IconButton = React.forwardRef<HTMLButtonElement, GlassButtonProps>(({ className, label, active, size = "md", children, ...props }, ref) => (
  <button
    ref={ref}
    type="button"
    aria-label={label}
    title={label}
    aria-pressed={active}
    className={cn(
      "inline-flex shrink-0 items-center justify-center rounded-full text-white transition-all duration-200 hover:bg-white/10 active:scale-90 disabled:opacity-40",
      active && "text-[rgb(var(--accent-rgb))] bg-white/15",
      sizes[size],
      className,
    )}
    {...props}
  >
    {children}
  </button>
));
IconButton.displayName = "IconButton";

/** SVG filter used by `.glass-refract` (Chromium) for real backdrop refraction. */
export function LiquidFilter({ intensity }: { intensity: number }) {
  const scale = Math.round(8 + intensity * 26);
  return (
    <svg aria-hidden width="0" height="0" style={{ position: "absolute" }}>
      <filter id="lumi-liquid" x="-10%" y="-10%" width="120%" height="120%" colorInterpolationFilters="sRGB">
        <feTurbulence type="fractalNoise" baseFrequency="0.008 0.012" numOctaves="2" seed="7" result="noise" />
        <feGaussianBlur in="noise" stdDeviation="2" result="soft" />
        <feDisplacementMap in="SourceGraphic" in2="soft" scale={scale} xChannelSelector="R" yChannelSelector="G" />
      </filter>
    </svg>
  );
}
