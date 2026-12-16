import { CalendarDays, Library, MapPin, Mic, MicOff, Music2, Play, Radio, Search, Timer as TimerIcon, Tv, Wifi, WifiOff, X } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { type ReactNode, useEffect, useMemo, useState } from "react";

import { Glass } from "@/components/glass/Glass";
import { WeatherIcon } from "@/components/glass/WeatherIcon";
import { api, artUrl } from "@/lib/api";
import { locale, type StringKey, t } from "@/lib/i18n";
import { type SearchTab, useDisplay } from "@/lib/store";
import { formatClock, useNow } from "@/lib/time";
import type { CalendarEvent, Lang, MediaItem, Settings, Timer, Weather } from "@/lib/types";
import { cn } from "@/lib/utils";

import { nowPlaying, usePlay } from "./media";
import { MiniPlayer } from "./MiniPlayer";
import { hue } from "./MusicPlayer";

const spring = { type: "spring", stiffness: 260, damping: 30 } as const;
const rise = { hidden: { opacity: 0, y: 16 }, show: { opacity: 1, y: 0, transition: spring } };

/**
 * Home. Active (someone is using it): clock, weather, search, quick launch and
 * "continue listening". Resting: a calm clock. At night while resting: dim clock only.
 */
export function Ambient({ settings, weather, night, idle }: { settings: Settings; weather: Weather | null; night: boolean; idle: boolean }) {
  const now = useNow("second");
  const lang = settings.general.language;
  const mode = night ? "night" : idle ? "calm" : "active";
  return (
    <motion.main
      className="@container relative h-full w-full"
      initial={{ opacity: 0, scale: 0.98 }}
      animate={{ opacity: 1, scale: 1 }}
      exit={{ opacity: 0, scale: 1.02 }}
      transition={{ duration: 0.6, ease: [0.22, 1, 0.36, 1] }}
    >
      <AnimatePresence mode="wait" initial={false}>
        {mode === "active" ? (
          <ActiveHome key="active" settings={settings} weather={weather} now={now} />
        ) : (
          <RestingHome key={mode} settings={settings} weather={weather} now={now} night={night} />
        )}
      </AnimatePresence>
      {mode !== "night" && <StatusIcons lang={lang} show={settings.appearance.show_device_status} />}
    </motion.main>
  );
}

// ---------------------------------------------------------------------- resting / night
function RestingHome({ settings, weather, now, night }: { settings: Settings; weather: Weather | null; now: Date; night: boolean }) {
  const { general: g, appearance: a } = settings;
  const timers = useDisplay((s) => s.timers);
  const navigate = useDisplay((s) => s.navigate);
  const hasMedia = useHasMedia();

  // Burn-in protection: the night clock drifts a few percent every minute.
  const drift = useMemo(() => {
    if (!night) return { x: 0, y: 0 };
    const m = now.getMinutes();
    return { x: Math.sin(m * 1.7) * 4, y: Math.cos(m * 1.3) * 5 };
  }, [night, now.getMinutes()]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <motion.div
      className="flex h-full w-full flex-col items-center justify-center gap-[clamp(1rem,4vmin,3rem)] px-[max(1.25rem,env(safe-area-inset-left))] py-[max(1.25rem,env(safe-area-inset-top))]"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      transition={{ duration: 0.5 }}
    >
      <motion.div animate={{ x: `${drift.x}vw`, y: `${drift.y}vh` }} transition={{ duration: 8, ease: "easeInOut" }} className={cn("flex flex-col items-center", night && "opacity-60")}>
        <Clock now={now} format={g.clock_format} style={a.clock_style} timeZone={g.timezone} night={night} size="clamp(4.5rem, min(22vmin, 19vw), 17rem)" />
        {a.show_date && <DateLine now={now} lang={g.language} timeZone={g.timezone} className={cn("mt-[clamp(0.25rem,1vmin,1rem)] text-[clamp(1rem,2.6vmin,2rem)]", night && "text-white/50")} />}
      </motion.div>
      {!night && (
        <motion.section
          className="grid w-full max-w-[min(56rem,100%)] grid-cols-1 gap-[clamp(0.75rem,2vmin,1.25rem)] @[34rem]:grid-cols-2"
          initial="hidden"
          animate="show"
          variants={{ hidden: {}, show: { transition: { staggerChildren: 0.06, delayChildren: 0.1 } } }}
        >
          {a.show_weather && weather && (
            <Card onClick={() => navigate("weather")} label={t(g.language, "weather")}>
              <WeatherCard weather={weather} lang={g.language} />
            </Card>
          )}
          {timers.length > 0 && (
            <Card label={t(g.language, "timers")}>
              <TimersCard timers={timers} lang={g.language} />
            </Card>
          )}
          {hasMedia && (
            <motion.div variants={rise} className="@[34rem]:col-span-2">
              <MiniPlayer onOpen={() => navigate("auto")} />
            </motion.div>
          )}
        </motion.section>
      )}
    </motion.div>
  );
}

