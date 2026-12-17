import { Heart, Home, ListMusic, ListPlus, Maximize2, Music2, Radio, Search, Tv } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";

import { Glass, IconButton } from "@/components/glass/Glass";
import { api, artUrl } from "@/lib/api";
import { t } from "@/lib/i18n";
import { useDisplay } from "@/lib/store";
import type { Lang, MediaItem, PlaylistSummary } from "@/lib/types";
import { cn } from "@/lib/utils";

import { ModeButtons, Progress, Transport, VolumeControl } from "./Controls";
import type { NowPlaying } from "./media";
import { AddToPlaylistSheet } from "./Search";
import { Waves } from "./Waves";

const PROVIDER = {
  spotify: { label: "Spotify", color: "#1ed760" },
  youtube: { label: "YouTube", color: "#ff3b30" },
  radio: { label: "Radio", color: "#ff9f0a" },
  local: { label: "Library", color: "#0a84ff" },
} as const;

export function ProviderBadge({ provider, source }: { provider: NowPlaying["provider"]; source?: string | null }) {
  const p = PROVIDER[provider];
  return (
    <span className="glass-pill inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold text-white/90">
      <span className="h-2 w-2 rounded-full" style={{ background: p.color, boxShadow: `0 0 8px ${p.color}` }} />
      {p.label}
      {source && <span className="font-normal text-white/60">· {source}</span>}
    </span>
  );
}

/** Placeholder hue per title so items without artwork are still easy to tell apart. */
export function hue(text: string) {
  let h = 0;
  for (let i = 0; i < text.length; i++) h = (h * 31 + text.charCodeAt(i)) % 360;
  return h;
}

/** Big cover. Station logos are small, so radio shows the logo framed instead of stretched. */
export function Artwork({ src, title, provider, className }: { src: string | null; title: string; provider?: NowPlaying["provider"]; className?: string }) {
  const url = artUrl(src);
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [url]);
  const logo = provider === "radio";
  const h = hue(title);
  const Icon = provider === "radio" ? Radio : provider === "youtube" ? Tv : Music2;
  return (
    <motion.div layoutId="artwork" className={cn("relative aspect-square overflow-hidden rounded-[clamp(1.25rem,3.5vmin,2.25rem)] shadow-[0_40px_100px_-30px_rgb(0_0_0/0.75)]", className)}>
      <div aria-hidden className="absolute inset-0 grid place-items-center" style={{ background: `linear-gradient(135deg, hsl(${h} 55% 42%), hsl(${(h + 40) % 360} 60% 24%))` }}>
        <Icon className="h-1/4 w-1/4 text-white/70" />
      </div>
      <AnimatePresence initial={false}>
        {url && !failed && (
          <motion.img
            key={url}
            src={url}
            alt={title}
            onError={() => setFailed(true)}
            className={cn("absolute inset-0 h-full w-full", logo ? "object-contain p-[14%] drop-shadow-[0_10px_30px_rgb(0_0_0/0.45)]" : "object-cover")}
            initial={{ opacity: 0, scale: 1.04 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.5 }}
          />
        )}
      </AnimatePresence>
      <div className="pointer-events-none absolute inset-0 rounded-[inherit] shadow-[inset_0_0_0_1px_rgb(255_255_255/0.14)]" />
    </motion.div>
  );
}

