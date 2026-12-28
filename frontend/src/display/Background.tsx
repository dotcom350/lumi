import { AnimatePresence, motion } from "motion/react";
import { useEffect, useMemo, useRef, useState } from "react";

import { api, artUrl, authedUrl } from "@/lib/api";
import { extractPalette, rgb, type Palette } from "@/lib/color";
import { t } from "@/lib/i18n";
import { houseWall, serverNow } from "@/lib/time";
import type { CommonsWallpaper, Lang, VideoWallpaper, Weather } from "@/lib/types";

interface Props {
  wallpaper: string;
  rotateMinutes: number;
  artwork: string | null;
  night: boolean;
  weather: Weather | null;
  lang: Lang;
  showCredit: boolean;
  reducedMotion: boolean;
  onLuminance: (lum: number) => void;
}

/** Map weather to a Commons collection for weather-reactive wallpapers. */
function weatherCollection(w: Weather | null): string {
  if (!w) return "nature";
  if (!w.is_day) return "night";
  switch (w.condition) {
    case "rain":
    case "drizzle":
    case "storm":
      return "rain";
    case "snow":
      return "snow";
    case "cloudy":
    case "fog":
      return "clouds";
    case "clear":
      return "mountains";
    default:
      return "lakes";
  }
}

function timeOfDayGradient(d = houseWall(new Date(serverNow()))): string {
  const h = d.getHours() + d.getMinutes() / 60;
  if (h < 5 || h >= 21) return "radial-gradient(120% 90% at 30% 10%, #1b2550 0%, #0b1026 45%, #03040b 100%)";
  if (h < 8) return "radial-gradient(120% 90% at 70% 90%, #ffb38a 0%, #c86f9a 35%, #3b3f8f 75%, #141a3d 100%)";
  if (h < 17) return "radial-gradient(130% 100% at 20% 0%, #bfe3ff 0%, #5aa7ff 40%, #2a5fd6 80%, #173a8a 100%)";
  if (h < 19.5) return "radial-gradient(120% 90% at 50% 100%, #ffcf7a 0%, #ff7f6b 30%, #8b4fb8 65%, #2b2a6b 100%)";
  return "radial-gradient(120% 90% at 40% 100%, #ff8a6b 0%, #6a3f9c 40%, #1d1f4d 80%, #090b1e 100%)";
}

