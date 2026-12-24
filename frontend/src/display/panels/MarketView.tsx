import { X } from "lucide-react";
import { animate, AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useEffect, useMemo, useRef, useState } from "react";

import { api } from "@/lib/api";
import { useDisplay } from "@/lib/store";
import type { MarketPanel, Point } from "@/lib/types";
import { cn } from "@/lib/utils";

import { Backdrop } from "./Backdrop";
import { SpeechBar } from "./SpeechBar";

const N = 120; // every line is resampled to this many points, so a new range morphs smoothly
const MAIN = ["#67e8f9", "#c4b5fd"];
const OTHER = ["#fcd34d", "#fb7185"];

const ICONS: Record<string, { mark: string; bg: string }> = {
  BTC: { mark: "₿", bg: "#f7931a" },
  ETH: { mark: "Ξ", bg: "#627eea" },
  SOL: { mark: "◎", bg: "linear-gradient(135deg,#9945ff,#14f195)" },
  DOGE: { mark: "Ð", bg: "#c2a633" },
  USDT: { mark: "₮", bg: "#26a17b" },
  USDC: { mark: "$", bg: "#2775ca" },
  XRP: { mark: "✕", bg: "#23292f" },
  LTC: { mark: "Ł", bg: "#345d9d" },
  ADA: { mark: "₳", bg: "#0033ad" },
  BNB: { mark: "◆", bg: "#f3ba2f" },
};
// Currencies get their sign on a colour (flag emoji show as "US" letters on Windows).
const CURRENCIES: Record<string, { mark: string; bg: string }> = {
  USD: { mark: "$", bg: "linear-gradient(135deg,#1e3a8a,#2563eb)" },
  EUR: { mark: "€", bg: "linear-gradient(135deg,#1e3a8a,#4f46e5)" },
  GBP: { mark: "£", bg: "linear-gradient(135deg,#7f1d1d,#1e3a8a)" },
  CAD: { mark: "C$", bg: "linear-gradient(135deg,#b91c1c,#ef4444)" },
  MXN: { mark: "$", bg: "linear-gradient(135deg,#166534,#b91c1c)" },
  CHF: { mark: "Fr", bg: "#dc2626" },
  JPY: { mark: "¥", bg: "linear-gradient(135deg,#be123c,#f43f5e)" },
  CNY: { mark: "¥", bg: "linear-gradient(135deg,#b91c1c,#f59e0b)" },
  AUD: { mark: "A$", bg: "linear-gradient(135deg,#1e3a8a,#0ea5e9)" },
  BRL: { mark: "R$", bg: "linear-gradient(135deg,#15803d,#facc15)" },
  DKK: { mark: "kr", bg: "#c2410c" },
  NOK: { mark: "kr", bg: "#b91c1c" },
  SEK: { mark: "kr", bg: "linear-gradient(135deg,#1d4ed8,#facc15)" },
  PAB: { mark: "B/", bg: "linear-gradient(135deg,#1d4ed8,#dc2626)" },
  CUP: { mark: "₱", bg: "linear-gradient(135deg,#1d4ed8,#dc2626)" },
  MLC: { mark: "M", bg: "linear-gradient(135deg,#0f766e,#14b8a6)" },
  CLA: { mark: "C", bg: "linear-gradient(135deg,#0f766e,#22c55e)" },
  ZELLE: { mark: "Z", bg: "#6d28d9" },
};

function decimals(v: number) {
  const a = Math.abs(v);
  return a >= 1 ? 2 : a >= 0.01 ? 4 : 6;
}

/** $96,420.50 · 970 CUP · 0.9365 EUR */
export function money(v: number, p: Pick<MarketPanel, "symbol" | "quote">, fixed?: number) {
  const d = fixed ?? decimals(v);
  const whole = Math.abs(v) >= 100 && Number.isInteger(Math.round(v * 100) / 100) && p.quote === "CUP";
  const n = Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: whole ? 0 : Math.min(2, d), maximumFractionDigits: d });
  const sign = v < 0 ? "−" : "";
  return p.symbol ? `${sign}${p.symbol}${n}` : `${sign}${n} ${p.quote}`;
}

