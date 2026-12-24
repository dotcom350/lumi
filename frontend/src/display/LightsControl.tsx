import { Lightbulb, LightbulbOff, Loader2, Power } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useCallback, useEffect, useRef, useState } from "react";

import { GlassButton } from "@/components/glass/Glass";
import { api } from "@/lib/api";
import { useDisplay } from "@/lib/store";
import { cn } from "@/lib/utils";

export interface LightsState {
  connected?: boolean;
  power?: boolean | null;
  brightness?: number | null;
  color?: string | null;
  effect?: string | null;
  speed?: number | null;
  music?: boolean;
  error?: string | null;
}

interface LightsInfo {
  configured: boolean;
  state?: LightsState;
  effects?: string[];
  scenes?: Record<string, { color?: string; brightness?: number }>;
  timer?: { active?: boolean; seconds_left?: number } | null;
  error?: string;
}

export interface LightsChange {
  power?: boolean;
  toggle?: boolean;
  brightness?: number;
  color?: string;
  effect?: string;
  scene?: string;
  speed?: number;
  music?: "classic" | "soft" | "dynamic" | "disco";
  timer_minutes?: number;
}

/** The lights changed (here, by voice, or on another screen): every panel shows it. */
export const LIGHTS_EVENT = "lumi:lights";

const COLORS: { value: string; es: string; en: string }[] = [
  { value: "#ffb36b", es: "Cálido", en: "Warm" },
  { value: "#ffffff", es: "Blanco", en: "White" },
  { value: "#ff2a1a", es: "Rojo", en: "Red" },
  { value: "#ff7a00", es: "Naranja", en: "Orange" },
  { value: "#ffd000", es: "Amarillo", en: "Yellow" },
  { value: "#22e06b", es: "Verde", en: "Green" },
  { value: "#00e5ff", es: "Cian", en: "Cyan" },
  { value: "#2952ff", es: "Azul", en: "Blue" },
  { value: "#9a3cff", es: "Morado", en: "Purple" },
  { value: "#ff3c96", es: "Rosa", en: "Pink" },
];

const EFFECTS: { value: string; es: string; en: string }[] = [
  { value: "fade_colors_slow", es: "Arcoíris suave", en: "Slow rainbow" },
  { value: "fade_colors_quick", es: "Arcoíris rápido", en: "Fast rainbow" },
  { value: "switch_all_preset_colors", es: "Saltos de color", en: "Color jumps" },
  { value: "fade_red_blue", es: "Rojo y azul", en: "Red and blue" },
  { value: "flash_all_preset_colors", es: "Destellos", en: "Flashes" },
  { value: "strobe_rgb", es: "Estroboscopio", en: "Strobe" },
];

const effectName = (v: string, es: boolean) => {
  const known = EFFECTS.find((e) => e.value === v);
  return known ? (es ? known.es : known.en) : v.replace(/_/g, " ");
};

/** Change the lights from the display; the new state reaches every screen. */
export async function setLights(change: LightsChange): Promise<LightsState | null> {
  const lang = useDisplay.getState().settings?.general.language ?? "en";
  try {
    const r = await api.put<{ state: LightsState; timer?: LightsInfo["timer"] }>(`/api/lights?lang=${lang}`, change);
    window.dispatchEvent(new CustomEvent(LIGHTS_EVENT, { detail: r.state }));
    if (r.timer !== undefined) window.dispatchEvent(new CustomEvent(LIGHTS_EVENT + ":timer", { detail: r.timer }));
    return r.state;
  } catch (e) {
    useDisplay.getState().notify((lang === "es" ? "Luces: " : "Lights: ") + (e as Error).message, "error");
    return null;
  }
}

