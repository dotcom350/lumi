import { Heart, ListMusic, ListPlus, Loader2, Music2, Play, Plus, Radio, Search as SearchIcon, Shuffle, Trash2, Tv, User, X } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";

import { Glass, IconButton } from "@/components/glass/Glass";
import { api, artUrl } from "@/lib/api";
import { t, type StringKey } from "@/lib/i18n";
import { useDisplay } from "@/lib/store";
import type { Lang, MediaItem, PlaylistSummary } from "@/lib/types";
import { cn, formatDuration } from "@/lib/utils";

import { usePlay } from "./media";

type Provider = "all" | "spotify" | "youtube" | "radio" | "local";
type Source = Exclude<Provider, "all">;
const SOURCES: Source[] = ["youtube", "radio", "local", "spotify"];

interface SearchResponse {
  results: Partial<Record<Source, MediaItem[]>>;
  errors: Record<string, string>;
  unavailable: string[];
}
type HistoryItem = MediaItem & { played_at?: number };
interface DiscoverResponse extends SearchResponse {
  recent: Partial<Record<Source, HistoryItem[]>>;
}

const TABS: { id: Provider; label: string }[] = [
  { id: "all", label: "All" },
  { id: "spotify", label: "Spotify" },
  { id: "youtube", label: "YouTube" },
  { id: "radio", label: "Radio" },
  { id: "local", label: "Library" },
];

/** Heading of the recommendations block per tab. */
const RECOMMEND_TITLE: Record<Source, StringKey> = { spotify: "yourPlaylists", youtube: "recommended", radio: "popularStations", local: "recentlyAdded" };

/** Providers in display order, the default music provider first. */
function ordered(defaultProvider?: string): Source[] {
  return (["spotify", "youtube", "local", "radio"] as Source[]).slice().sort((a) => (a === defaultProvider ? -1 : 0));
}

/** Round-robin across lists, dropping duplicates. */
function interleave(lists: MediaItem[][], limit: number) {
  const out: MediaItem[] = [];
  const seen = new Set<string>();
  for (let i = 0; out.length < limit && lists.some((l) => i < l.length); i++) {
    for (const l of lists) {
      const item = l[i];
      if (!item || seen.has(`${item.provider}:${item.uri}`)) continue;
      seen.add(`${item.provider}:${item.uri}`);
      out.push(item);
      if (out.length >= limit) break;
    }
  }
  return out;
}

/** Placeholder hue per title, so cards without artwork are still easy to tell apart. */
function hue(text: string) {
  let h = 0;
  for (let i = 0; i < text.length; i++) h = (h * 31 + text.charCodeAt(i)) % 360;
  return h;
}

/** Artwork with a never-blank fallback: an icon tile shows underneath while the image
 * loads, and stays when there is no artwork or it fails to load. */
function Artwork({ item }: { item: MediaItem }) {
  const [failed, setFailed] = useState(false);
  const src = item.artwork && !failed ? artUrl(item.artwork) : null;
  const Icon = item.kind === "artist" ? User : item.provider === "radio" ? Radio : item.provider === "youtube" ? Tv : Music2;
  const h = hue(item.title || item.uri);
  return (
    <>
      <div
        aria-hidden
        className="absolute inset-0 grid place-items-center"
        style={{ background: `linear-gradient(135deg, hsl(${h} 55% 42% / 0.85), hsl(${(h + 40) % 360} 60% 28% / 0.85))` }}
      >
        <Icon className="h-7 w-7 text-white/85" />
      </div>
      {src && <img src={src} alt="" loading="lazy" onError={() => setFailed(true)} className="absolute inset-0 h-full w-full object-cover" />}
    </>
  );
}