/** Reserves the place of the video card; the video itself (BrowserPlayer) springs into it. */
function VideoSlot({ np, className }: { np: NowPlaying; className?: string }) {
  const ref = useRef<HTMLDivElement | null>(null);
  const set = useDisplay((s) => s.set);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => {
      const r = el.getBoundingClientRect();
      const prev = useDisplay.getState().videoSlot;
      const next = { top: Math.round(r.top), left: Math.round(r.left), width: Math.round(r.width), height: Math.round(r.height) };
      if (!prev || prev.top !== next.top || prev.left !== next.left || prev.width !== next.width || prev.height !== next.height) set({ videoSlot: next });
    };
    measure();
    // Re-measure while the screen's entrance animation settles, then on resize.
    const timers = [120, 300, 600, 900].map((ms) => window.setTimeout(measure, ms));
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    window.addEventListener("resize", measure);
    return () => {
      timers.forEach(clearTimeout);
      ro.disconnect();
      window.removeEventListener("resize", measure);
      set({ videoSlot: null });
    };
  }, [set]);
  const art = artUrl(np.artwork);
  return (
    <div ref={ref} className={cn("relative aspect-video overflow-hidden rounded-[24px] bg-black/40", className)}>
      {art && <img src={art} alt="" className="absolute inset-0 h-full w-full object-cover opacity-60" />}
    </div>
  );
}

export function MusicPlayer({ np, lang }: { np: NowPlaying; lang: Lang }) {
  const navigate = useDisplay((s) => s.navigate);
  const set = useDisplay((s) => s.set);
  const waves = useDisplay((s) => s.settings?.appearance.visualizer ?? true);
  const [queueOpen, setQueueOpen] = useState(false);
  const videoCard = np.engine === "browser" && np.isVideo;
  const playing = np.status === "playing";

  return (
    <motion.main
      className="@container relative flex h-full w-full flex-col px-[max(1.25rem,env(safe-area-inset-left))] pb-[max(1.25rem,env(safe-area-inset-bottom))] pt-[max(1rem,env(safe-area-inset-top))]"
      initial={{ opacity: 0, y: 24 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: 24 }}
      transition={{ type: "spring", stiffness: 200, damping: 28 }}
    >
      <header className="flex items-center justify-between gap-3">
        <div className="flex gap-2">
          <IconButton label={t(lang, "home")} size="sm" onClick={() => navigate("home")} className="glass">
            <Home className="h-5 w-5" />
          </IconButton>
          <IconButton label={t(lang, "search")} size="sm" onClick={() => navigate("search")} className="glass">
            <Search className="h-5 w-5" />
          </IconButton>
        </div>
        <ProviderBadge provider={np.provider} source={np.source} />
      </header>

      <div className="mx-auto flex min-h-0 w-full max-w-[96rem] flex-1 flex-col items-center justify-center gap-[clamp(1rem,3.5vmin,2.5rem)] py-[clamp(0.5rem,2vmin,1.5rem)] landscape:flex-row landscape:gap-[clamp(1.5rem,4.5vw,5rem)]">
        {videoCard ? (
          <VideoSlot np={np} className="w-full shrink-0 landscape:w-[min(54vw,calc((100dvh-11rem)*1.7778))]" />
        ) : (
          <Artwork src={np.artwork} title={np.title} provider={np.provider} className="w-[min(76vw,40dvh)] shrink-0 landscape:w-[min(40vw,66dvh)]" />
        )}

        <Glass className="flex w-full min-w-0 max-w-[40rem] flex-col gap-[clamp(0.6rem,1.8vmin,1.15rem)] rounded-[clamp(1.5rem,3.5vmin,2.25rem)] p-[clamp(1.1rem,3vmin,2rem)] text-white landscape:flex-1">
          <p className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.2em] text-white/70">
            <span className={cn("h-1.5 w-1.5 rounded-full bg-white", playing && "animate-pulse")} />
            {np.status === "loading" ? t(lang, "loading") : t(lang, "nowPlaying")}
          </p>
          <div className="min-w-0">
            <motion.h1 key={np.title} initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} className="line-clamp-2 text-[clamp(1.5rem,4.4vmin,3rem)] font-bold leading-[1.12] tracking-tight">
              {np.title || "—"}
            </motion.h1>
            {np.subtitle && <p className="mt-1 truncate text-[clamp(1rem,2.8vmin,1.6rem)] font-medium text-white/75">{np.subtitle}</p>}
            {np.album && <p className="truncate text-[clamp(0.85rem,2vmin,1.1rem)] text-white/55">{np.album}</p>}
          </div>

          {waves && <Waves np={np} className="h-[clamp(2.25rem,6.5vmin,3.25rem)]" />}

          <Progress np={np} />
          <Transport np={np} size="xl" />
          <div className="flex items-center gap-1">
            <ModeButtons np={np} />
            <FavoriteButton np={np} lang={lang} />
            <PlaylistButton np={np} lang={lang} />
            <VolumeControl np={np} className="mx-1 flex-1" />
            {videoCard && (
              <IconButton label={t(lang, "fullscreen")} size="sm" onClick={() => set({ videoFull: true })}>
                <Maximize2 className="h-5 w-5" />
              </IconButton>
            )}
            <IconButton label={t(lang, "queue")} size="sm" active={queueOpen} onClick={() => setQueueOpen((v) => !v)}>
              <ListMusic className="h-5 w-5" />
            </IconButton>
          </div>
          {np.error && np.status === "error" && <p className="text-sm text-[#ffb4ab]">{np.error}</p>}
        </Glass>
      </div>
      {/* As tall as the header: the player sits in the middle of the screen, not of the space under the header. */}
      <div aria-hidden className="h-11 shrink-0" />

      <AnimatePresence>{queueOpen && <QueueSheet lang={lang} onClose={() => setQueueOpen(false)} />}</AnimatePresence>
    </motion.main>
  );
}