/** The lights button (bottom right, beside night mode) and its panel: power, brightness, color, scenes, effects. */
export function LightsButton() {
  const es = useDisplay((s) => s.settings?.general.language) === "es";
  const [info, setInfo] = useState<LightsInfo | null>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [bright, setBright] = useState<number | null>(null);
  const [speed, setSpeed] = useState<number | null>(null);
  const speedTimer = useRef<number>();
  const box = useRef<HTMLDivElement>(null);
  const timer = useRef<number>();

  const load = useCallback(async () => {
    try {
      setInfo(await api.get<LightsInfo>(`/api/lights?lang=${es ? "es" : "en"}`));
    } catch {
      /* offline: keep what we had */
    }
  }, [es]);

  useEffect(() => {
    void load();
    const id = window.setInterval(load, open ? 15_000 : 120_000);
    const changed = (e: Event) => {
      const state = (e as CustomEvent<LightsState>).detail;
      setInfo((i) => (i ? { ...i, state: { ...i.state, ...state } } : i));
    };
    const timerChanged = (e: Event) => setInfo((i) => (i ? { ...i, timer: (e as CustomEvent<LightsInfo["timer"]>).detail } : i));
    window.addEventListener(LIGHTS_EVENT, changed);
    window.addEventListener(LIGHTS_EVENT + ":timer", timerChanged);
    return () => {
      clearInterval(id);
      window.removeEventListener(LIGHTS_EVENT, changed);
      window.removeEventListener(LIGHTS_EVENT + ":timer", timerChanged);
    };
  }, [load, open]);

  useEffect(() => {
    if (!open) return;
    void load();
    const away = (e: PointerEvent) => !box.current?.contains(e.target as Node) && setOpen(false);
    const close = () => setOpen(false);
    const id = window.setTimeout(close, 45_000);
    window.addEventListener("pointerdown", away);
    window.addEventListener("lumi:rest", close);
    return () => {
      clearTimeout(id);
      window.removeEventListener("pointerdown", away);
      window.removeEventListener("lumi:rest", close);
    };
  }, [open, load]);

  if (!info?.configured) return null;
  const s = info.state ?? {};
  const on = !!s.power;
  const shownBright = bright ?? s.brightness ?? 100;
  const tint = on && s.color ? s.color : undefined;

  const change = async (c: LightsChange) => {
    setBusy(true);
    await setLights(c);
    setBusy(false);
  };
  // The slider sends once it settles (the strip takes a moment for each change).
  const slide = (v: number) => {
    setBright(v);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(async () => {
      await setLights({ brightness: v });
      setBright(null);
    }, 250);
  };

  const slideSpeed = (v: number) => {
    setSpeed(v);
    window.clearTimeout(speedTimer.current);
    speedTimer.current = window.setTimeout(async () => {
      await setLights({ speed: v });
      setSpeed(null);
    }, 300);
  };
  const shownSpeed = speed ?? s.speed ?? 50;
  const left = info.timer?.active && info.timer.seconds_left ? Math.max(1, Math.round(info.timer.seconds_left / 60)) : null;

  const status = info.error
    ? info.error
    : s.connected === false
      ? es
        ? "La tira no está conectada"
        : "The strip is not connected"
      : !on
        ? es
          ? "Apagadas"
          : "Off"
        : `${es ? "Encendidas" : "On"} · ${shownBright}%${s.effect ? ` · ${effectName(s.effect, es)}` : ""}`;

  return (
    <div ref={box} className="relative">
      <GlassButton label={es ? "Luces" : "Lights"} size="md" active={on} onClick={() => setOpen((o) => !o)} className="text-white">
        {on ? <Lightbulb className="h-6 w-6" style={{ color: tint, fill: tint ? `${tint}55` : undefined }} /> : <LightbulbOff className="h-6 w-6" />}
      </GlassButton>
      <AnimatePresence>
        {open && (
          <motion.div
            className="glass absolute bottom-[calc(100%+0.75rem)] right-0 max-h-[calc(100dvh-7rem)] w-[min(24rem,92vw)] overflow-y-auto overscroll-contain rounded-3xl p-5 text-white"
            initial={{ opacity: 0, y: 10, scale: 0.96 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 8, scale: 0.97 }}
            transition={{ type: "spring", stiffness: 380, damping: 30 }}
          >
            <div className="flex items-center gap-3">
              <span
                className={cn("grid h-11 w-11 place-items-center rounded-full transition", on ? "bg-white/20" : "bg-white/10")}
                style={on ? { boxShadow: `0 0 22px ${tint ?? "#ffd27a"}` } : undefined}
              >
                <Lightbulb className="h-5 w-5" style={{ color: tint }} />
              </span>
              <div className="min-w-0 flex-1">
                <p className="text-lg font-semibold">{es ? "Luces" : "Lights"}</p>
                <p className="truncate text-sm text-white/70">{status}</p>
              </div>
              <button
                type="button"
                role="switch"
                aria-checked={on}
                aria-label={on ? (es ? "Apagar" : "Turn off") : es ? "Encender" : "Turn on"}
                onClick={() => void change({ power: !on })}
                className={cn("grid h-12 w-12 place-items-center rounded-full transition", on ? "bg-amber-400 text-black" : "bg-white/10 text-white")}
              >
                {busy ? <Loader2 className="h-5 w-5 animate-spin" /> : <Power className="h-5 w-5" />}
              </button>
            </div>

            <label className="mt-5 block text-sm text-white/70">
              {es ? "Brillo" : "Brightness"} · {shownBright}%
              <input
                type="range"
                className="lumi-range mt-2 w-full"
                min={1}
                max={100}
                value={shownBright}
                aria-label={es ? "Brillo" : "Brightness"}
                style={{ ["--fill" as string]: `${shownBright}%` }}
                onChange={(e) => slide(Number(e.target.value))}
              />
            </label>

            <p className="mt-4 text-sm text-white/70">{es ? "Color" : "Color"}</p>
            <div className="mt-2 grid grid-cols-5 gap-2">
              {COLORS.map((c) => (
                <button
                  key={c.value}
                  type="button"
                  aria-label={es ? c.es : c.en}
                  onClick={() => void change({ color: c.value })}
                  className={cn(
                    "h-11 rounded-2xl border transition active:scale-95",
                    on && !s.effect && s.color?.toLowerCase() === c.value ? "border-white ring-2 ring-white/70" : "border-white/20",
                  )}
                  style={{ background: c.value, boxShadow: `0 0 14px ${c.value}66` }}
                />
              ))}
            </div>

            {info.scenes && Object.keys(info.scenes).length > 0 && (
              <>
                <p className="mt-4 text-sm text-white/70">{es ? "Escenas" : "Scenes"}</p>
                <div className="mt-2 flex flex-wrap gap-2">
                  {Object.entries(info.scenes).map(([name, sc]) => (
                    <button
                      key={name}
                      type="button"
                      onClick={() => void change({ scene: name })}
                      className="flex h-10 items-center gap-2 rounded-full bg-white/10 px-4 text-sm transition hover:bg-white/20 active:scale-95"
                    >
                      <span className="h-3 w-3 rounded-full" style={{ background: sc.color ?? "#fff" }} />
                      {name}
                    </button>
                  ))}
                </div>
              </>
            )}

            <p className="mt-4 text-sm text-white/70">{es ? "Efectos" : "Effects"}</p>
            <div className="mt-2 flex flex-wrap gap-2">
              {EFFECTS.filter((e) => !info.effects || info.effects.includes(e.value)).map((e) => (
                <button
                  key={e.value}
                  type="button"
                  onClick={() => void change({ effect: e.value })}
                  className={cn(
                    "h-10 rounded-full px-4 text-sm transition active:scale-95",
                    on && s.effect === e.value ? "bg-white/30 text-white" : "bg-white/10 text-white/80 hover:bg-white/20",
                  )}
                >
                  {es ? e.es : e.en}
                </button>
              ))}
            </div>
            {on && s.effect && (
              <label className="mt-4 block text-sm text-white/70">
                {es ? "Velocidad del efecto" : "Effect speed"} · {shownSpeed}
                <input
                  type="range"
                  className="lumi-range mt-2 w-full"
                  min={1}
                  max={100}
                  value={shownSpeed}
                  aria-label={es ? "Velocidad del efecto" : "Effect speed"}
                  style={{ ["--fill" as string]: `${shownSpeed}%` }}
                  onChange={(e) => slideSpeed(Number(e.target.value))}
                />
              </label>
            )}

            <p className="mt-4 text-sm text-white/70">{es ? "Con la música" : "With the music"}</p>
            <div className="mt-2 grid grid-cols-4 gap-2">
              {(
                [
                  ["soft", es ? "Suave" : "Soft"],
                  ["classic", es ? "Clásico" : "Classic"],
                  ["dynamic", es ? "Dinámico" : "Dynamic"],
                  ["disco", "Disco"],
                ] as const
              ).map(([v, text]) => (
                <button key={v} type="button" onClick={() => void change({ music: v })} className="h-10 rounded-full bg-white/10 text-sm text-white/80 transition hover:bg-white/20 active:scale-95">
                  {text}
                </button>
              ))}
            </div>

            <p className="mt-4 text-sm text-white/70">
              {es ? "Apagar en" : "Turn off in"}
              {left != null && <span className="text-white"> · {es ? `se apagan en ${left} min` : `off in ${left} min`}</span>}
            </p>
            <div className="mt-2 grid grid-cols-4 gap-2">
              {[15, 30, 60].map((m) => (
                <button key={m} type="button" onClick={() => void change({ timer_minutes: m })} className="h-10 rounded-full bg-white/10 text-sm text-white/80 transition hover:bg-white/20 active:scale-95">
                  {m} min
                </button>
              ))}
              <button
                type="button"
                disabled={left == null}
                onClick={() => void change({ timer_minutes: 0 })}
                className="h-10 rounded-full bg-white/10 text-sm text-white/80 transition hover:bg-white/20 active:scale-95 disabled:opacity-30"
              >
                {es ? "Quitar" : "Cancel"}
              </button>
            </div>

            <p className="mt-4 text-xs text-white/45">{es ? "Por voz, Nova lo hace todo: colores, efectos, escenas, secuencias, temporizador y horarios." : "By voice Nova does it all: colors, effects, scenes, sequences, timer and schedules."}</p>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
