import { Mic, MicOff, Moon, Sun } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useRef, useState } from "react";

import { GlassButton } from "@/components/glass/Glass";
import { api } from "@/lib/api";
import { isNight } from "@/lib/appearance";
import { useDisplay } from "@/lib/store";
import type { Settings } from "@/lib/types";
import { cn } from "@/lib/utils";

export interface NightChange {
  on?: boolean;
  clear?: boolean;
  start?: string;
  end?: string;
  mic_off?: boolean;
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
  const overridden = !!a.night_override && !!a.night_override_at;
  const scheduled = a.night_mode === "auto";
  const until = night ? a.night_end : a.night_start;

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
            <div className="flex items-center justify-between gap-3">
              <div>
                <p className="text-lg font-semibold">{es ? "Modo noche" : "Night mode"}</p>
                <p className="text-sm text-white/65">
                  {night
                    ? es
                      ? `Activo hasta las ${until}`
                      : `On until ${until}`
                    : scheduled
                      ? es
                        ? `Empieza a las ${until}`
                        : `Starts at ${until}`
                      : es
                        ? "Apagado"
                        : "Off"}
                </p>
              </div>
              <button
                type="button"
                onClick={() => {
                  if (!night) setOpen(false);
                  void setNight({ on: !night });
                }}
                className={cn(
                  "flex h-11 items-center gap-2 rounded-full px-4 text-sm font-medium transition",
                  night ? "bg-white/15 hover:bg-white/25" : "bg-indigo-500/80 hover:bg-indigo-500",
                )}
              >
                {night ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
                {night ? (es ? "Desactivar" : "Turn off") : es ? "Activar" : "Turn on"}
              </button>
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

            {overridden && (
              <button type="button" onClick={() => void setNight({ clear: true })} className="mt-3 w-full text-center text-sm text-white/60 underline-offset-4 hover:underline">
                {es ? "Volver al horario automático" : "Back to the schedule"}
              </button>
            )}
            <p className="mt-3 text-xs text-white/45">{es ? "Gesto: índice y meñique arriba, mantenido, para activar o desactivar." : "Gesture: hold up your index and little finger to turn it on or off."}</p>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