/** Heart for the item playing now. It shows whenever something is loaded, and sends the
 * item it sees (uri) so the server favorites exactly that; when the engine reports no uri
 * (device/mpv playback) the server falls back to the most recent play. */
function FavoriteButton({ np, lang }: { np: NowPlaying; lang: Lang }) {
  const deviceId = useDisplay((s) => s.device?.id);
  const notify = useDisplay((s) => s.notify);
  const [faved, setFaved] = useState(false);

  useEffect(() => {
    if (!deviceId) return;
    let cancelled = false;
    const qs = np.uri ? `?provider=${encodeURIComponent(np.provider)}&uri=${encodeURIComponent(np.uri)}` : "";
    api
      .get<{ faved: boolean }>(`/api/media/${deviceId}/favorite${qs}`)
      .then((d) => !cancelled && setFaved(!!d.faved))
      .catch(() => !cancelled && setFaved(false));
    return () => {
      cancelled = true;
    };
  }, [deviceId, np.provider, np.uri, np.title]);

  // Something is on screen to favorite as soon as it has a title (don't gate on the fetch).
  const show = !!np.title && np.status !== "idle" && np.status !== "ended";
  if (!show) return null;

  const toggle = async () => {
    if (!deviceId) return;
    const next = !faved;
    setFaved(next);
    try {
      await api.post(`/api/media/${deviceId}/favorite`, {
        on: next,
        provider: np.uri ? np.provider : undefined,
        uri: np.uri,
        kind: np.kind,
        title: np.title,
        subtitle: np.subtitle,
        artwork: np.artwork ?? undefined,
      });
      notify(next ? t(lang, "addedToFavorites") : t(lang, "removedFromFavorites"));
    } catch (e) {
      setFaved(!next);
      notify((e as Error).message, "error");
    }
  };

  return (
    <IconButton label={faved ? t(lang, "removeFavorite") : t(lang, "addFavorite")} size="sm" active={faved} onClick={toggle}>
      <Heart className={cn("h-5 w-5", faved && "fill-[#ff5a7a] text-[#ff5a7a]")} />
    </IconButton>
  );
}