export function Background({ wallpaper, rotateMinutes, artwork, night, weather, lang, showCredit, reducedMotion, onLuminance }: Props) {
  const [photos, setPhotos] = useState<CommonsWallpaper[]>([]);
  const [index, setIndex] = useState(0);
  const [palette, setPalette] = useState<Palette | null>(null);

  const collection = useMemo(() => {
    if (wallpaper.startsWith("commons:")) return wallpaper.slice(8);
    if (wallpaper === "weather") return weatherCollection(weather);
    return null;
  }, [wallpaper, weather]);

  // Load the Commons collection (cached server-side, served same-origin).
  useEffect(() => {
    if (!collection) return;
    let cancelled = false;
    api
      .get<CommonsWallpaper[]>(`/api/wallpapers/commons/${collection}`)
      .then((list) => {
        if (cancelled) return;
        setPhotos(list);
        setIndex(Math.floor(Math.random() * Math.max(1, list.length)));
      })
      .catch(() => setPhotos([]));
    return () => {
      cancelled = true;
    };
  }, [collection]);

  // Rotate photos.
  useEffect(() => {
    if (!collection || photos.length < 2 || rotateMinutes <= 0) return;
    const id = window.setInterval(() => setIndex((i) => (i + 1) % photos.length), rotateMinutes * 60_000);
    return () => clearInterval(id);
  }, [collection, photos.length, rotateMinutes]);

  // Prefetch the next photo so the rotation cross-fade is instant, not a download.
  useEffect(() => {
    if (photos.length < 2) return;
    const next = photos[(index + 1) % photos.length];
    if (next?.url) {
      const img = new Image();
      img.src = next.url;
    }
  }, [photos, index]);

  // Video wallpapers: one chosen video, or every saved video in turn ("videos").
  const [videoIds, setVideoIds] = useState<string[]>([]);
  const [videoIndex, setVideoIndex] = useState(0);
  useEffect(() => {
    if (wallpaper.startsWith("video:")) {
      setVideoIds([wallpaper.slice(6)]);
      setVideoIndex(0);
      return;
    }
    if (wallpaper !== "videos") {
      setVideoIds([]);
      return;
    }
    let cancelled = false;
    api
      .get<VideoWallpaper[]>("/api/wallpapers/videos")
      .then((list) => {
        if (cancelled) return;
        const ids = list.filter((v) => v.status === "ready").map((v) => v.id);
        setVideoIds(ids);
        setVideoIndex(Math.floor(Math.random() * Math.max(1, ids.length)));
      })
      .catch(() => setVideoIds([]));
    return () => {
      cancelled = true;
    };
  }, [wallpaper]);
  useEffect(() => {
    if (videoIds.length < 2 || rotateMinutes <= 0) return;
    const id = window.setInterval(() => setVideoIndex((i) => (i + 1) % videoIds.length), rotateMinutes * 60_000);
    return () => clearInterval(id);
  }, [videoIds.length, rotateMinutes]);
  const videoId = videoIds.length ? videoIds[videoIndex % videoIds.length] : null;
  const videoThumb = videoId ? authedUrl(`/api/wallpapers/videos/${videoId}.jpg`) : null;

  const photo = collection && photos.length ? photos[index % photos.length] : null;
  const customUrl = wallpaper.startsWith("custom:") ? authedUrl(`/api/wallpapers/custom/${wallpaper.slice(7)}`) : null;
  const imageUrl = photo?.url ?? customUrl;
  const lumSource = imageUrl ?? videoThumb;
  const art = artUrl(artwork);

  // Luminance of whatever is behind the glass, used to adapt contrast.
  useEffect(() => {
    const src = art ?? lumSource;
    if (!src) {
      onLuminance(night || wallpaper === "black" ? 0 : 0.3);
      setPalette(null);
      return;
    }
    let cancelled = false;
    extractPalette(src).then((p) => {
      if (cancelled) return;
      if (art) setPalette(p);
      else setPalette(null);
      onLuminance(p?.luminance ?? 0.35);
    });
    return () => {
      cancelled = true;
    };
  }, [art, lumSource, night, wallpaper, onLuminance]);

  let layer: { key: string; node: JSX.Element };
  if (night) {
    layer = { key: "night", node: <div className="absolute inset-0 bg-black" /> };
  } else if (art) {
    const p1 = palette ? rgb(palette.primary) : "#1c1c28";
    const p2 = palette ? rgb(palette.secondary) : "#0b0b12";
    layer = {
      key: `art-${art}`,
      node: (
        <div className="absolute inset-0" style={{ background: `radial-gradient(120% 120% at 20% 10%, ${p1} 0%, ${p2} 60%, #050507 100%)` }}>
          <img src={art} alt="" className="absolute inset-0 h-full w-full scale-125 object-cover opacity-70 blur-[90px] saturate-150" />
          <div className="absolute inset-0 bg-[radial-gradient(80%_80%_at_50%_40%,transparent,rgb(0_0_0/0.45))]" />
        </div>
      ),
    };
  } else if (videoId) {
    layer = { key: `video-${videoId}`, node: <VideoLoop id={videoId} /> };
  } else if (imageUrl) {
    layer = {
      key: imageUrl,
      node: (
        <div
          className="absolute inset-0 h-full w-full bg-cover bg-center"
          // Inline blurred preview (LQIP): shows instantly so the screen is never black while the full image downloads.
          style={photo?.blur ? { backgroundImage: `url(${photo.blur})` } : undefined}
        >
          <motion.img
            src={imageUrl}
            alt=""
            decoding="async"
            className="absolute inset-0 h-full w-full object-cover"
            initial={{ scale: 1.06 }}
            animate={reducedMotion ? undefined : { scale: [1.06, 1.12] }}
            transition={{ duration: 60, ease: "linear", repeat: Infinity, repeatType: "mirror" }}
          />
        </div>
      ),
    };
  } else if (wallpaper === "gradient:blue") {
    layer = { key: "blue", node: <BlueWaves animate={!reducedMotion} /> };
  } else if (wallpaper === "gradient:aurora") {
    layer = { key: "aurora", node: <Aurora animate={!reducedMotion} /> };
  } else if (wallpaper === "gradient:dark") {
    layer = { key: "dark", node: <div className="absolute inset-0" style={{ background: "radial-gradient(90% 70% at 25% 20%, #23233a 0%, #0d0d17 55%, #030305 100%)" }} /> };
  } else if (wallpaper === "time-of-day") {
    layer = { key: `tod-${houseWall(new Date(serverNow())).getHours()}`, node: <div className="absolute inset-0" style={{ background: timeOfDayGradient() }} /> };
  } else if (wallpaper === "black") {
    layer = { key: "black", node: <div className="absolute inset-0 bg-black" /> };
  } else {
    // Collection still loading or offline: a calm gradient instead of a blank screen.
    layer = { key: "fallback", node: <div className="absolute inset-0" style={{ background: timeOfDayGradient() }} /> };
  }

  return (
    <div className="fixed inset-0 -z-10 overflow-hidden bg-black" aria-hidden={!photo}>
      <AnimatePresence initial={false}>
        <motion.div key={layer.key} className="absolute inset-0" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: 1.6, ease: "easeInOut" }}>
          {layer.node}
        </motion.div>
      </AnimatePresence>
      {/* Adaptive scrim keeps text legible on bright photos */}
      {!night && (
        <div
          className="absolute inset-0 transition-[background] duration-1000"
          style={{
            // Average luminance misses bright skies behind the clock, so the centre band gets extra density.
            background:
              "radial-gradient(70% 45% at 50% 38%, rgb(0 0 0 / calc(var(--scrim) * 0.7)) 0%, transparent 100%), linear-gradient(180deg, rgb(0 0 0 / calc(var(--scrim) * 0.6)) 0%, rgb(0 0 0 / var(--scrim)) 100%)",
          }}
        />
      )}
      {showCredit && photo && !art && !night && (
        <a
          href={photo.source_url}
          target="_blank"
          rel="noreferrer"
          className="pointer-events-auto absolute bottom-[max(0.5rem,env(safe-area-inset-bottom))] left-[max(0.75rem,env(safe-area-inset-left))] z-10 max-w-[60vw] truncate text-[11px] text-white/55 hover:text-white/80"
        >
          {t(lang, "photo")}: {photo.author} · {photo.license} · Wikimedia Commons
        </a>
      )}
    </div>
  );
}