function ResultGrid({ items, skeletons = 0, onChoose, favKeys, onToggleFav, onRemove, onAddToPlaylist }: { items: MediaItem[]; skeletons?: number; onChoose: (item: MediaItem) => void; favKeys?: Set<string>; onToggleFav?: (item: MediaItem) => void; onRemove?: (item: MediaItem) => void; onAddToPlaylist?: (item: MediaItem) => void }) {
  if (!items.length && !skeletons) return null;
  return (
    <ul className="grid grid-cols-1 gap-3 @[36rem]:grid-cols-2 @[60rem]:grid-cols-3">
      {items.map((item, i) => {
        const faved = favKeys?.has(`${item.provider}:${item.uri}`) ?? false;
        return (
        <motion.li key={`${item.provider}-${item.uri}-${i}`} className="relative" initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: Math.min(i, 12) * 0.02 }}>
          <button type="button" onClick={() => onChoose(item)} className="group block w-full text-left">
            <Glass className="flex items-center gap-3 rounded-2xl p-2.5 text-white transition-transform group-active:scale-[0.98]">
              <div className={cn("relative shrink-0 overflow-hidden", item.provider === "youtube" ? "aspect-video w-28 rounded-xl" : "h-16 w-16 rounded-xl", item.kind === "artist" && "rounded-full")}>
                <Artwork item={item} />
                <span className="absolute inset-0 grid place-items-center bg-black/30 opacity-0 transition-opacity group-hover:opacity-100">
                  <Play className="h-6 w-6 fill-white" />
                </span>
              </div>
              <div className="min-w-0 flex-1">
                <p className="truncate font-semibold">{item.title}</p>
                <p className="truncate text-sm text-white/60">
                  <span className="capitalize">{item.kind}</span>
                  {item.subtitle ? ` · ${item.subtitle}` : ""}
                  {item.duration_s ? ` · ${formatDuration(item.duration_s * 1000)}` : ""}
                </p>
              </div>
              <span className="mr-8 shrink-0 rounded-full bg-white/10 px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wide text-white/70">{item.provider}</span>
            </Glass>
          </button>
          {/* Destructive "remove from history" sits apart, in the top corner. */}
          {onRemove && (
            <button
              type="button"
              aria-label="Remove from history"
              onClick={() => onRemove(item)}
              className="absolute right-2 top-2 grid h-7 w-7 place-items-center rounded-full bg-black/30 text-white/70 transition hover:bg-black/50 hover:text-white active:scale-90"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
          {(onToggleFav || onAddToPlaylist) && (
            <div className="absolute right-2 top-1/2 flex -translate-y-1/2 flex-col items-center gap-2.5">
              {onToggleFav && (
                <button
                  type="button"
                  aria-pressed={faved}
                  aria-label={faved ? "Remove favorite" : "Add favorite"}
                  onClick={() => onToggleFav(item)}
                  className="grid h-8 w-8 place-items-center rounded-full bg-black/25 text-white/80 transition hover:bg-black/40 active:scale-90"
                >
                  <Heart className={cn("h-4 w-4", faved && "fill-[#ff5a7a] text-[#ff5a7a]")} />
                </button>
              )}
              {onAddToPlaylist && (
                <button
                  type="button"
                  aria-label="Add to playlist"
                  onClick={() => onAddToPlaylist(item)}
                  className="grid h-8 w-8 place-items-center rounded-full bg-black/25 text-white/80 transition hover:bg-black/40 active:scale-90"
                >
                  <ListPlus className="h-4 w-4" />
                </button>
              )}
            </div>
          )}
        </motion.li>
        );
      })}
      {Array.from({ length: skeletons }, (_, i) => (
        <li key={`skeleton-${i}`} aria-hidden>
          <Glass className="flex items-center gap-3 rounded-2xl p-2.5">
            <div className="h-16 w-16 shrink-0 animate-pulse rounded-xl bg-white/15" />
            <div className="flex-1 space-y-2">
              <div className="h-3.5 w-3/4 animate-pulse rounded bg-white/20" />
              <div className="h-3 w-1/2 animate-pulse rounded bg-white/10" />
            </div>
          </Glass>
        </li>
      ))}
    </ul>
  );
}

function Section({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <section className="mb-6">
      <div className="mb-3 flex items-center justify-between px-1">
        <h2 className="text-sm font-semibold uppercase tracking-wide text-white/75">{title}</h2>
        {action}
      </div>
      {children}
    </section>
  );
}