/** Add the item playing now to one of the user's playlists. */
function PlaylistButton({ np, lang }: { np: NowPlaying; lang: Lang }) {
  const notify = useDisplay((s) => s.notify);
  const [open, setOpen] = useState(false);
  const [playlists, setPlaylists] = useState<PlaylistSummary[]>([]);

  if (!np.uri || !np.title || np.status === "idle" || np.status === "ended") return null;
  const item: MediaItem = { provider: np.provider, kind: np.kind ?? "", uri: np.uri, title: np.title, subtitle: np.subtitle, artwork: np.artwork };

  const openSheet = async () => {
    try {
      setPlaylists(await api.get<PlaylistSummary[]>("/api/playlists"));
    } catch {
      /* show the sheet anyway, with a "new playlist" option */
    }
    setOpen(true);
  };
  const add = async (id: number) => {
    try {
      await api.post(`/api/playlists/${id}/items`, { provider: item.provider, uri: item.uri, kind: item.kind, title: item.title, subtitle: item.subtitle, artwork: item.artwork });
      notify(t(lang, "addedToPlaylist"));
    } catch (e) {
      notify((e as Error).message, "error");
    }
    setOpen(false);
  };
  const create = async (name: string) => {
    try {
      const pl = await api.post<PlaylistSummary>("/api/playlists", { name });
      await add(pl.id);
    } catch (e) {
      notify((e as Error).message, "error");
      setOpen(false);
    }
  };

  return (
    <>
      <IconButton label={t(lang, "addToPlaylist")} size="sm" onClick={openSheet}>
        <ListPlus className="h-5 w-5" />
      </IconButton>
      <AnimatePresence>
        {open && (
          <AddToPlaylistSheet item={item} playlists={playlists} lang={lang} onClose={() => setOpen(false)} onPick={add} onCreate={create} />
        )}
      </AnimatePresence>
    </>
  );
}

function QueueSheet({ lang, onClose }: { lang: Lang; onClose: () => void }) {
  const deviceId = useDisplay((s) => s.device?.id);
  const track = useDisplay((s) => s.media?.spotify?.track?.uri);
  const [data, setData] = useState<{ supported: boolean; reason?: string; items: MediaItem[] } | null>(null);

  useEffect(() => {
    if (!deviceId) return;
    api.get<{ supported: boolean; reason?: string; items: MediaItem[] }>(`/api/media/${deviceId}/queue`).then(setData).catch((e) => setData({ supported: false, reason: e.message, items: [] }));
  }, [deviceId, track]);

  return (
    <>
      <motion.button aria-label={t(lang, "close")} className="fixed inset-0 z-30 cursor-default" onClick={onClose} initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} />
      <Glass
        strong
        role="dialog"
        aria-label={t(lang, "queue")}
        className="fixed bottom-[max(1rem,env(safe-area-inset-bottom))] right-[max(1rem,env(safe-area-inset-right))] top-[max(1rem,env(safe-area-inset-top))] z-40 flex w-[min(26rem,calc(100vw-2rem))] flex-col rounded-[2rem] p-5 text-white"
        initial={{ x: 40, opacity: 0 }}
        animate={{ x: 0, opacity: 1 }}
        exit={{ x: 40, opacity: 0 }}
        transition={{ type: "spring", stiffness: 260, damping: 30 }}
      >
        <h2 className="mb-3 text-xl font-bold">{t(lang, "queue")}</h2>
        <div className="no-scrollbar -mx-2 flex-1 overflow-y-auto">
          {!data ? (
            <div className="space-y-2 px-2">{[0, 1, 2, 3].map((i) => <div key={i} className="h-14 animate-pulse rounded-xl bg-white/10" />)}</div>
          ) : !data.supported || data.items.length === 0 ? (
            <p className="px-2 text-sm text-white/65">{data.reason ?? t(lang, "queueUnsupported")}</p>
          ) : (
            <ul>
              {data.items.map((it, i) => (
                <li key={`${it.uri}-${i}`} className="flex items-center gap-3 rounded-xl px-2 py-2">
                  {it.artwork ? <img src={artUrl(it.artwork) ?? undefined} alt="" className="h-12 w-12 rounded-lg object-cover" loading="lazy" /> : <div className="h-12 w-12 rounded-lg bg-white/10" />}
                  <div className="min-w-0">
                    <p className="truncate font-medium">{it.title}</p>
                    <p className="truncate text-sm text-white/60">{it.subtitle}</p>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      </Glass>
    </>
  );
}
