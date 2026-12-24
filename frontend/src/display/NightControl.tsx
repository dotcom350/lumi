import { Lightbulb, LightbulbOff, Mic, MicOff, Moon, Sun } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useRef, useState } from "react";

import { GlassButton } from "@/components/glass/Glass";
import { api } from "@/lib/api";
import { isNight, nightOverride } from "@/lib/appearance";
import { useDisplay } from "@/lib/store";
import type { Settings } from "@/lib/types";
import { cn } from "@/lib/utils";

export interface NightChange {
  mode?: "auto" | "on" | "off";
  on?: boolean;
  clear?: boolean;
  start?: string;
  end?: string;
  mic_off?: boolean;
  lights_off?: boolean;
}

/** Night mode from the display (the moon button, the index-and-pinky gesture): saved for every display. */
export async function setNight(change: NightChange): Promise<void> {
  const st = useDisplay.getState();
  try {
    const appearance = await api.post<Settings["appearance"]>("/api/night", change);
    const now = useDisplay.getState().settings;
    if (now) st.set({ settings: { ...now, appearance } });
    if (change.on) window.dispatchEvent(new Event("lumi:rest"));
  } catch (e) {
    st.notify((e as Error).message, "error");
  }
}

/** Is it night on this display right now (ticks every 20 s). */
export function useNightNow(): boolean {
  const appearance = useDisplay((s) => s.settings?.appearance);
  const [night, setNightNow] = useState(() => !!appearance && isNight(appearance));
  useEffect(() => {
    if (!appearance) return;
    const check = () => setNightNow(isNight(appearance));
    check();
    const id = window.setInterval(check, 20_000);
    return () => clearInterval(id);
  }, [appearance]);
  return night;
}

