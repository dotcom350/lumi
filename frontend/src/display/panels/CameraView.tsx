import { ArrowLeft, Cctv, ChevronDown, ChevronLeft, ChevronRight, ChevronUp, Loader2, VideoOff, X, ZoomIn, ZoomOut } from "lucide-react";
import { motion } from "motion/react";
import { useEffect, useRef, useState } from "react";

import { GlassButton } from "@/components/glass/Glass";
import { api, authedUrl } from "@/lib/api";
import { useDisplay } from "@/lib/store";
import type { CameraItem, CameraPanel } from "@/lib/types";
import { cn } from "@/lib/utils";

import { Backdrop } from "./Backdrop";

/** Cameras left on screen this long close by themselves (a live stream costs the server and the camera). */
const AUTO_CLOSE_MS = 15 * 60_000;

export function useCameras(): CameraItem[] {
  const items = useDisplay((s) => s.settings?.cameras?.items);
  return (items ?? []).filter((c) => c.enabled !== false);
}

/** Live video from the server (the camera's stream turned into pictures). Reconnects when it drops. */
function LiveImage({ camera, quality, className, es }: { camera: CameraItem; quality: "low" | "high"; className?: string; es: boolean }) {
  const [state, setState] = useState<"loading" | "live" | "error">("loading");
  const [attempt, setAttempt] = useState(0);
  const retry = useRef<number>();

  useEffect(() => () => clearTimeout(retry.current), []);
  useEffect(() => setState("loading"), [camera.id, quality]);

  const src = authedUrl(`/api/cameras/${camera.id}/stream.mjpg?quality=${quality}&n=${attempt}`);
  return (
    <div className={cn("relative overflow-hidden bg-black", className)}>
      <img
        key={src}
        src={src}
        alt={camera.name}
        className={cn("h-full w-full object-contain transition-opacity duration-500", state === "live" ? "opacity-100" : "opacity-0")}
        onLoad={() => setState("live")}
        onError={() => {
          setState("error");
          clearTimeout(retry.current);
          retry.current = window.setTimeout(() => setAttempt((n) => n + 1), 4000);
        }}
        draggable={false}
      />
      {state !== "live" && (
        <div className="absolute inset-0 grid place-items-center text-white/70">
          <div className="flex flex-col items-center gap-2 text-sm">
            {state === "loading" ? <Loader2 className="h-7 w-7 animate-spin" /> : <VideoOff className="h-7 w-7" />}
            <span>{state === "loading" ? (es ? "Conectando con la cámara…" : "Connecting to the camera…") : es ? "Sin imagen, reintentando…" : "No picture, trying again…"}</span>
          </div>
        </div>
      )}
    </div>
  );
}

/** Turn a camera that can move: a tap nudges it, holding keeps it turning. */
function PtzPad({ camera, es }: { camera: CameraItem; es: boolean }) {
  const hold = useRef<number>();
  const move = (direction: string, seconds = 0.5) => api.post(`/api/cameras/${camera.id}/move`, { direction, seconds }).catch(() => undefined);
  const start = (direction: string) => {
    void move(direction);
    clearInterval(hold.current);
    hold.current = window.setInterval(() => void move(direction, 0.6), 550);
  };
  const end = () => clearInterval(hold.current);
  useEffect(() => end, []);

  const btn = (direction: string, label: string, Icon: typeof ChevronUp, cls = "") => (
    <button
      type="button"
      aria-label={label}
      title={label}
      onPointerDown={() => start(direction)}
      onPointerUp={end}
      onPointerLeave={end}
      onPointerCancel={end}
      className={cn("grid h-14 w-14 place-items-center rounded-full bg-white/10 text-white transition active:scale-95 active:bg-white/25", cls)}
    >
      <Icon className="h-7 w-7" />
    </button>
  );
  return (
    <div className="glass flex items-center gap-4 rounded-[2rem] p-3">
      <div className="grid grid-cols-3 grid-rows-3 place-items-center gap-1">
        <span />
        {btn("up", es ? "Arriba" : "Up", ChevronUp)}
        <span />
        {btn("left", es ? "Izquierda" : "Left", ChevronLeft)}
        <span className="h-3 w-3 rounded-full bg-white/30" />
        {btn("right", es ? "Derecha" : "Right", ChevronRight)}
        <span />
        {btn("down", es ? "Abajo" : "Down", ChevronDown)}
        <span />
      </div>
      <div className="flex flex-col gap-2">
        {btn("zoom_in", es ? "Acercar" : "Zoom in", ZoomIn)}
        {btn("zoom_out", es ? "Alejar" : "Zoom out", ZoomOut)}
      </div>
    </div>
  );
}