/** A silent video looping behind everything, served from the server. */
function VideoLoop({ id }: { id: string }) {
  const ref = useRef<HTMLVideoElement>(null);
  const [failed, setFailed] = useState(false);
  const poster = authedUrl(`/api/wallpapers/videos/${id}.jpg`);
  useEffect(() => {
    const v = ref.current;
    if (!v) return;
    v.muted = true;
    // Some browsers (and the kiosk WebView) start a muted video only when asked.
    const kick = () => void v.play().catch(() => undefined);
    kick();
    document.addEventListener("visibilitychange", kick);
    return () => document.removeEventListener("visibilitychange", kick);
  }, [id]);
  if (failed) return <img src={poster} alt="" className="absolute inset-0 h-full w-full object-cover" />;
  return (
    <video
      ref={ref}
      src={authedUrl(`/api/wallpapers/videos/${id}.mp4`)}
      poster={poster}
      autoPlay
      muted
      loop
      playsInline
      preload="auto"
      disablePictureInPicture
      onError={() => setFailed(true)}
      className="absolute inset-0 h-full w-full object-cover"
    />
  );
}

function BlueWaves({ animate }: { animate: boolean }) {
  return (
    <div className="absolute inset-0" style={{ background: "linear-gradient(160deg, #cfe3f7 0%, #6fa8e8 35%, #1f5fd6 70%, #0b2f8f 100%)" }}>
      {[
        { c: "#ffffff", o: 0.55, x: "-10%", y: "55%", w: "90%", r: -12, d: 26 },
        { c: "#1e4fd8", o: 0.9, x: "30%", y: "30%", w: "110%", r: 18, d: 32 },
        { c: "#7fb6ff", o: 0.7, x: "-20%", y: "75%", w: "120%", r: -6, d: 38 },
        { c: "#f3e9cf", o: 0.45, x: "-25%", y: "20%", w: "60%", r: 30, d: 44 },
      ].map((b, i) => (
        <motion.div
          key={i}
          className="absolute h-[38%] rounded-[50%] blur-[60px]"
          style={{ left: b.x, top: b.y, width: b.w, background: b.c, opacity: b.o, rotate: b.r }}
          animate={animate ? { x: ["0%", "6%", "0%"], rotate: [b.r, b.r + 6, b.r] } : undefined}
          transition={{ duration: b.d, repeat: Infinity, ease: "easeInOut" }}
        />
      ))}
    </div>
  );
}

function Aurora({ animate }: { animate: boolean }) {
  return (
    <div className="absolute inset-0 bg-[#03060f]">
      {[
        { c: "#1fe0a0", x: "5%", y: "10%", s: "60vmax", d: 22 },
        { c: "#2a7bff", x: "45%", y: "0%", s: "55vmax", d: 28 },
        { c: "#a34dff", x: "25%", y: "35%", s: "50vmax", d: 34 },
        { c: "#00c2d1", x: "60%", y: "30%", s: "40vmax", d: 26 },
      ].map((b, i) => (
        <motion.div
          key={i}
          className="absolute rounded-full opacity-50 mix-blend-screen blur-[80px]"
          style={{ left: b.x, top: b.y, width: b.s, height: `calc(${b.s} * 0.45)`, background: b.c }}
          animate={animate ? { x: ["-8%", "8%", "-8%"], y: ["0%", "10%", "0%"], scaleY: [1, 1.4, 1] } : undefined}
          transition={{ duration: b.d, repeat: Infinity, ease: "easeInOut" }}
        />
      ))}
      <div className="absolute inset-x-0 bottom-0 h-1/3 bg-gradient-to-t from-black to-transparent" />
    </div>
  );
}