// ---------------------------------------------------------------------- active home
const TILES: { tab: SearchTab; label: StringKey | "YouTube" | "Spotify"; sub: StringKey; icon: typeof Tv; color: string }[] = [
  { tab: "youtube", label: "YouTube", sub: "tileYoutube", icon: Tv, color: "#ff3b30" },
  { tab: "radio", label: "radio", sub: "tileRadio", icon: Radio, color: "#ff9f0a" },
  { tab: "local", label: "library", sub: "tileLibrary", icon: Library, color: "#0a84ff" },
  { tab: "spotify", label: "Spotify", sub: "tileSpotify", icon: Music2, color: "#1ed760" },
];

function ActiveHome({ settings, weather, now }: { settings: Settings; weather: Weather | null; now: Date }) {
  const { general: g, appearance: a } = settings;
  const lang = g.language;
  const timers = useDisplay((s) => s.timers);
  const navigate = useDisplay((s) => s.navigate);
  const set = useDisplay((s) => s.set);
  const hasMedia = useHasMedia();
  const spotify = useDisplay((s) => !!s.media?.capabilities?.spotify || !!s.media?.spotify) || settings.media.default_music_provider === "spotify";
  const tiles = TILES.filter((tile) => tile.tab !== "spotify" || spotify);
  const events = useEvents(a.show_events && !!g.calendar_ics_url);
  const hour = Number(new Intl.DateTimeFormat("en-US", { hour: "numeric", hourCycle: "h23", timeZone: g.timezone || undefined }).format(now));
  const greeting = t(lang, hour < 12 ? "goodMorning" : hour < 19 ? "goodAfternoon" : "goodEvening");
  const openSearch = (tab: SearchTab) => {
    set({ searchTab: tab });
    navigate("search");
  };

  return (
    <motion.div
      className="no-scrollbar grid h-full w-full grid-cols-1 content-center gap-[clamp(1rem,3vmin,2.25rem)] overflow-y-auto px-[max(1.25rem,env(safe-area-inset-left))] pb-[max(5.5rem,env(safe-area-inset-bottom))] pt-[max(1.25rem,env(safe-area-inset-top))] landscape:grid-cols-[minmax(0,5fr)_minmax(0,7fr)] landscape:gap-x-[clamp(1.5rem,4vw,4.5rem)] landscape:pb-[max(1.25rem,env(safe-area-inset-bottom))]"
      initial="hidden"
      animate="show"
      exit={{ opacity: 0, transition: { duration: 0.25 } }}
      variants={{ hidden: { opacity: 0 }, show: { opacity: 1, transition: { staggerChildren: 0.05 } } }}
    >
      {/* Left: time, weather, today */}
      <section className="flex min-w-0 flex-col gap-[clamp(0.75rem,2vmin,1.25rem)] landscape:justify-center">
        <motion.div variants={rise}>
          <p className="text-[clamp(0.95rem,2.2vmin,1.35rem)] font-semibold text-white/80">{greeting}</p>
          <Clock now={now} format={g.clock_format} style={a.clock_style === "stacked" ? "classic" : a.clock_style} timeZone={g.timezone} night={false} size="clamp(3.75rem, min(15vmin, 13vw), 10.5rem)" />
          {a.show_date && <DateLine now={now} lang={lang} timeZone={g.timezone} className="text-[clamp(1rem,2.4vmin,1.6rem)]" />}
        </motion.div>
        {a.show_weather && weather && (
          <Card onClick={() => navigate("weather")} label={t(lang, "weather")}>
            <WeatherCard weather={weather} lang={lang} />
          </Card>
        )}
        {timers.length > 0 && (
          <Card label={t(lang, "timers")}>
            <TimersCard timers={timers} lang={lang} />
          </Card>
        )}
        {a.show_events && g.calendar_ics_url && (
          <Card label="Calendar">
            <EventsCard lang={lang} events={events} />
          </Card>
        )}
      </section>

      {/* Right: what's playing, search, quick launch, recent */}
      <section className="flex min-w-0 flex-col gap-[clamp(0.75rem,2vmin,1.25rem)] landscape:justify-center">
        {hasMedia && (
          <motion.div variants={rise}>
            <MiniPlayer onOpen={() => navigate("auto")} />
          </motion.div>
        )}
        <motion.button type="button" variants={rise} onClick={() => openSearch("all")} className="block w-full text-left transition-transform active:scale-[0.99]">
          <Glass className="flex h-[clamp(3.25rem,7.5vmin,4.25rem)] items-center gap-3 rounded-full px-5 text-white">
            <Search className="h-5 w-5 shrink-0 text-white/80" />
            <span className="truncate text-[clamp(0.95rem,2.1vmin,1.2rem)] text-white/75">{t(lang, "searchPlaceholder")}</span>
          </Glass>
        </motion.button>
        <motion.div variants={rise} className={cn("grid gap-[clamp(0.6rem,1.6vmin,1rem)]", tiles.length === 3 ? "grid-cols-1 @[30rem]:grid-cols-3" : "grid-cols-2 @[44rem]:grid-cols-4")}>
          {tiles.map((tile) => (
            <button key={tile.tab} type="button" onClick={() => openSearch(tile.tab)} className="group block text-left transition-transform active:scale-[0.97]">
              <Glass className="flex h-full items-center gap-3 rounded-[clamp(1.1rem,2.6vmin,1.6rem)] p-[clamp(0.7rem,1.8vmin,1.1rem)] text-white">
                <span className="grid h-[clamp(2.6rem,6vmin,3.4rem)] w-[clamp(2.6rem,6vmin,3.4rem)] shrink-0 place-items-center rounded-2xl text-white shadow-lg" style={{ background: `linear-gradient(135deg, ${tile.color}, ${tile.color}b3)`, boxShadow: `0 8px 24px -8px ${tile.color}` }}>
                  <tile.icon className="h-[45%] w-[45%]" />
                </span>
                <span className="min-w-0">
                  <span className="block truncate text-[clamp(0.95rem,2.1vmin,1.2rem)] font-semibold">{tile.label === "YouTube" || tile.label === "Spotify" ? tile.label : t(lang, tile.label)}</span>
                  <span className="block truncate text-xs text-white/65">{t(lang, tile.sub)}</span>
                </span>
              </Glass>
            </button>
          ))}
        </motion.div>
        <ContinueListening lang={lang} />
      </section>
    </motion.div>
  );
}