export function SearchScreen({ lang }: { lang: Lang }) {
  const navigate = useDisplay((s) => s.navigate);
  const defaultProvider = useDisplay((s) => s.settings?.media.default_music_provider);
  const play = usePlay();
  const [q, setQ] = useState("");
  // Home tiles open the search on their tab.
  const [tab, setTab] = useState<Provider>(() => useDisplay.getState().searchTab ?? "all");
  useEffect(() => {
    if (useDisplay.getState().searchTab) useDisplay.getState().set({ searchTab: null });
  }, []);
  const [data, setData] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [discover, setDiscover] = useState<DiscoverResponse>({ recent: {}, results: {}, errors: {}, unavailable: [] });
  const [pending, setPending] = useState<Set<Source>>(() => new Set(SOURCES));
  const input = useRef<HTMLInputElement>(null);
  const [favKeys, setFavKeys] = useState<Set<string>>(() => new Set());
  const [favItems, setFavItems] = useState<MediaItem[]>([]);
  const [history, setHistory] = useState<Array<{ id: number; query: string }>>([]);
  const [playlists, setPlaylists] = useState<PlaylistSummary[]>([]);
  const [addTarget, setAddTarget] = useState<MediaItem | null>(null);
  const deviceId = useDisplay((s) => s.device?.id);
  const notify = useDisplay((s) => s.notify);

  const refreshFavorites = () =>
    api
      .get<{ items: MediaItem[]; keys: string[] }>("/api/favorites")
      .then((d) => {
        setFavItems(d.items);
        setFavKeys(new Set(d.keys));
      })
      .catch(() => {});
  const refreshHistory = () => api.get<Array<{ id: number; query: string }>>("/api/search/history").then(setHistory).catch(() => {});
  const refreshPlaylists = () => api.get<PlaylistSummary[]>("/api/playlists").then(setPlaylists).catch(() => {});

  useEffect(() => {
    refreshFavorites();
    refreshHistory();
    refreshPlaylists();
  }, []);

  const createPlaylist = async (name: string): Promise<PlaylistSummary | null> => {
    try {
      const pl = await api.post<PlaylistSummary>("/api/playlists", { name });
      await refreshPlaylists();
      return pl;
    } catch (e) {
      notify((e as Error).message, "error");
      return null;
    }
  };
  const addToPlaylist = async (playlistId: number, item: MediaItem) => {
    try {
      await api.post(`/api/playlists/${playlistId}/items`, { provider: item.provider, uri: item.uri, kind: item.kind, title: item.title, subtitle: item.subtitle, artwork: item.artwork });
      notify(t(lang, "addedToPlaylist"));
      refreshPlaylists();
    } catch (e) {
      notify((e as Error).message, "error");
    }
  };
  const deletePlaylist = (id: number) => {
    setPlaylists((p) => p.filter((x) => x.id !== id));
    api.del(`/api/playlists/${id}`).catch(() => {});
  };
  const playPlaylist = async (id: number, shuffle = false) => {
    if (!deviceId) return;
    try {
      await api.post(`/api/playlists/${id}/play/${deviceId}?shuffle=${shuffle}`, {});
      navigate("auto");
    } catch (e) {
      notify((e as Error).message, "error");
    }
  };

  const toggleFav = async (item: MediaItem) => {
    const key = `${item.provider}:${item.uri}`;
    const faved = favKeys.has(key);
    setFavKeys((prev) => {
      const next = new Set(prev);
      if (faved) next.delete(key);
      else next.add(key);
      return next;
    });
    try {
      if (faved) await api.del(`/api/favorites?provider=${encodeURIComponent(item.provider)}&uri=${encodeURIComponent(item.uri)}`);
      else await api.post("/api/favorites", { provider: item.provider, uri: item.uri, kind: item.kind, title: item.title, subtitle: item.subtitle, artwork: item.artwork });
    } finally {
      refreshFavorites();
    }
  };

  const deleteHistory = (id: number) => {
    setHistory((h) => h.filter((x) => x.id !== id));
    api.del(`/api/search/history/${id}`).catch(() => {});
  };
  const clearHistory = () => {
    setHistory([]);
    api.del("/api/search/history").catch(() => {});
  };

  const deleteRecent = (item: MediaItem) => {
    setDiscover((prev) => ({
      ...prev,
      recent: Object.fromEntries(
        Object.entries(prev.recent).map(([src, list]) => [src, (list ?? []).filter((x) => x.uri !== item.uri)]),
      ),
    }));
    api.del(`/api/history/recent/item?provider=${encodeURIComponent(item.provider)}&uri=${encodeURIComponent(item.uri)}`).catch(() => {});
  };
  const clearRecent = () => {
    setDiscover((prev) => ({ ...prev, recent: {} }));
    api.del("/api/history/recent").catch(() => {});
  };

  useEffect(() => input.current?.focus(), []);

  // Recently played + recommendations, one request per provider so fast ones show first.
  useEffect(() => {
    let cancelled = false;
    for (const src of SOURCES) {
      api
        .get<DiscoverResponse>(`/api/discover?providers=${src}`)
        .then((d) => {
          if (cancelled) return;
          setDiscover((prev) => ({
            recent: { ...prev.recent, ...d.recent },
            results: { ...prev.results, ...d.results },
            errors: { ...prev.errors, ...d.errors },
            unavailable: [...new Set([...prev.unavailable, ...d.unavailable])],
          }));
        })
        .catch(() => !cancelled && setDiscover((prev) => ({ ...prev, errors: { ...prev.errors, [src]: "unavailable" } })))
        .finally(() => {
          if (cancelled) return;
          setPending((prev) => {
            const next = new Set(prev);
            next.delete(src);
            return next;
          });
        });
    }
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    const query = q.trim();
    if (query.length < 2) {
      setData(null);
      setLoading(false);
      return;
    }
    const ctrl = { cancelled: false };
    setLoading(true);
    const id = window.setTimeout(() => {
      api
        .get<SearchResponse>(`/api/search?q=${encodeURIComponent(query)}`)
        .then((d) => {
          if (ctrl.cancelled) return;
          setData(d);
          setError(null);
          refreshHistory();
        })
        .catch((e) => !ctrl.cancelled && setError(e.message))
        .finally(() => !ctrl.cancelled && setLoading(false));
    }, 350);
    return () => {
      ctrl.cancelled = true;
      clearTimeout(id);
    };
  }, [q]);

  const searching = q.trim().length >= 2;

  const items = useMemo(() => {
    if (!data) return [];
    if (tab !== "all") return data.results[tab] ?? [];
    return interleave(ordered(defaultProvider).map((p) => data.results[p] ?? []), 48);
  }, [data, tab, defaultProvider]);

  const browse = useMemo(() => {
    if (tab === "all") {
      const recent = SOURCES.flatMap((s) => discover.recent[s] ?? [])
        .sort((a, b) => (b.played_at ?? 0) - (a.played_at ?? 0))
        .slice(0, 9);
      const recs = interleave(ordered(defaultProvider).map((s) => discover.results[s] ?? []), 18);
      const failed = SOURCES.every((s) => discover.errors[s] || discover.unavailable.includes(s) || (!pending.has(s) && !(discover.results[s] ?? []).length));
      return { recent, recs, title: "recommended" as StringKey, loading: pending.size > 0, failed };
    }
    return {
      recent: (discover.recent[tab] ?? []).slice(0, 9),
      recs: discover.results[tab] ?? [],
      title: RECOMMEND_TITLE[tab],
      loading: pending.has(tab),
      failed: !!discover.errors[tab],
    };
  }, [tab, discover, pending, defaultProvider]);

  const choose = async (item: MediaItem) => {
    const ok = await play({ provider: item.provider, uri: item.uri, title: item.title, subtitle: item.subtitle, artwork: item.artwork });
    if (ok) navigate("auto");
  };

  const spotifyLocked = tab === "spotify" && discover.unavailable.includes("spotify");

  return (
    <motion.main
      className="@container flex h-full w-full flex-col px-[max(1rem,env(safe-area-inset-left))] pb-[max(1rem,env(safe-area-inset-bottom))] pt-[max(1rem,env(safe-area-inset-top))]"
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: 20 }}
      transition={{ type: "spring", stiffness: 240, damping: 30 }}
    >
      <div className="mx-auto flex w-full max-w-5xl items-center gap-3">
        <Glass strong className="flex h-14 flex-1 items-center gap-3 rounded-full px-5 text-white">
          <SearchIcon className="h-5 w-5 shrink-0 text-white/70" />
          <input
            ref={input}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder={t(lang, "searchPlaceholder")}
            aria-label={t(lang, "search")}
            className="h-full min-w-0 flex-1 bg-transparent text-lg text-white outline-none placeholder:text-white/45"
            enterKeyHint="search"
          />
          {loading && <Loader2 className="h-5 w-5 animate-spin text-white/70" />}
        </Glass>
        <IconButton label={t(lang, "close")} className="glass" onClick={() => navigate("auto")}>
          <X className="h-6 w-6" />
        </IconButton>
      </div>

      <div className="no-scrollbar mx-auto mt-4 flex w-full max-w-5xl gap-2 overflow-x-auto" role="tablist">
        {TABS.map((tb) => (
          <button
            key={tb.id}
            role="tab"
            aria-selected={tab === tb.id}
            onClick={() => setTab(tb.id)}
            className={cn("glass-pill h-11 shrink-0 px-5 text-sm font-semibold text-white transition", tab === tb.id && "!bg-white !text-black")}
          >
            {tb.label}
          </button>
        ))}
      </div>

      <div className="no-scrollbar mx-auto mt-4 w-full max-w-5xl flex-1 overflow-y-auto">
        {searching ? (
          <>
            {error && <p className="text-sm text-[#ffb4ab]">{error}</p>}
            {data && (tab === "spotify" || tab === "all") && data.unavailable.includes("spotify") && <p className="mb-3 text-sm text-white/60">{t(lang, "spotifyUnavailable")}</p>}
            {data && items.length === 0 && !loading && <p className="mt-10 text-center text-white/60">{t(lang, "nothingFound")}</p>}
            <ResultGrid items={items} skeletons={loading && !data ? 6 : 0} onChoose={choose} favKeys={favKeys} onToggleFav={toggleFav} onAddToPlaylist={setAddTarget} />
          </>
        ) : (
          <>
            {tab === "all" && (
              <PlaylistsSection playlists={playlists} lang={lang} onPlay={playPlaylist} onDelete={deletePlaylist} onCreate={createPlaylist} />
            )}
            {tab === "all" && history.length > 0 && (
              <Section title={t(lang, "recentSearches")}>
                <div className="flex flex-wrap items-center gap-2">
                  {history.slice(0, 12).map((h) => (
                    <span key={h.id} className="glass-pill group flex h-9 items-center gap-1.5 rounded-full pl-4 pr-1.5 text-sm text-white">
                      <button type="button" onClick={() => setQ(h.query)} className="max-w-[12rem] truncate">
                        {h.query}
                      </button>
                      <button type="button" aria-label="Remove" onClick={() => deleteHistory(h.id)} className="grid h-6 w-6 shrink-0 place-items-center rounded-full text-white/60 hover:bg-white/15 hover:text-white">
                        <X className="h-3.5 w-3.5" />
                      </button>
                    </span>
                  ))}
                  <button type="button" onClick={clearHistory} className="ml-1 h-9 rounded-full px-3 text-sm font-semibold text-white/60 hover:text-white">
                    {t(lang, "clearAll")}
                  </button>
                </div>
              </Section>
            )}
            {(() => {
              const favShown = tab === "all" ? favItems : favItems.filter((f) => f.provider === tab);
              return favShown.length > 0 ? (
                <Section title={t(lang, "favorites")}>
                  <ResultGrid items={favShown} onChoose={choose} favKeys={favKeys} onToggleFav={toggleFav} onAddToPlaylist={setAddTarget} />
                </Section>
              ) : null;
            })()}
            {spotifyLocked && <p className="mb-4 px-1 text-sm text-white/70">{t(lang, "spotifyLinkPlaylists")}</p>}
            {browse.recent.length > 0 && (
              <Section
                title={t(lang, "recentlyPlayed")}
                action={
                  <button type="button" onClick={clearRecent} className="h-8 rounded-full px-3 text-sm font-semibold text-white/60 hover:text-white">
                    {t(lang, "clearAll")}
                  </button>
                }
              >
                <ResultGrid items={browse.recent} onChoose={choose} favKeys={favKeys} onToggleFav={toggleFav} onRemove={deleteRecent} onAddToPlaylist={setAddTarget} />
              </Section>
            )}
            {!spotifyLocked && (
              <Section title={t(lang, browse.title)}>
                <ResultGrid items={browse.recs} skeletons={browse.loading ? (browse.recs.length ? 3 : 6) : 0} onChoose={choose} favKeys={favKeys} onToggleFav={toggleFav} onAddToPlaylist={setAddTarget} />
                {!browse.loading && browse.recs.length === 0 && (
                  <p className="px-1 text-sm text-white/60">{t(lang, browse.failed ? "recommendationsUnavailable" : "nothingHereYet")}</p>
                )}
              </Section>
            )}
          </>
        )}
      </div>
      <AnimatePresence>
        {addTarget && (
          <AddToPlaylistSheet
            item={addTarget}
            playlists={playlists}
            lang={lang}
            onClose={() => setAddTarget(null)}
            onPick={async (id) => {
              const target = addTarget;
              if (!target) return;
              await addToPlaylist(id, target);
              setAddTarget(null);
            }}
            onCreate={async (name) => {
              const target = addTarget;
              if (!target) return;
              const pl = await createPlaylist(name);
              if (pl) {
                await addToPlaylist(pl.id, target);
                setAddTarget(null);
              }
            }}
          />
        )}
      </AnimatePresence>
    </motion.main>
  );
}

