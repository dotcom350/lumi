import { ArrowLeft, Cctv, ChevronDown, ChevronLeft, ChevronRight, ChevronUp, Loader2, ScanSearch, VideoOff, X, ZoomIn, ZoomOut } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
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

export interface Detected {
  label: string;
  label_es: string;
  score: number;
  box: [number, number, number, number];
}

/** What is in a camera's picture now, asked of the server while `on` (about twice a second). */
function useDetections(cameraId: string, on: boolean): Detected[] {
  const [found, setFound] = useState<Detected[]>([]);
  useEffect(() => {
    if (!on) {
      setFound([]);
      return;
    }
    let stop = false;
    let timer = 0;
    const tick = async () => {
      try {
        const r = await api.get<{ available: boolean; objects: Detected[] }>(`/api/cameras/${cameraId}/detections`);
        if (!stop) setFound(r.objects ?? []);
      } catch {
        if (!stop) setFound([]);
      }
      if (!stop) timer = window.setTimeout(tick, 550);
    };
    void tick();
    return () => {
      stop = true;
      clearTimeout(timer);
    };
  }, [cameraId, on]);
  return found;
}

/** Live video from the server (the camera's stream turned into pictures). Reconnects when it drops. */
function LiveImage({ camera, quality, className, es, detect = false, onFound }: { camera: CameraItem; quality: "low" | "high"; className?: string; es: boolean; detect?: boolean; onFound?: (found: Detected[]) => void }) {
  const [state, setState] = useState<"loading" | "live" | "error">("loading");
  const [attempt, setAttempt] = useState(0);
  const retry = useRef<number>();
  const img = useRef<HTMLImageElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const [rect, setRect] = useState<{ x: number; y: number; w: number; h: number } | null>(null);
  const found = useDetections(camera.id, detect && state === "live");
  useEffect(() => onFound?.(found), [found, onFound]);

  useEffect(() => () => clearTimeout(retry.current), []);
  useEffect(() => setState("loading"), [camera.id, quality]);

  // Where the picture really is inside its box (object-contain leaves bands), for the boxes.
  useEffect(() => {
    const measure = () => {
      const el = img.current;
      const outer = box.current;
      if (!el || !outer || !el.naturalWidth) return;
      const W = outer.clientWidth;
      const H = outer.clientHeight;
      const scale = Math.min(W / el.naturalWidth, H / el.naturalHeight);
      const w = el.naturalWidth * scale;
      const h = el.naturalHeight * scale;
      setRect({ x: (W - w) / 2, y: (H - h) / 2, w, h });
    };
    measure();
    const ro = new ResizeObserver(measure);
    if (box.current) ro.observe(box.current);
    return () => ro.disconnect();
  }, [state]);

  const src = authedUrl(`/api/cameras/${camera.id}/stream.mjpg?quality=${quality}&n=${attempt}`);
  return (
    <div ref={box} className={cn("relative overflow-hidden bg-black", className)}>
      <img
        ref={img}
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
      {rect && found.length > 0 && (
        <div className="pointer-events-none absolute" style={{ left: rect.x, top: rect.y, width: rect.w, height: rect.h }}>
          {found.map((f, i) => {
            const person = f.label === "person";
            return (
              <div
                key={`${f.label}-${i}`}
                className={cn("absolute rounded-md border-2 transition-all duration-300", person ? "border-amber-300" : "border-sky-400")}
                style={{ left: `${f.box[0] * 100}%`, top: `${f.box[1] * 100}%`, width: `${f.box[2] * 100}%`, height: `${f.box[3] * 100}%` }}
              >
                <span
                  className={cn(
                    "absolute -top-6 left-[-2px] whitespace-nowrap rounded-md px-1.5 py-0.5 text-xs font-semibold text-black",
                    person ? "bg-amber-300" : "bg-sky-400",
                  )}
                >
                  {es ? f.label_es : f.label} {Math.round(f.score * 100)}%
                </span>
              </div>
            );
          })}
        </div>
      )}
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

interface CameraEvent {
  id: string;
  labels: string[];
  labels_es: string[];
  count: number;
  score: number;
  at: number;
}

function ago(at: number, es: boolean): string {
  const s = Math.max(0, Math.round(Date.now() / 1000 - at));
  if (s < 60) return es ? "ahora" : "now";
  const m = Math.round(s / 60);
  if (m < 60) return es ? `hace ${m} min` : `${m} min ago`;
  const h = Math.round(m / 60);
  return es ? `hace ${h} h` : `${h} h ago`;
}

/** Beside a camera: what it sees now, and what appeared before (with a small photo each). */
function DetectionPanel({ camera, found, es }: { camera: CameraItem; found: Detected[]; es: boolean }) {
  const [events, setEvents] = useState<CameraEvent[]>([]);
  const [, setTick] = useState(0);
  useEffect(() => {
    let stop = false;
    const load = () =>
      api
        .get<CameraEvent[]>(`/api/cameras/${camera.id}/events`)
        .then((e) => !stop && setEvents(e))
        .catch(() => undefined);
    void load();
    const id = window.setInterval(() => {
      void load();
      setTick((t) => t + 1);
    }, 5000);
    return () => {
      stop = true;
      clearInterval(id);
    };
  }, [camera.id]);

  const groups = new Map<string, { name: string; count: number; best: number; person: boolean }>();
  for (const f of found) {
    const g = groups.get(f.label) ?? { name: es ? f.label_es : f.label, count: 0, best: 0, person: f.label === "person" };
    g.count += 1;
    g.best = Math.max(g.best, f.score);
    groups.set(f.label, g);
  }
  const now = [...groups.values()].sort((a, b) => Number(b.person) - Number(a.person) || b.count - a.count);

  return (
    <aside className="glass hidden w-[min(22rem,32vw)] shrink-0 flex-col gap-4 overflow-hidden rounded-3xl p-4 md:flex">
      <div>
        <p className="text-xs font-medium uppercase tracking-[0.25em] text-white/60">{es ? "Ahora ve" : "In view"}</p>
        {now.length === 0 ? (
          <p className="mt-2 text-sm text-white/55">{es ? "Nada en particular" : "Nothing in particular"}</p>
        ) : (
          <ul className="mt-2 space-y-2">
            {now.map((g) => (
              <li key={g.name} className="space-y-1">
                <div className="flex items-baseline justify-between gap-2">
                  <span className="text-lg font-semibold capitalize">
                    {g.count > 1 ? `${g.count} ` : ""}
                    {g.name}
                  </span>
                  <span className="text-xs tabular-nums text-white/60">{Math.round(g.best * 100)}%</span>
                </div>
                <div className="h-1 overflow-hidden rounded-full bg-white/10">
                  <div className={cn("h-full rounded-full", g.person ? "bg-amber-300" : "bg-sky-400")} style={{ width: `${Math.round(g.best * 100)}%` }} />
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className="flex min-h-0 flex-1 flex-col">
        <p className="text-xs font-medium uppercase tracking-[0.25em] text-white/60">{es ? "Antes" : "Earlier"}</p>
        {events.length === 0 ? (
          <p className="mt-2 text-sm text-white/55">{es ? "Aquí aparecerá lo que vaya detectando." : "What it detects will show here."}</p>
        ) : (
          <ul className="mt-2 min-h-0 flex-1 space-y-2 overflow-y-auto pr-1" data-hand-scroll>
            {events.map((e) => (
              <li key={e.id} className="flex items-center gap-3">
                <img src={authedUrl(`/api/cameras/${camera.id}/events/${e.id}.jpg`)} alt="" className="h-12 w-20 shrink-0 rounded-lg object-cover" />
                <div className="min-w-0">
                  <p className="truncate text-sm font-medium capitalize">{(es ? e.labels_es : e.labels).join(", ")}</p>
                  <p className="text-xs text-white/55">{ago(e.at, es)}</p>
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </aside>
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
  const [detect, setDetect] = useState(() => localStorage.getItem("lumi.camera-detect") !== "off");
  const [found, setFound] = useState<Detected[]>([]);
  const toggleDetect = () =>
    setDetect((d) => {
      localStorage.setItem("lumi.camera-detect", d ? "off" : "on");
      return !d;
    });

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
            onClick={toggleDetect}
            aria-pressed={detect}
            aria-label={es ? "Detección de objetos" : "Object detection"}
            title={es ? "Detección de objetos" : "Object detection"}
            className={cn(
              "absolute right-14 flex h-10 items-center gap-2 rounded-full px-3 text-sm transition",
              detect ? "bg-white text-black" : "text-white/75 hover:bg-white/10 hover:text-white",
            )}
          >
            <ScanSearch className="h-5 w-5" />
            <span className="hidden sm:inline">{es ? "Detección" : "Detection"}</span>
          </button>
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
          <div className="flex min-h-0 flex-1 gap-3">
            <div className="relative min-h-0 flex-1">
              <LiveImage camera={focus} quality={focus.quality === "low" ? "low" : "high"} es={es} detect={detect} onFound={setFound} className="h-full w-full rounded-3xl" />
              {focus.ptz && (
                <div className="absolute bottom-4 right-4">
                  <PtzPad camera={focus} es={es} />
                </div>
              )}
            </div>
            {detect && <DetectionPanel camera={focus} found={found} es={es} />}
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
                <LiveImage camera={c} quality={c.quality === "high" ? "high" : "low"} es={es} detect={detect} className="h-full w-full" />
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

export interface CameraAlert {
  id: string;
  camera_id: string;
  camera: string;
  labels: string[];
  labels_es: string[];
  score: number;
  at: number;
}

/** A camera saw something (an alert): a card with the photo for a while; a tap opens the camera. */
export function CameraAlertCard() {
  const es = useDisplay((s) => s.settings?.general.language) === "es";
  const [alert, setAlert] = useState<CameraAlert | null>(null);
  useEffect(() => {
    let timer = 0;
    const on = (e: Event) => {
      setAlert((e as CustomEvent<CameraAlert>).detail);
      clearTimeout(timer);
      timer = window.setTimeout(() => setAlert(null), 15_000);
    };
    window.addEventListener("lumi:camera-alert", on);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("lumi:camera-alert", on);
    };
  }, []);
  return (
    <AnimatePresence>
      {alert && (
        <motion.button
          key={alert.id}
          type="button"
          onClick={() => {
            useDisplay.getState().set({ panel: { kind: "camera", cameras: [alert.camera_id], focus: alert.camera_id }, sleeping: false });
            setAlert(null);
          }}
          className="glass fixed left-1/2 top-[max(1rem,env(safe-area-inset-top))] z-[70] flex w-[min(30rem,92vw)] -translate-x-1/2 items-center gap-4 overflow-hidden rounded-3xl p-3 text-left text-white"
          initial={{ opacity: 0, y: -24, scale: 0.96 }}
          animate={{ opacity: 1, y: 0, scale: 1 }}
          exit={{ opacity: 0, y: -16, scale: 0.97 }}
          transition={{ type: "spring", stiffness: 360, damping: 30 }}
        >
          <img src={authedUrl(`/api/camera-alerts/${alert.id}.jpg`)} alt="" className="h-20 w-32 shrink-0 rounded-2xl object-cover" />
          <div className="min-w-0">
            <p className="flex items-center gap-2 text-xs font-medium uppercase tracking-[0.2em] text-amber-300">
              <span className="h-2 w-2 animate-pulse rounded-full bg-amber-300" />
              {es ? "Alerta" : "Alert"} · {alert.camera}
            </p>
            <p className="mt-1 truncate text-lg font-semibold capitalize">{(es ? alert.labels_es : alert.labels).join(", ")}</p>
            <p className="text-sm text-white/65">{es ? "Toca para ver la cámara" : "Tap to see the camera"}</p>
          </div>
        </motion.button>
      )}
    </AnimatePresence>
  );
}