function ContinueListening({ lang }: { lang: Lang }) {
  const playingTitle = useDisplay((s) => s.media?.browser?.title ?? s.media?.spotify?.track?.name ?? null);
  const navigate = useDisplay((s) => s.navigate);
  const play = usePlay();
  const [items, setItems] = useState<(MediaItem & { played_at?: number })[] | null>(null);
  useEffect(() => {
    api.get<(MediaItem & { played_at?: number })[]>("/api/history/recent?limit=12").then(setItems).catch(() => setItems([]));
  }, [playingTitle]);
  if (!items?.length) return null;
  const choose = async (item: MediaItem) => {
    if (await play({ provider: item.provider, uri: item.uri, title: item.title, subtitle: item.subtitle, artwork: item.artwork })) navigate("auto");
  };
  return (
    <motion.div variants={rise} className="min-w-0">
      <h2 className="mb-2 px-1 text-xs font-semibold uppercase tracking-[0.18em] text-white/75">{t(lang, "continueListening")}</h2>
      <ul className="no-scrollbar -mx-1 flex gap-[clamp(0.6rem,1.6vmin,1rem)] overflow-x-auto px-1 pb-1">
        {items.map((item) => (
          <li key={`${item.provider}-${item.uri}`} className="w-[clamp(7rem,15vmin,9.5rem)] shrink-0">
            <button type="button" onClick={() => choose(item)} className="group block w-full text-left transition-transform active:scale-[0.97]">
              <Thumb item={item} />
              <p className="mt-1.5 truncate text-sm font-semibold text-white [text-shadow:var(--text-shadow)]">{item.title}</p>
              <p className="truncate text-xs text-white/65 [text-shadow:var(--text-shadow)]">{item.subtitle}</p>
            </button>
          </li>
        ))}
      </ul>
    </motion.div>
  );
}

