import { Pause, Play, SkipForward } from "lucide-react";

import { Glass, IconButton } from "@/components/glass/Glass";
import { artUrl } from "@/lib/api";
import { useDisplay } from "@/lib/store";
import { cn } from "@/lib/utils";

import { Progress } from "./Controls";
import { nowPlaying, useMediaControl } from "./media";
import { Waves } from "./Waves";

/** Compact floating glass player (home screen), with live waves. */
export function MiniPlayer({ onOpen, className }: { onOpen: () => void; className?: string }) {
  const media = useDisplay((s) => s.media);
  const waves = useDisplay((s) => s.settings?.appearance.visualizer ?? true);
  const np = nowPlaying(media);
  const control = useMediaControl();
  if (!np) return null;
  const playing = np.status === "playing" || np.status === "loading";
  const art = artUrl(np.artwork);
  return (
    <Glass className={cn("overflow-hidden rounded-[clamp(1.25rem,3vmin,2rem)] p-[clamp(0.9rem,2.2vmin,1.4rem)] text-white", className)}>
      <div className="flex items-center gap-3">
        <button type="button" onClick={onOpen} aria-label={`Open player: ${np.title}`} className="flex min-w-0 flex-1 items-center gap-3 text-left">
          {art ? (
            <img src={art} alt="" className={cn("h-[clamp(3.25rem,8vmin,4.5rem)] shrink-0 rounded-xl object-cover shadow-lg", np.isVideo ? "aspect-video w-auto" : "w-[clamp(3.25rem,8vmin,4.5rem)]")} />
          ) : (
            <div className="h-14 w-14 shrink-0 rounded-xl bg-white/15" />
          )}
          <span className="min-w-0">
            <span className="block truncate text-[clamp(1rem,2.2vmin,1.25rem)] font-semibold">{np.title}</span>
            <span className="block truncate text-sm text-white/65">{np.subtitle}</span>
          </span>
        </button>
        <IconButton label={playing ? "Pause" : "Play"} size="md" onClick={() => control(playing ? "pause" : "play")}>
          {playing ? <Pause className="h-7 w-7 fill-current" /> : <Play className="h-7 w-7 translate-x-0.5 fill-current" />}
        </IconButton>
        {np.provider !== "radio" && (
          <IconButton label="Next" size="sm" onClick={() => control("next")}>
            <SkipForward className="h-6 w-6 fill-current" />
          </IconButton>
        )}
      </div>
      {waves && <Waves np={np} className="mt-2 h-7" />}
      {!np.live && np.duration_ms > 0 && <Progress np={np} className="-mb-2 mt-1" />}
    </Glass>
  );
}
