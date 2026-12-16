import { Loader2, Music2, Play, Radio, Search as SearchIcon, Tv, User, X } from "lucide-react";
import { motion } from "motion/react";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";

import { Glass, IconButton } from "@/components/glass/Glass";
import { api, artUrl } from "@/lib/api";
import { t, type StringKey } from "@/lib/i18n";
import { useDisplay } from "@/lib/store";
import type { Lang, MediaItem } from "@/lib/types";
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

function ResultGrid({ items, skeletons = 0, onChoose }: { items: MediaItem[]; skeletons?: number; onChoose: (item: MediaItem) => void }) {
  if (!items.length && !skeletons) return null;
  return (
    <ul className="grid grid-cols-1 gap-3 @[36rem]:grid-cols-2 @[60rem]:grid-cols-3">
      {items.map((item, i) => (
        <motion.li key={`${item.provider}-${item.uri}-${i}`} initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: Math.min(i, 12) * 0.02 }}>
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
              <span className="mr-1 shrink-0 rounded-full bg-white/10 px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wide text-white/70">{item.provider}</span>
            </Glass>
          </button>
        </motion.li>
      ))}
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

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mb-6">
      <h2 className="mb-3 px-1 text-sm font-semibold uppercase tracking-wide text-white/75">{title}</h2>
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
        .then((d) => !ctrl.cancelled && (setData(d), setError(null)))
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
            <ResultGrid items={items} skeletons={loading && !data ? 6 : 0} onChoose={choose} />
          </>
        ) : (
          <>
            {spotifyLocked && <p className="mb-4 px-1 text-sm text-white/70">{t(lang, "spotifyLinkPlaylists")}</p>}
            {browse.recent.length > 0 && (
              <Section title={t(lang, "recentlyPlayed")}>
                <ResultGrid items={browse.recent} onChoose={choose} />
              </Section>
            )}
            {!spotifyLocked && (
              <Section title={t(lang, browse.title)}>
                <ResultGrid items={browse.recs} skeletons={browse.loading ? (browse.recs.length ? 3 : 6) : 0} onChoose={choose} />
                {!browse.loading && browse.recs.length === 0 && (
                  <p className="px-1 text-sm text-white/60">{t(lang, browse.failed ? "recommendationsUnavailable" : "nothingHereYet")}</p>
                )}
              </Section>
            )}
          </>
        )}
      </div>
    </motion.main>
  );
}