function Thumb({ item }: { item: MediaItem }) {
  const [failed, setFailed] = useState(false);
  const src = item.artwork && !failed ? artUrl(item.artwork) : null;
  const Icon = item.provider === "radio" ? Radio : item.provider === "youtube" ? Tv : Music2;
  const h = hue(item.title || item.uri);
  return (
    <div className="relative aspect-square overflow-hidden rounded-[clamp(0.9rem,2vmin,1.25rem)] shadow-[0_16px_40px_-16px_rgb(0_0_0/0.7)]">
      <div aria-hidden className="absolute inset-0 grid place-items-center" style={{ background: `linear-gradient(135deg, hsl(${h} 55% 42%), hsl(${(h + 40) % 360} 60% 26%))` }}>
        <Icon className="h-1/3 w-1/3 text-white/80" />
      </div>
      {src && <img src={src} alt="" loading="lazy" onError={() => setFailed(true)} className={cn("absolute inset-0 h-full w-full", item.provider === "radio" ? "object-contain p-[18%]" : "object-cover")} />}
      <span className="absolute inset-0 grid place-items-center bg-black/30 opacity-0 transition-opacity group-hover:opacity-100">
        <Play className="h-8 w-8 fill-white text-white" />
      </span>
      <div className="pointer-events-none absolute inset-0 rounded-[inherit] shadow-[inset_0_0_0_1px_rgb(255_255_255/0.12)]" />
    </div>
  );
}

// ---------------------------------------------------------------------- pieces
function useHasMedia() {
  const np = nowPlaying(useDisplay((s) => s.media));
  return !!np && np.status !== "idle";
}

function StatusIcons({ lang, show }: { lang: Lang; show: boolean }) {
  const status = useDisplay((s) => s.status);
  const micMuted = useDisplay((s) => s.micMuted);
  const voice = useDisplay((s) => s.media?.capabilities?.voice);
  if (!show) return null;
  return (
    <div className="absolute right-[max(1rem,env(safe-area-inset-right))] top-[max(1rem,env(safe-area-inset-top))] flex items-center gap-2 text-white/70">
      {status !== "open" ? <WifiOff className="h-4 w-4" aria-label="Offline" /> : <Wifi className="h-4 w-4 opacity-60" aria-label="Connected" />}
      {micMuted ? (
        <span className="flex items-center gap-1 rounded-full bg-[#ff453a]/80 px-2 py-0.5 text-xs font-semibold text-white">
          <MicOff className="h-3.5 w-3.5" /> {t(lang, "micMuted")}
        </span>
      ) : (
        voice && <Mic className="h-4 w-4 opacity-60" aria-label="Microphone on" />
      )}
    </div>
  );
}

function DateLine({ now, lang, timeZone, className }: { now: Date; lang: Lang; timeZone: string; className?: string }) {
  const text = new Intl.DateTimeFormat(locale(lang), { weekday: "long", day: "numeric", month: "long", timeZone: timeZone || undefined }).format(now);
  return <p className={cn("font-medium capitalize text-glass-secondary", className)}>{text}</p>;
}

function Clock({ now, format, style, timeZone, night, size }: { now: Date; format: "12h" | "24h"; style: Settings["appearance"]["clock_style"]; timeZone: string; night: boolean; size: string }) {
  const { hour, minute, period } = formatClock(now, format, timeZone);
  const weight = { classic: "font-semibold", thin: "font-extralight", rounded: "font-rounded font-semibold", stacked: "font-bold" }[style];
  const colon = <span className={cn("mx-[0.02em] inline-block -translate-y-[0.06em] opacity-90", !night && "animate-pulse [animation-duration:2s]")}>:</span>;
  if (style === "stacked") {
    return (
      <div role="timer" aria-live="off" aria-label={`${hour}:${minute} ${period}`} className={cn("tabular text-glass flex flex-col items-center leading-[0.82] tracking-tight", weight)} style={{ fontSize: `calc(${size} * 1.2)` }}>
        <span>{hour}</span>
        <span className="opacity-80">{minute}</span>
      </div>
    );
  }
  return (
    <div role="timer" aria-live="off" aria-label={`${hour}:${minute} ${period}`} className={cn("tabular text-glass flex items-baseline leading-none tracking-[-0.04em]", weight)} style={{ fontSize: size }}>
      <span>{hour}</span>
      {colon}
      <span>{minute}</span>
      {period && <span className="ml-[0.12em] text-[0.24em] font-medium tracking-normal opacity-75">{period}</span>}
    </div>
  );
}