/** Playlist cards: tap to play, shuffle, or delete; plus a "new playlist" tile. */
function PlaylistsSection({ playlists, lang, onPlay, onDelete, onCreate }: {
  playlists: PlaylistSummary[];
  lang: Lang;
  onPlay: (id: number, shuffle?: boolean) => void;
  onDelete: (id: number) => void;
  onCreate: (name: string) => Promise<PlaylistSummary | null>;
}) {
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");

  const submit = async () => {
    const n = name.trim();
    if (!n) return setCreating(false);
    await onCreate(n);
    setName("");
    setCreating(false);
  };

  if (!playlists.length && !creating) {
    return (
      <Section title={t(lang, "playlists")}>
        <button type="button" onClick={() => setCreating(true)} className="glass-pill flex h-11 items-center gap-2 rounded-full px-4 text-sm font-semibold text-white">
          <Plus className="h-4 w-4" /> {t(lang, "newPlaylist")}
        </button>
      </Section>
    );
  }
  return (
    <Section
      title={t(lang, "playlists")}
      action={
        !creating ? (
          <button type="button" onClick={() => setCreating(true)} className="flex h-8 items-center gap-1.5 rounded-full px-3 text-sm font-semibold text-white/70 hover:text-white">
            <Plus className="h-4 w-4" /> {t(lang, "newPlaylist")}
          </button>
        ) : null
      }
    >
      {creating && (
        <div className="mb-3 flex items-center gap-2">
          <input
            autoFocus
            value={name}
            onChange={(e) => setName(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && submit()}
            placeholder={t(lang, "playlistName")}
            className="glass-pill h-11 flex-1 rounded-full bg-white/10 px-4 text-white outline-none placeholder:text-white/45"
          />
          <button type="button" onClick={submit} className="h-11 rounded-full bg-white px-5 text-sm font-semibold text-black">{t(lang, "create")}</button>
          <button type="button" aria-label={t(lang, "close")} onClick={() => (setCreating(false), setName(""))} className="grid h-11 w-11 place-items-center rounded-full text-white/60 hover:text-white"><X className="h-5 w-5" /></button>
        </div>
      )}
      <ul className="grid grid-cols-2 gap-3 @[36rem]:grid-cols-3 @[60rem]:grid-cols-4">
        {playlists.map((pl) => (
          <li key={pl.id} className="relative">
            <button type="button" onClick={() => onPlay(pl.id)} className="group block w-full text-left">
              <Glass className="overflow-hidden rounded-2xl p-3 text-white transition-transform group-active:scale-[0.98]">
                <div className="relative mb-2 aspect-square overflow-hidden rounded-xl bg-white/10">
                  {pl.artwork[0] ? (
                    <img src={artUrl(pl.artwork[0]) ?? undefined} alt="" className="absolute inset-0 h-full w-full object-cover" loading="lazy" />
                  ) : (
                    <div className="absolute inset-0 grid place-items-center"><ListMusic className="h-8 w-8 text-white/50" /></div>
                  )}
                  <span className="absolute inset-0 grid place-items-center bg-black/30 opacity-0 transition-opacity group-hover:opacity-100">
                    <Play className="h-8 w-8 fill-white" />
                  </span>
                </div>
                <p className="truncate font-semibold">{pl.name}</p>
                <p className="truncate text-sm text-white/55">{pl.count} {t(lang, "songs")}</p>
              </Glass>
            </button>
            <div className="absolute right-2 top-2 flex gap-1.5">
              {pl.count > 1 && (
                <button type="button" aria-label="Shuffle" onClick={() => onPlay(pl.id, true)} className="grid h-8 w-8 place-items-center rounded-full bg-black/35 text-white/80 hover:bg-black/55 active:scale-90">
                  <Shuffle className="h-4 w-4" />
                </button>
              )}
              <button type="button" aria-label={t(lang, "deletePlaylist")} onClick={() => onDelete(pl.id)} className="grid h-8 w-8 place-items-center rounded-full bg-black/35 text-white/80 hover:bg-black/55 active:scale-90">
                <Trash2 className="h-4 w-4" />
              </button>
            </div>
          </li>
        ))}
      </ul>
    </Section>
  );
}

/** Bottom sheet to drop the chosen item into a playlist, or make a new one for it. */
export function AddToPlaylistSheet({ item, playlists, lang, onClose, onPick, onCreate }: {
  item: MediaItem;
  playlists: PlaylistSummary[];
  lang: Lang;
  onClose: () => void;
  onPick: (id: number) => void;
  onCreate: (name: string) => void;
}) {
  const [name, setName] = useState("");
  const submit = () => {
    const n = name.trim();
    if (n) onCreate(n);
  };
  return (
    <>
      <motion.button aria-label={t(lang, "close")} className="fixed inset-0 z-30 cursor-default bg-black/30 backdrop-blur-md" onClick={onClose} initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} />
      <Glass
        strong
        role="dialog"
        aria-label={t(lang, "addToPlaylist")}
        className="fixed inset-x-[max(1rem,env(safe-area-inset-left))] bottom-[max(1rem,env(safe-area-inset-bottom))] z-40 mx-auto flex max-h-[70vh] max-w-lg flex-col rounded-[2rem] p-5 text-white"
        initial={{ y: 60, opacity: 0 }}
        animate={{ y: 0, opacity: 1 }}
        exit={{ y: 60, opacity: 0 }}
        transition={{ type: "spring", stiffness: 260, damping: 30 }}
      >
        <div className="mb-3 flex items-center justify-between gap-3">
          <div className="min-w-0">
            <h2 className="text-lg font-bold">{t(lang, "addToPlaylist")}</h2>
            <p className="truncate text-sm text-white/60">{item.title}</p>
          </div>
          <IconButton label={t(lang, "close")} size="sm" onClick={onClose}><X className="h-5 w-5" /></IconButton>
        </div>
        <div className="mb-3 flex items-center gap-2">
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && submit()}
            placeholder={t(lang, "newPlaylist")}
            className="h-11 flex-1 rounded-full bg-white/10 px-4 text-white outline-none placeholder:text-white/45"
          />
          <button type="button" onClick={submit} disabled={!name.trim()} className="grid h-11 w-11 place-items-center rounded-full bg-white text-black disabled:opacity-40">
            <Plus className="h-5 w-5" />
          </button>
        </div>
        <ul className="no-scrollbar -mx-2 flex-1 space-y-1 overflow-y-auto">
          {playlists.map((pl) => (
            <li key={pl.id}>
              <button type="button" onClick={() => onPick(pl.id)} className="flex w-full items-center gap-3 rounded-xl px-2 py-2.5 text-left hover:bg-white/10">
                <div className="grid h-11 w-11 shrink-0 place-items-center overflow-hidden rounded-lg bg-white/10">
                  {pl.artwork[0] ? <img src={artUrl(pl.artwork[0]) ?? undefined} alt="" className="h-full w-full object-cover" loading="lazy" /> : <ListMusic className="h-5 w-5 text-white/50" />}
                </div>
                <div className="min-w-0 flex-1">
                  <p className="truncate font-medium">{pl.name}</p>
                  <p className="truncate text-sm text-white/55">{pl.count} {t(lang, "songs")}</p>
                </div>
                <Plus className="h-5 w-5 shrink-0 text-white/60" />
              </button>
            </li>
          ))}
          {!playlists.length && <li className="px-2 py-6 text-center text-sm text-white/55">{t(lang, "newPlaylist")}…</li>}
        </ul>
      </Glass>
    </>
  );
}
