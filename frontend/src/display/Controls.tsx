import { Pause, Play, Repeat, Repeat1, Shuffle, SkipBack, SkipForward, Volume1, Volume2, VolumeX } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { IconButton } from "@/components/glass/Glass";
import { livePosition } from "@/lib/store";
import { cn, formatDuration } from "@/lib/utils";

import { useMediaControl, type NowPlaying } from "./media";

/** Progress bar anchored to real player timestamps; seeking sends a real seek. */
export function Progress({ np, className }: { np: NowPlaying; className?: string }) {
  const control = useMediaControl();
  const [pos, setPos] = useState(() => livePosition(np));
  const [drag, setDrag] = useState<number | null>(null);
  const raf = useRef<number>();

  useEffect(() => {
    const tick = () => {
      setPos(Math.min(livePosition(np), np.duration_ms || Infinity));
      raf.current = window.setTimeout(tick, 250) as unknown as number;
    };
    tick();
    return () => clearTimeout(raf.current);
  }, [np]);

  if (np.live || !np.duration_ms) {
    return (
      <div className={cn("flex h-11 items-center gap-2 text-xs font-semibold tracking-wider text-white/70", className)}>
        {np.live && <span className="rounded bg-[#ff453a] px-1.5 py-0.5 text-[10px] text-white">LIVE</span>}
        <div className="h-1.5 flex-1 rounded-full bg-white/20" />
      </div>
    );
  }
  const shown = drag ?? pos;
  const fill = `${(shown / np.duration_ms) * 100}%`;
  return (
    <div className={cn("w-full", className)}>
      <input
        type="range"
        className="lumi-range"
        min={0}
        max={np.duration_ms}
        step={1000}
        value={shown}
        aria-label="Seek"
        aria-valuetext={formatDuration(shown)}
        style={{ ["--fill" as string]: fill }}
        onChange={(e) => setDrag(Number(e.target.value))}
        onPointerUp={() => {
          if (drag != null) control("seek", drag);
          setTimeout(() => setDrag(null), 600);
        }}
        onKeyUp={(e) => {
          if ((e.key === "ArrowLeft" || e.key === "ArrowRight") && drag != null) {
            control("seek", drag);
            setDrag(null);
          }
        }}
      />
      <div className="tabular -mt-2 flex justify-between text-[clamp(0.75rem,1.6vmin,0.95rem)] font-medium text-white/65">
        <span>{formatDuration(shown)}</span>
        <span>-{formatDuration(np.duration_ms - shown)}</span>
      </div>
    </div>
  );
}

export function Transport({ np, size = "lg" }: { np: NowPlaying; size?: "md" | "lg" | "xl" }) {
  const control = useMediaControl();
  const playing = np.status === "playing" || np.status === "loading";
  const icon = size === "xl" ? "h-11 w-11" : size === "lg" ? "h-9 w-9" : "h-7 w-7";
  const side = size === "xl" ? "h-9 w-9" : "h-7 w-7";
  const canSkip = np.provider !== "radio";
  return (
    <div className="flex items-center justify-center gap-[clamp(0.5rem,4vmin,2.5rem)]">
      <IconButton label="Previous" size={size} onClick={() => control("previous")} disabled={!canSkip}>
        <SkipBack className={cn(side, "fill-current")} />
      </IconButton>
      <IconButton label={playing ? "Pause" : "Play"} size={size === "md" ? "lg" : "xl"} onClick={() => control(playing ? "pause" : "play")}>
        {playing ? <Pause className={cn(icon, "fill-current")} /> : <Play className={cn(icon, "translate-x-0.5 fill-current")} />}
      </IconButton>
      <IconButton label="Next" size={size} onClick={() => control("next")} disabled={!canSkip}>
        <SkipForward className={cn(side, "fill-current")} />
      </IconButton>
    </div>
  );
}

export function ModeButtons({ np }: { np: NowPlaying }) {
  const control = useMediaControl();
  if (np.provider !== "spotify") return null;
  const nextRepeat = { off: "context", context: "track", track: "off" } as const;
  const repeat = np.repeat ?? "off";
  return (
    <>
      <IconButton label="Shuffle" size="sm" active={!!np.shuffle} onClick={() => control("shuffle", !np.shuffle)}>
        <Shuffle className="h-5 w-5" />
      </IconButton>
      <IconButton label={`Repeat: ${repeat}`} size="sm" active={repeat !== "off"} onClick={() => control("repeat", nextRepeat[repeat])}>
        {repeat === "track" ? <Repeat1 className="h-5 w-5" /> : <Repeat className="h-5 w-5" />}
      </IconButton>
    </>
  );
}

export function VolumeControl({ np, className }: { np: NowPlaying; className?: string }) {
  const control = useMediaControl();
  const [value, setValue] = useState<number | null>(null);
  const shown = value ?? np.volume;
  const Icon = shown === 0 ? VolumeX : shown < 50 ? Volume1 : Volume2;
  const timer = useRef<number>();
  const send = (v: number) => {
    setValue(v);
    clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      control("volume", v);
      setTimeout(() => setValue(null), 1200);
    }, 120);
  };
  return (
    <div className={cn("flex items-center gap-3", className)}>
      <IconButton label="Mute" size="sm" onClick={() => send(shown === 0 ? 40 : 0)}>
        <Icon className="h-5 w-5" />
      </IconButton>
      <input
        type="range"
        className="lumi-range"
        min={0}
        max={100}
        value={shown}
        aria-label="Volume"
        style={{ ["--fill" as string]: `${shown}%` }}
        onChange={(e) => send(Number(e.target.value))}
      />
    </div>
  );
}