function Card({ children, onClick, label, className }: { children: ReactNode; onClick?: () => void; label: string; className?: string }) {
  const content = <Glass className="h-full rounded-[clamp(1.25rem,3vmin,2rem)] p-[clamp(1rem,2.6vmin,1.6rem)] text-left text-white">{children}</Glass>;
  return (
    <motion.div variants={rise} className={className}>
      {onClick ? (
        <button type="button" aria-label={label} onClick={onClick} className="block h-full w-full rounded-[clamp(1.25rem,3vmin,2rem)] transition-transform active:scale-[0.98]">
          {content}
        </button>
      ) : (
        content
      )}
    </motion.div>
  );
}

function WeatherCard({ weather, lang }: { weather: Weather; lang: Lang }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <div className="min-w-0">
        {weather.location && (
          <p className="mb-1 flex items-center gap-1.5 truncate text-sm font-medium text-white/80">
            <MapPin className="h-3.5 w-3.5 shrink-0" /> {weather.location}
          </p>
        )}
        <p className="tabular text-[clamp(2.25rem,6vmin,3.5rem)] font-bold leading-none">
          {weather.temperature}
          <span className="ml-1 align-top text-[0.45em] font-medium">{weather.unit}</span>
        </p>
        <p className="mt-1.5 truncate text-[clamp(0.95rem,2vmin,1.15rem)] font-medium">{weather.description}</p>
        <p className="mt-0.5 text-sm text-white/65">
          {t(lang, "high")} {weather.today.max}° · {t(lang, "low")} {weather.today.min}°
        </p>
      </div>
      <WeatherIcon condition={weather.condition} isDay={weather.is_day} size={100} />
    </div>
  );
}

function EventsCard({ lang, events }: { lang: Lang; events: CalendarEvent[] | null }) {
  const timeFmt = new Intl.DateTimeFormat(locale(lang), { hour: "numeric", minute: "2-digit" });
  return (
    <div className="text-sm text-white/80">
      {!events || events.length === 0 ? (
        <p className="flex items-center gap-1.5">
          <CalendarDays className="h-4 w-4" /> {t(lang, "noEvents")}
        </p>
      ) : (
        <ul className="space-y-1">
          {events.slice(0, 3).map((e, i) => (
            <li key={i} className="flex gap-2 truncate">
              <span className="tabular shrink-0 text-white/55">{e.all_day ? "•" : timeFmt.format(new Date(e.start))}</span>
              <span className="truncate font-medium text-white">{e.title}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function TimersCard({ timers, lang }: { timers: Timer[]; lang: Lang }) {
  const now = useNow("second").getTime() / 1000;
  const cancel = (id: string) => api.del(`/api/timers/${id}`).catch(() => undefined);
  return (
    <div>
      <p className="mb-2 flex items-center gap-1.5 text-sm font-medium text-white/80">
        <TimerIcon className="h-4 w-4" /> {t(lang, "timers")}
      </p>
      <ul className="space-y-1.5">
        {timers.slice(0, 3).map((tm) => {
          const left = Math.max(0, Math.round(tm.ends_at - now));
          const m = Math.floor(left / 60),
            s = left % 60;
          return (
            <li key={tm.id} className="flex items-center justify-between gap-2">
              <span className="truncate text-sm text-white/75">{tm.label || "Timer"}</span>
              <span className="flex items-center gap-1">
                <span className="tabular text-[clamp(1.4rem,3.5vmin,2rem)] font-semibold">
                  {m}:{String(s).padStart(2, "0")}
                </span>
                <button type="button" aria-label="Cancel timer" onClick={() => cancel(tm.id)} className="grid h-11 w-11 place-items-center rounded-full text-white/60 hover:bg-white/10">
                  <X className="h-4 w-4" />
                </button>
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function useEvents(enabled: boolean) {
  const [events, setEvents] = useState<CalendarEvent[] | null>(null);
  useEffect(() => {
    if (!enabled) return;
    const load = () => api.get<CalendarEvent[]>("/api/events").then(setEvents).catch(() => setEvents([]));
    load();
    const id = window.setInterval(load, 10 * 60_000);
    return () => clearInterval(id);
  }, [enabled]);
  return events;
}