const compact = (v: number) => new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 }).format(v);
const signed = (v: number, s: string) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${s}`;

function resample(points: Point[], t0: number, t1: number): Point[] {
  if (!points.length) return [];
  const out: Point[] = [];
  let j = 0;
  for (let i = 0; i < N; i++) {
    const t = t0 + ((t1 - t0) * i) / (N - 1);
    while (j < points.length - 2 && points[j + 1][0] < t) j++;
    const [ta, va] = points[j];
    const [tb, vb] = points[Math.min(j + 1, points.length - 1)];
    const f = tb === ta ? 0 : Math.max(0, Math.min(1, (t - ta) / (tb - ta)));
    out.push([t, va + (vb - va) * f]);
  }
  return out;
}

function niceTicks(min: number, max: number, count = 5) {
  return Array.from({ length: count }, (_, i) => min + ((max - min) * i) / (count - 1));
}

function timeLabel(t: number, range: string, lang: string) {
  const d = new Date(t);
  const loc = lang === "es" ? "es-ES" : "en-US";
  if (range === "1h" || range === "24h") return d.toLocaleTimeString(loc, { hour: "2-digit", minute: "2-digit", hour12: false });
  if (range === "7d") return d.toLocaleDateString(loc, { weekday: "short", day: "numeric" });
  if (range === "1m") return d.toLocaleDateString(loc, { day: "numeric", month: "short" });
  return d.toLocaleDateString(loc, { month: "short" });
}

const RANGE_NAMES: Record<string, [string, string]> = { "1h": ["1H", "1H"], "24h": ["24H", "24H"], "7d": ["7D", "7D"], "1m": ["1M", "1M"], "1y": ["1A", "1Y"] };

/** A number that counts from its last value to the new one. */
function Counter({ value, format }: { value: number; format: (v: number) => string }) {
  const [shown, setShown] = useState(value * 0.985);
  const from = useRef(value * 0.985);
  useEffect(() => {
    const ctl = animate(from.current, value, { duration: 1.4, ease: [0.16, 1, 0.3, 1], onUpdate: (v) => setShown(v) });
    from.current = value;
    return () => ctl.stop();
  }, [value]);
  return <>{format(shown)}</>;
}

/**
 * Market View, full screen: the price big, its change, a glowing chart of the chosen range (tap
 * another), yesterday's point, a second asset to compare, the highs and lows when the trend is
 * explained, and what the assistant says, in step with its voice.
 */
export function MarketView({ panel, onClose, onChange }: { panel: MarketPanel; onClose: () => void; onChange: (p: MarketPanel) => void }) {
  const lang = panel.lang;
  const es = lang === "es";
  const reduced = useReducedMotion() || document.documentElement.classList.contains("lite");
  const speech = useDisplay((s) => s.speech);
  const startTurn = useRef(speech.turn);
  const [loading, setLoading] = useState<string | null>(null);

  const up = (panel.change_pct ?? 0) >= 0;
  const trendDir = panel.trend.direction ?? (up ? "up" : "down");
  const glow: [string, string] =
    trendDir === "up" ? ["rgb(45 212 191 / .26)", "rgb(167 139 250 / .30)"] : trendDir === "down" ? ["rgb(244 63 94 / .24)", "rgb(167 139 250 / .28)"] : ["rgb(56 189 248 / .24)", "rgb(167 139 250 / .28)"];

  // ------------------------------------------------------------ chart geometry
  const chart = useMemo(() => {
    const s = panel.series;
    if (s.length < 2) return null;
    const t0 = s[0][0];
    const t1 = s[s.length - 1][0];
    const other = panel.compare?.series.filter(([t]) => t >= t0 - 1 && t <= t1 + 1) ?? [];
    const pct = !!panel.compare && !panel.compare.same_scale;
    const norm = (pts: Point[]): Point[] => (pct && pts.length ? pts.map(([t, v]) => [t, (v / pts[0][1] - 1) * 100]) : pts);
    const a = resample(norm(s), t0, t1);
    const b = other.length > 1 ? resample(norm(other), Math.max(t0, other[0][0]), Math.min(t1, other[other.length - 1][0])) : [];
    const values = [...a, ...b].map(([, v]) => v);
    let lo = Math.min(...values);
    let hi = Math.max(...values);
    const flat = hi === lo && !b.length; // the rate didn't move at all in this range
    if (hi === lo) {
      hi += Math.abs(hi) * 0.01 || 1;
      lo -= Math.abs(lo) * 0.01 || 1;
    }
    const pad = (hi - lo) * 0.1;
    lo -= pad;
    hi += pad;
    const x = (t: number) => ((t - t0) / (t1 - t0)) * 100;
    const y = (v: number) => (1 - (v - lo) / (hi - lo)) * 100;
    const path = (pts: Point[]) => pts.map(([t, v], i) => `${i ? "L" : "M"}${x(t).toFixed(2)},${y(v).toFixed(2)}`).join(" ");
    const line = path(a);
    return {
      t0, t1, lo, hi, x, y, pct, line, flat,
      area: `${line} L100,100 L0,100 Z`,
      other: b.length ? path(b) : null,
      last: a[a.length - 1],
      ticks: niceTicks(lo + pad, hi - pad),
      times: Array.from({ length: 6 }, (_, i) => t0 + ((t1 - t0) * i) / 5),
    };
  }, [panel.series, panel.compare]);

  const yLabel = (v: number) => (chart?.pct ? `${v >= 0 ? "+" : ""}${v.toFixed(1)}%` : money(v, panel, Math.abs(v) >= 100 ? 2 : undefined));

  const yesterdayAt = panel.yesterday && chart && panel.yesterday.t >= chart.t0 && panel.yesterday.t <= chart.t1 ? panel.yesterday : null;
  const pointAt = panel.point && chart && panel.point.t >= chart.t0 - 1 && panel.point.t <= chart.t1 + 1 ? panel.point : null;
  // The day asked about, or yesterday when that was the question: a marker slides to it.
  const marker = chart?.pct
    ? null
    : pointAt
      ? { t: pointAt.t, v: pointAt.v, label: pointAt.label }
      : panel.focus === "yesterday" && yesterdayAt
        ? { t: yesterdayAt.t, v: yesterdayAt.v, label: es ? "Ayer" : "Yesterday" }
        : null;

  const pickRange = async (range: string) => {
    if (range === panel.range || loading) return;
    setLoading(range);
    try {
      const q = panel.query;
      const params = new URLSearchParams({ asset: q.asset, range, lang });
      if (q.quote) params.set("quote", q.quote);
      if (q.compare) params.set("compare", q.compare);
      if (q.market) params.set("market", q.market);
      if (q.date) params.set("date", q.date);
      onChange(await api.get<MarketPanel>(`/api/market?${params}`));
    } catch {
      useDisplay.getState().notify(es ? "No se pudo cargar ese rango" : "Couldn't load that range", "error");
    } finally {
      setLoading(null);
    }
  };

  const icon = ICONS[panel.code];
  const caption = speech.turn >= startTurn.current ? speech.text : "";
  const updated = panel.source_label || (panel.updated ? new Date(panel.updated).toLocaleString(es ? "es-ES" : "en-US", { hour: "2-digit", minute: "2-digit", day: "numeric", month: "short" }) : "");

  return (
    <motion.div className="fixed inset-0 z-[55] text-white" exit={{ opacity: 1 }} transition={{ duration: 0.6 }} role="dialog" aria-label={panel.name}>
      <Backdrop dim={0.6} blur={44} glow={glow} grain />
      <motion.div
        className="absolute inset-0 flex flex-col overflow-hidden px-[max(1.25rem,5vw)]"
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0 }}
        transition={{ duration: 0.6 }}
      >

      <header className="relative flex flex-col items-center gap-1.5 pt-[max(1.5rem,env(safe-area-inset-top))] text-center">
        <motion.h1
          className="text-[clamp(0.8rem,1.9vmin,1.05rem)] font-medium uppercase tracking-[0.55em] text-white/80"
          initial={{ opacity: 0, letterSpacing: "0.2em" }}
          animate={{ opacity: 1, letterSpacing: "0.55em" }}
          transition={{ duration: 1.2 }}
        >
          {es ? "Mercado en tiempo real" : "Live market"}
        </motion.h1>
        <p className="text-[clamp(0.75rem,1.7vmin,0.95rem)] tracking-[0.12em] text-white/55">
          {panel.source}
          {updated ? ` · ${updated}` : ""}
        </p>
        <button
          type="button"
          onClick={onClose}
          aria-label={es ? "Cerrar" : "Close"}
          className="absolute right-0 top-[max(1rem,env(safe-area-inset-top))] grid h-12 w-12 place-items-center rounded-full text-white/70 transition hover:bg-white/10 hover:text-white"
        >
          <X className="h-7 w-7" strokeWidth={1.5} />
        </button>
      </header>

      {/* ------------------------------------------------ price */}
      <section className="relative mt-[2vh] flex flex-wrap items-end justify-between gap-x-6 gap-y-2">
        <div>
          <motion.div className="flex items-center gap-3" key={panel.key} initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }}>
            {icon ? (
              <span className="grid h-10 w-10 place-items-center rounded-full text-xl font-bold" style={{ background: icon.bg }}>
                {icon.mark}
              </span>
            ) : (
              <span
                className="grid h-10 w-10 place-items-center rounded-full bg-white/10 text-lg font-bold tracking-tight"
                style={CURRENCIES[panel.code] ? { background: CURRENCIES[panel.code].bg } : undefined}
              >
                {CURRENCIES[panel.code]?.mark ?? panel.code.slice(0, 1)}
              </span>
            )}
            <span className="text-[clamp(1.2rem,3vmin,1.8rem)]">
              <b className="font-semibold">{panel.name}</b>
              <span className="text-white/70"> · {panel.pair}</span>
            </span>
          </motion.div>
          <div className="tabular mt-1 text-[clamp(2.2rem,10vmin,7.5rem)] font-semibold leading-none tracking-[-0.03em]" style={{ textShadow: reduced ? undefined : "0 0 40px rgb(255 255 255 / .18)" }}>
            <Counter value={panel.price} format={(v) => money(v, panel)} />
          </div>
          {panel.change_pct != null && (
            <motion.div
              key={`${panel.key}-${panel.range}`}
              className={cn("mt-2 text-[clamp(1.1rem,3vmin,1.9rem)] font-medium", up ? "text-emerald-300" : "text-rose-400")}
              initial={{ opacity: 0, y: 6 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ delay: 0.5 }}
            >
              {signed(panel.change_pct, `${Math.abs(panel.change_pct).toFixed(2)}%`)} · {RANGE_NAMES[panel.range]?.[es ? 0 : 1].toLowerCase().replace("h", " h") ?? panel.range}
            </motion.div>
          )}
        </div>

        <div className="mb-3 flex divide-x divide-white/15">
          {panel.yesterday && (
            <div className="px-8 first:pl-0">
              <div className="text-[clamp(0.85rem,2vmin,1.15rem)] text-white/65">{es ? "Ayer" : "Yesterday"}</div>
              <div className="tabular text-[clamp(1.4rem,3.8vmin,2.4rem)] font-medium">{money(panel.yesterday.v, panel)}</div>
            </div>
          )}
          {panel.change_abs != null && (
            <div className="px-8 last:pr-0">
              <div className="text-[clamp(0.85rem,2vmin,1.15rem)] text-white/65">{es ? "Variación" : "Change"}</div>
              <div className={cn("tabular text-[clamp(1.4rem,3.8vmin,2.4rem)] font-medium", panel.change_abs >= 0 ? "text-emerald-300" : "text-rose-400")}>
                {signed(panel.change_abs, money(Math.abs(panel.change_abs), panel))}
              </div>
            </div>
          )}
          {panel.compare && (
            <div className="px-8 last:pr-0">
              <div className="flex items-center gap-2 text-[clamp(0.85rem,2vmin,1.15rem)] text-white/65">
                <span className="h-2 w-5 rounded-full" style={{ background: `linear-gradient(90deg, ${OTHER[0]}, ${OTHER[1]})` }} />
                {panel.compare.name}
              </div>
              <div className="tabular text-[clamp(1.4rem,3.8vmin,2.4rem)] font-medium">
                {money(panel.compare.price, { symbol: panel.symbol, quote: panel.compare.pair.split("/")[1] ?? panel.quote })}
                {panel.compare.change_pct != null && (
                  <span className={cn("ml-2 text-[0.55em]", panel.compare.change_pct >= 0 ? "text-emerald-300" : "text-rose-400")}>
                    {signed(panel.compare.change_pct, `${Math.abs(panel.compare.change_pct).toFixed(2)}%`)}
                  </span>
                )}
              </div>
            </div>
          )}
        </div>
      </section>

      {/* ------------------------------------------------ ranges */}
      <nav className="relative mt-[2vh] flex gap-2" aria-label={es ? "Periodo" : "Range"}>
        {panel.ranges.map((r) => (
          <button
            key={r}
            type="button"
            onClick={() => pickRange(r)}
            className={cn(
              "relative rounded-full px-5 py-1.5 text-[clamp(0.85rem,2vmin,1.1rem)] font-medium tracking-[0.15em] transition",
              r === panel.range ? "text-white" : "text-white/60 hover:text-white",
              loading === r && "animate-pulse",
            )}
          >
            {r === panel.range && (
              <motion.span layoutId="market-range" className="absolute inset-0 rounded-full border border-white/40 bg-white/10 shadow-[0_0_18px_rgb(196_181_253/.35)]" />
            )}
            <span className="relative">{RANGE_NAMES[r]?.[es ? 0 : 1] ?? r}</span>
          </button>
        ))}
      </nav>

      {/* ------------------------------------------------ chart */}
      <div className="relative mb-7 mt-[2vh] min-h-[22vh] flex-1 pr-[clamp(5rem,12vw,9rem)]">
        {chart ? (
          <div className="relative h-full w-full">
            {chart.ticks.map((v) => (
              <div key={v} className="absolute left-0 right-0 border-t border-dashed border-white/10" style={{ top: `${chart.y(v)}%` }}>
                <span className="tabular absolute left-full top-0 ml-3 -translate-y-1/2 whitespace-nowrap text-[clamp(0.7rem,1.7vmin,0.95rem)] text-white/65">{yLabel(v)}</span>
              </div>
            ))}
            {!reduced && (
              <motion.svg
                key={`glow-${panel.key}-${panel.range}`}
                className="pointer-events-none absolute inset-0 h-full w-full overflow-visible"
                style={{ filter: "blur(6px)" }}
                viewBox="0 0 100 100"
                preserveAspectRatio="none"
                aria-hidden
                initial={{ opacity: 0 }}
                animate={{ opacity: 0.55 }}
                transition={{ duration: 0.8, delay: 1.4 }}
              >
                <defs>
                  <linearGradient id="mv-glow" gradientUnits="userSpaceOnUse" x1="0" x2="100" y1="0" y2="0">
                    <stop offset="0%" stopColor={MAIN[0]} />
                    <stop offset="100%" stopColor={MAIN[1]} />
                  </linearGradient>
                </defs>
                <path d={chart.line} fill="none" stroke="url(#mv-glow)" strokeWidth={8} vectorEffect="non-scaling-stroke" />
              </motion.svg>
            )}
            <svg className="absolute inset-0 h-full w-full overflow-visible" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden>
              <defs>
                <linearGradient id="mv-line" gradientUnits="userSpaceOnUse" x1="0" x2="100" y1="0" y2="0">
                  <stop offset="0%" stopColor={MAIN[0]} />
                  <stop offset="100%" stopColor={MAIN[1]} />
                </linearGradient>
                <linearGradient id="mv-other" gradientUnits="userSpaceOnUse" x1="0" x2="100" y1="0" y2="0">
                  <stop offset="0%" stopColor={OTHER[0]} />
                  <stop offset="100%" stopColor={OTHER[1]} />
                </linearGradient>
                {/* The lines draw in from the left: a clip that grows. (pathLength dashes break with a
                    non-scaling stroke on a stretched viewBox, leaving gaps in the line.) */}
                <clipPath id="mv-reveal">
                  <motion.rect
                    key={`reveal-${panel.key}-${panel.range}`}
                    x={-2}
                    y={-10}
                    height={120}
                    initial={{ width: reduced ? 104 : 0 }}
                    animate={{ width: 104 }}
                    transition={{ duration: 1.6, ease: "easeInOut" }}
                  />
                </clipPath>
                <linearGradient id="mv-area" x1="0" x2="0" y1="0" y2="1">
                  <stop offset="0%" stopColor={MAIN[1]} stopOpacity="0.32" />
                  <stop offset="100%" stopColor={MAIN[0]} stopOpacity="0" />
                </linearGradient>
              </defs>
              <motion.path key={`area-${panel.key}-${panel.range}`} d={chart.area} fill="url(#mv-area)" initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 0.9, delay: 0.5 }} />
              <motion.path
                key={`line-${panel.key}-${panel.range}`}
                d={chart.line}
                fill="none"
                stroke="url(#mv-line)"
                strokeWidth={2.5}
                strokeLinejoin="round"
                vectorEffect="non-scaling-stroke"
                  clipPath="url(#mv-reveal)"
              />
              {chart.other && (
                <motion.path
                  key={`other-${panel.compare?.code}-${panel.range}`}
                  d={chart.other}
                  fill="none"
                  stroke="url(#mv-other)"
                  strokeWidth={2.5}
                  strokeLinejoin="round"
                  vectorEffect="non-scaling-stroke"
                  clipPath="url(#mv-reveal)"
                  initial={{ opacity: 0 }}
                  animate={{ opacity: 1 }}
                  transition={{ duration: 0.6, delay: 0.4 }}
                />
              )}
            </svg>

            {chart.flat && (
              <motion.div
                className="absolute left-1/2 -translate-x-1/2 -translate-y-[160%] rounded-full border border-white/20 bg-black/30 px-4 py-1.5 text-[clamp(0.8rem,1.9vmin,1.05rem)] text-white/80 backdrop-blur-md"
                style={{ top: `${chart.y(chart.last[1])}%` }}
                initial={{ opacity: 0, y: 6 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ delay: 1.6 }}
              >
                {es ? "Sin cambios en este periodo" : "No change in this period"} · {money(chart.last[1], panel)}
              </motion.div>
            )}

            {/* latest price */}
            <motion.div
              className="absolute h-3.5 w-3.5 -translate-x-1/2 -translate-y-1/2 rounded-full bg-white shadow-[0_0_16px_4px_rgb(196_181_253/.8)]"
              animate={{ left: `${chart.x(chart.last[0])}%`, top: `${chart.y(chart.last[1])}%` }}
              transition={{ duration: 0.9 }}
            >
              {!reduced && <span className="absolute inset-0 animate-ping rounded-full bg-white/60" />}
            </motion.div>

            {/* yesterday */}
            <AnimatePresence>
              {marker && chart && (
                <motion.div
                  key={`marker-${marker.t}`}
                  className="absolute inset-y-0"
                  initial={{ left: "100%", opacity: 0 }}
                  animate={{ left: `${chart.x(marker.t)}%`, opacity: 1 }}
                  exit={{ opacity: 0 }}
                  transition={{ type: "spring", stiffness: 50, damping: 16, delay: 0.8 }}
                >
                  <div className="absolute inset-y-0 border-l border-dashed border-white/60" />
                  <div
                    className="absolute h-3.5 w-3.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-white bg-[#0b0d18]"
                    style={{ top: `${chart.y(marker.v)}%` }}
                  />
                  <div
                    className={cn(
                      "absolute whitespace-nowrap rounded-full border border-white/30 bg-black/40 px-4 py-1.5 text-[clamp(0.8rem,1.9vmin,1.05rem)] backdrop-blur-md",
                      // kept inside the chart near its edges
                      chart.y(marker.v) < 28 ? "translate-y-[70%]" : "-translate-y-[170%]",
                      chart.x(marker.t) < 15 ? "-translate-x-4" : chart.x(marker.t) > 85 ? "-translate-x-[calc(100%-1rem)]" : "-translate-x-1/2",
                    )}
                    style={{ top: `${chart.y(marker.v)}%` }}
                  >
                    {marker.label} · {money(marker.v, panel)}
                  </div>
                </motion.div>
              )}
            </AnimatePresence>

            {/* highs, lows and big moves while the trend is explained */}
            {!chart.pct &&
              panel.highlights.map((h, i) => (
                <motion.div
                  key={`${panel.id}-${h.t}`}
                  className="absolute"
                  style={{ left: `${chart.x(h.t)}%`, top: `${chart.y(h.v)}%` }}
                  initial={{ opacity: 0, scale: 0.4 }}
                  animate={{ opacity: 1, scale: 1 }}
                  transition={{ delay: 1.2 + i * 1.1, type: "spring", stiffness: 200, damping: 16 }}
                >
                  <span className="absolute h-4 w-4 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-amber-200 bg-amber-300/30 shadow-[0_0_18px_rgb(252_211_77/.8)]" />
                  <span className="absolute -translate-x-1/2 -translate-y-[160%] whitespace-nowrap rounded-full bg-black/55 px-3 py-1 text-[clamp(0.7rem,1.6vmin,0.9rem)] text-amber-100">
                    {h.label} · {money(h.v, panel)}
                  </span>
                </motion.div>
              ))}

            <div className="absolute inset-x-0 top-full mt-2 h-6">
              {chart.times.map((t, i) => (
                <span
                  key={t}
                  className="absolute -translate-x-1/2 whitespace-nowrap text-[clamp(0.7rem,1.7vmin,0.95rem)] text-white/60"
                  style={{ left: `${(i / 5) * 100}%` }}
                >
                  {timeLabel(t, panel.range, lang)}
                </span>
              ))}
            </div>
          </div>
        ) : (
          <div className="grid h-full place-items-center text-white/50">{es ? "Aún no hay histórico para este periodo" : "No history for this range yet"}</div>
        )}
      </div>

      {/* ------------------------------------------------ stats */}
      {panel.stats.length > 0 && (
        <section className="relative mt-[2vh] grid border-t border-white/10 pt-[2vh] [@media(max-height:560px)]:hidden" style={{ gridTemplateColumns: `repeat(${Math.min(4, panel.stats.length)}, minmax(0, 1fr))` }}>
          {panel.stats.slice(0, 4).map((s, i) => (
            <motion.div
              key={s.label}
              className="border-white/15 px-4 text-center [&:not(:first-child)]:border-l"
              initial={{ opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ delay: 0.6 + i * 0.12 }}
            >
              <div className="text-[clamp(0.8rem,1.9vmin,1.05rem)] text-white/65">{s.label}</div>
              <div className="tabular text-[clamp(1.1rem,3vmin,1.9rem)] font-medium">
                {s.format === "price" && typeof s.value === "number" ? money(s.value, panel) : s.format === "compact" && typeof s.value === "number" ? `${panel.symbol}${compact(s.value)}` : s.value}
              </div>
            </motion.div>
          ))}
        </section>
      )}

      <footer className="relative flex flex-col items-center gap-3 pb-[max(1.25rem,env(safe-area-inset-bottom))] pt-[2.5vh] [@media(max-height:560px)]:-mb-4 [@media(max-height:560px)]:-mt-5 [@media(max-height:560px)]:scale-[0.7]">
        <SpeechBar progress={speech.turn >= startTurn.current ? speech.progress : null} />
        <AnimatePresence mode="wait">
          {caption && (
            <motion.p
              key={speech.turn}
              className="max-w-[min(56rem,90vw)] [@media(max-height:560px)]:hidden text-center text-[clamp(0.95rem,2.4vmin,1.35rem)] italic text-white/85"
              initial={{ opacity: 0, y: 6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0 }}
            >
              {caption.length > 220 ? `…${caption.slice(-220)}` : caption}
            </motion.p>
          )}
        </AnimatePresence>
      </footer>
      </motion.div>
    </motion.div>
  );
}