/** The moon next to the microphone: night mode now, its hours and whether the microphone sleeps. */
export function NightButton() {
  const a = useDisplay((s) => s.settings?.appearance);
  const es = useDisplay((s) => s.settings?.general.language) === "es";
  const night = useNightNow();
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => !box.current?.contains(e.target as Node) && setOpen(false);
    const id = window.setTimeout(() => setOpen(false), 30_000);
    window.addEventListener("pointerdown", away);
    return () => {
      clearTimeout(id);
      window.removeEventListener("pointerdown", away);
    };
  }, [open]);

  if (!a) return null;
  const forced = nightOverride(a);
  // What is chosen: the schedule, or on / off now (until the schedule's next change).
  const choice: "auto" | "on" | "off" = forced ?? (a.night_mode === "auto" ? "auto" : a.night_mode);
  const status =
    choice === "auto"
      ? night
        ? es
          ? `Activo por horario hasta las ${a.night_end}`
          : `On by schedule until ${a.night_end}`
        : es
          ? `Se activa a las ${a.night_start}`
          : `Starts at ${a.night_start}`
      : choice === "on"
        ? es
          ? forced
            ? `Activado hasta las ${a.night_end}, luego sigue el horario`
            : "Siempre activado"
          : forced
            ? `On until ${a.night_end}, then the schedule`
            : "Always on"
        : es
          ? forced
            ? `Desactivado hasta las ${a.night_start}, luego sigue el horario`
            : "Siempre desactivado"
          : forced
            ? `Off until ${a.night_start}, then the schedule`
            : "Always off";

  return (
    <div ref={box} className="relative">
      <GlassButton label={es ? "Modo noche" : "Night mode"} size="md" active={night} onClick={() => setOpen((o) => !o)} className="text-white">
        <Moon className={cn("h-6 w-6", night && "fill-white")} />
      </GlassButton>
      <AnimatePresence>
        {open && (
          <motion.div
            className="glass absolute bottom-[calc(100%+0.75rem)] right-0 w-[min(22rem,90vw)] rounded-3xl p-5 text-white"
            initial={{ opacity: 0, y: 10, scale: 0.96 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 8, scale: 0.97 }}
            transition={{ type: "spring", stiffness: 380, damping: 30 }}
          >
            <div className="flex items-center gap-3">
              <span className={cn("grid h-11 w-11 place-items-center rounded-full", night ? "bg-indigo-500" : "bg-white/10")}>
                {night ? <Moon className="h-5 w-5 fill-white" /> : <Sun className="h-5 w-5" />}
              </span>
              <div>
                <p className="text-lg font-semibold">{es ? "Modo noche" : "Night mode"}</p>
                <p className="text-sm text-white/70">{status}</p>
              </div>
            </div>

            <div className="mt-4 grid grid-cols-3 gap-1 rounded-2xl bg-white/5 p-1">
              {(
                [
                  ["auto", es ? "Horario" : "Schedule"],
                  ["on", es ? "Activado" : "On"],
                  ["off", es ? "Desactivado" : "Off"],
                ] as const
              ).map(([v, text]) => (
                <button
                  key={v}
                  type="button"
                  onClick={() => {
                    if (v === "auto") void setNight({ clear: true, mode: "auto" });
                    else {
                      if (v === "on") setOpen(false);
                      void setNight({ on: v === "on" });
                    }
                  }}
                  className={cn(
                    "h-11 rounded-xl text-sm font-medium transition",
                    choice === v ? (v === "on" ? "bg-indigo-500 text-white shadow" : "bg-white/20 text-white shadow") : "text-white/60 hover:text-white",
                  )}
                >
                  {text}
                </button>
              ))}
            </div>

            <div className="mt-5 grid grid-cols-2 gap-3">
              {(["start", "end"] as const).map((k) => (
                <label key={k} className="flex flex-col gap-1 text-sm text-white/70">
                  {k === "start" ? (es ? "Se apaga a las" : "Starts at") : es ? "Despierta a las" : "Ends at"}
                  <input
                    type="time"
                    value={k === "start" ? a.night_start : a.night_end}
                    onChange={(e) => e.target.value && void setNight({ [k]: e.target.value })}
                    className="h-11 rounded-xl border border-white/15 bg-white/10 px-3 text-base text-white [color-scheme:dark]"
                  />
                </label>
              ))}
            </div>

            <button
              type="button"
              onClick={() => void setNight({ mic_off: !(a.night_mic_off !== false) })}
              className="mt-4 flex w-full items-center justify-between rounded-2xl bg-white/5 px-4 py-3 text-left text-sm transition hover:bg-white/10"
            >
              <span className="flex items-center gap-3">
                {a.night_mic_off !== false ? <MicOff className="h-5 w-5" /> : <Mic className="h-5 w-5" />}
                {es ? "Micrófono dormido de noche" : "Microphone sleeps at night"}
              </span>
              <span className={cn("h-6 w-10 rounded-full p-0.5 transition", a.night_mic_off !== false ? "bg-emerald-400/80" : "bg-white/20")}>
                <span className={cn("block h-5 w-5 rounded-full bg-white transition", a.night_mic_off !== false && "translate-x-4")} />
              </span>
            </button>

            <button
              type="button"
              onClick={() => void setNight({ lights_off: !a.night_lights_off })}
              className="mt-2 flex w-full items-center justify-between rounded-2xl bg-white/5 px-4 py-3 text-left text-sm transition hover:bg-white/10"
            >
              <span className="flex items-center gap-3">
                {a.night_lights_off ? <LightbulbOff className="h-5 w-5" /> : <Lightbulb className="h-5 w-5" />}
                {es ? "Apagar las luces al activarlo" : "Turn the lights off with it"}
              </span>
              <span className={cn("h-6 w-10 rounded-full p-0.5 transition", a.night_lights_off ? "bg-emerald-400/80" : "bg-white/20")}>
                <span className={cn("block h-5 w-5 rounded-full bg-white transition", a.night_lights_off && "translate-x-4")} />
              </span>
            </button>

            <p className="mt-3 text-xs text-white/45">
              {es
                ? "Al activarlo la pantalla queda negra con solo el reloj; un toque la despierta. Gesto: índice y meñique arriba, mantenido."
                : "Turning it on leaves a black screen with only the clock; a tap wakes it. Gesture: hold up your index and little finger."}
            </p>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