export function CameraView({ panel, onClose, onChange }: { panel: CameraPanel; onClose: () => void; onChange: (p: CameraPanel) => void }) {
  const es = useDisplay((s) => s.settings?.general.language) === "es";
  const all = useCameras();
  const shown = panel.cameras.length ? all.filter((c) => panel.cameras.includes(c.id)) : all;
  const focus = shown.find((c) => c.id === panel.focus) ?? (shown.length === 1 ? shown[0] : null);

  useEffect(() => {
    const id = window.setTimeout(onClose, AUTO_CLOSE_MS);
    window.addEventListener("lumi:rest", onClose);
    return () => {
      clearTimeout(id);
      window.removeEventListener("lumi:rest", onClose);
    };
  }, [onClose]);

  const cols = shown.length <= 1 ? 1 : shown.length <= 4 ? 2 : 3;
  return (
    <motion.div className="fixed inset-0 z-[55] text-white" exit={{ opacity: 1 }} transition={{ duration: 0.5 }} role="dialog" aria-label={es ? "Cámaras" : "Cameras"}>
      <Backdrop dim={0.75} blur={44} />
      <motion.div
        className="absolute inset-0 flex flex-col gap-3 overflow-hidden px-[max(1rem,3vw)] pb-[max(1rem,env(safe-area-inset-bottom))]"
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0 }}
        transition={{ duration: 0.5 }}
      >
        <header className="relative flex min-h-14 items-center justify-center pt-[max(0.75rem,env(safe-area-inset-top))]">
          {focus && shown.length > 1 && (
            <button
              type="button"
              onClick={() => onChange({ ...panel, focus: null })}
              aria-label={es ? "Todas las cámaras" : "All cameras"}
              className="absolute left-0 grid h-12 w-12 place-items-center rounded-full text-white/75 transition hover:bg-white/10 hover:text-white"
            >
              <ArrowLeft className="h-7 w-7" strokeWidth={1.5} />
            </button>
          )}
          <h1 className="text-[clamp(0.8rem,1.9vmin,1.05rem)] font-medium uppercase tracking-[0.45em] text-white/80">
            {focus ? focus.name : es ? "Cámaras" : "Cameras"}
          </h1>
          <button
            type="button"
            onClick={onClose}
            aria-label={es ? "Cerrar" : "Close"}
            className="absolute right-0 grid h-12 w-12 place-items-center rounded-full text-white/75 transition hover:bg-white/10 hover:text-white"
          >
            <X className="h-7 w-7" strokeWidth={1.5} />
          </button>
        </header>

        {!shown.length ? (
          <div className="grid flex-1 place-items-center text-center text-white/70">
            <div className="flex flex-col items-center gap-3">
              <Cctv className="h-10 w-10" />
              <p>{es ? "No hay cámaras. Agrégalas en Admin > Cámaras." : "No cameras yet. Add them in Admin > Cameras."}</p>
            </div>
          </div>
        ) : focus ? (
          <div className="relative min-h-0 flex-1">
            <LiveImage camera={focus} quality={focus.quality === "low" ? "low" : "high"} es={es} className="h-full w-full rounded-3xl" />
            {focus.ptz && (
              <div className="absolute bottom-4 right-4">
                <PtzPad camera={focus} es={es} />
              </div>
            )}
          </div>
        ) : (
          <div className="grid min-h-0 flex-1 gap-3" style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))`, gridAutoRows: "minmax(0, 1fr)" }}>
            {shown.map((c) => (
              <button
                key={c.id}
                type="button"
                onClick={() => onChange({ ...panel, focus: c.id })}
                className="group relative min-h-0 overflow-hidden rounded-3xl text-left ring-1 ring-white/10 transition hover:ring-white/40"
                aria-label={c.name}
              >
                <LiveImage camera={c} quality={c.quality === "high" ? "high" : "low"} es={es} className="h-full w-full" />
                <span className="absolute bottom-0 left-0 right-0 bg-gradient-to-t from-black/70 to-transparent px-4 pb-3 pt-8 text-base font-medium">
                  {c.name}
                  {c.room && c.room !== c.name ? <span className="ml-2 text-sm text-white/60">{c.room}</span> : null}
                </span>
              </button>
            ))}
          </div>
        )}
      </motion.div>
    </motion.div>
  );
}

/** The camera button next to the lights: opens every camera (or the only one). */
export function CamerasButton() {
  const es = useDisplay((s) => s.settings?.general.language) === "es";
  const cams = useCameras();
  const open = useDisplay((s) => s.panel?.kind === "camera");
  if (!cams.length) return null;
  return (
    <GlassButton
      label={es ? "Cámaras" : "Cameras"}
      size="md"
      active={open}
      className="text-white"
      onClick={() => {
        const { set } = useDisplay.getState();
        set({ panel: open ? null : { kind: "camera", cameras: cams.map((c) => c.id), focus: cams.length === 1 ? cams[0].id : null } });
      }}
    >
      <Cctv className="h-6 w-6" />
    </GlassButton>
  );
}
