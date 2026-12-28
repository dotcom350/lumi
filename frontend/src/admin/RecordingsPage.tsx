import { ChevronLeft, ChevronRight, CircleDot, Download, HardDrive, Loader2, Pause, Play, RotateCcw, RotateCw, Trash2, Video } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { adminApi, authedUrl } from "@/lib/api";
import { serverNow } from "@/lib/time";
import { cn } from "@/lib/utils";

import { Group, Notice, Page, Row, SelectRow, SliderRow, ToggleRow, useSettings } from "./common";

interface RecEvent {
  t: number;
  kind: string;
  labels: string[];
}

interface Recording {
  id: string;
  camera_id: string;
  camera: string;
  start: number;
  end: number;
  duration: number;
  events: RecEvent[];
  labels: string[];
  context: boolean;
  size: number;
  thumb: boolean;
}

interface RecStatus {
  recording: string[];
  reason: string;
  error: string;
  count: number;
  used_bytes: number;
  free_bytes: number;
  oldest: number | null;
}

const WHY: Record<string, string> = {
  always: "always on",
  guard: "anti-intruder mode is on",
  away: "nobody is home",
  schedule: "inside the schedule",
};

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

const NAMES: Record<string, string> = { person: "person", motion: "motion", car: "car", truck: "truck", dog: "dog", cat: "cat" };

/** The colour of an event on the timeline: people red, vehicles blue, animals green, motion grey. */
function tone(labels: string[]) {
  if (labels.includes("person")) return "bg-red-500";
  if (labels.some((l) => ["car", "truck", "bus", "motorcycle", "bicycle"].includes(l))) return "bg-sky-500";
  if (labels.some((l) => ["dog", "cat", "bird", "horse"].includes(l))) return "bg-emerald-500";
  return "bg-zinc-400";
}

const size = (n: number) => (n >= 1024 ** 3 ? `${(n / 1024 ** 3).toFixed(1)} GB` : `${Math.round(n / 1024 ** 2)} MB`);
/** Times are the house's (Admin > General > Time zone), not those of the computer the page is opened on. */
const clock: { tz?: string; h12?: boolean } = {};
const hm = (ts: number) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", timeZone: clock.tz, hour12: clock.h12 });
const hms = (ts: number) =>
  new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: clock.tz, hour12: clock.h12 });
const dayKey = (ts: number) => new Intl.DateTimeFormat("en-CA", { year: "numeric", month: "2-digit", day: "2-digit", timeZone: clock.tz }).format(new Date(ts * 1000));
const dayLabel = (key: string) => {
  const today = dayKey(serverNow() / 1000);
  const yesterday = dayKey(serverNow() / 1000 - 86400);
  if (key === today) return "Today";
  if (key === yesterday) return "Yesterday";
  return new Date(`${key}T12:00:00Z`).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" });
};
const what = (r: Recording) => (r.labels.length ? r.labels.map((l) => NAMES[l] ?? l).join(", ") : "minutes around an event");

export function RecordingsPage() {
  const { settings } = useSettings();
  clock.tz = settings?.general.timezone || undefined;
  clock.h12 = settings?.general.clock_format ? settings.general.clock_format === "12h" : undefined;
  const [items, setItems] = useState<Recording[]>([]);
  const [status, setStatus] = useState<RecStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [camera, setCamera] = useState("");
  const [day, setDay] = useState("");
  const [current, setCurrent] = useState<Recording | null>(null);
  const [seek, setSeek] = useState({ t: 0, n: 0 });
  const [now, setNow] = useState(0);
  const [scrubbing, setScrubbing] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());

  const load = useCallback(async () => {
    try {
      const r = await adminApi.get<{ items: Recording[]; status: RecStatus }>("/api/admin/recordings");
      setItems(r.items);
      setStatus(r.status);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    const t = window.setInterval(() => void load(), 30_000);
    return () => window.clearInterval(t);
  }, [load]);

  const cameras = useMemo(() => [...new Map(items.map((r) => [r.camera_id, r.camera])).entries()], [items]);
  /** Everything recorded by the chosen camera(s), oldest first: the reel. */
  const reel = useMemo(() => items.filter((r) => !camera || r.camera_id === camera).sort((a, b) => a.start - b.start), [items, camera]);
  const days = useMemo(() => [...new Set(reel.map((r) => dayKey(r.start)))].sort().reverse(), [reel]);
  const shownDay = day && days.includes(day) ? day : current ? dayKey(current.start) : days[0] ?? "";
  const ofDay = useMemo(() => reel.filter((r) => dayKey(r.start) === shownDay), [reel, shownDay]);

  const play = useCallback((r: Recording, offset = 0) => {
    setCurrent(r);
    setNow(offset);
    setSeek((s) => ({ t: offset, n: s.n + 1 }));
  }, []);

  const step = (dir: 1 | -1) => {
    if (!current) return;
    const i = reel.findIndex((r) => r.id === current.id);
    const next = reel[i + dir];
    if (next) {
      setDay("");
      play(next);
    }
  };

  const remove = async (ids: string[]) => {
    if (!ids.length || !window.confirm(ids.length === 1 ? "Delete this recording?" : `Delete ${ids.length} recordings?`)) return;
    await adminApi.post("/api/admin/recordings/delete", { ids });
    if (current && ids.includes(current.id)) setCurrent(null);
    setSelected(new Set());
    await load();
  };

  return (
    <Page title="Recordings" description="The cameras recorded on this server, only when something happens. Drag along the reel to go through them, download or delete them.">
      <StatusCard status={status} />
      <Rules />

      {loading ? (
        <div className="flex justify-center py-10 text-muted-foreground">
          <Loader2 className="h-6 w-6 animate-spin" />
        </div>
      ) : !items.length ? (
        <Notice>No recordings yet. When recording is on and something happens (a person, a vehicle, an animal or unusual motion), the minutes around it are saved here.</Notice>
      ) : (
        <>
          {cameras.length > 1 && (
            <div className="flex w-fit gap-1 rounded-full border p-1">
              <Chip on={!camera} onClick={() => setCamera("")}>
                All cameras
              </Chip>
              {cameras.map(([id, name]) => (
                <Chip key={id} on={camera === id} onClick={() => setCamera(id)}>
                  {name}
                </Chip>
              ))}
            </div>
          )}

          <Player
            rec={current}
            seek={seek}
            scrubbing={scrubbing}
            onTime={setNow}
            onEnded={() => step(1)}
            onStep={step}
            onSeekEvent={(r, off) => play(r, off)}
            onStart={() => reel.length && play(reel[reel.length - 1])}
          />

          <Reel
            items={reel}
            current={current}
            now={now}
            scrubbing={scrubbing}
            onScrub={(r, off) => {
              if (current?.id !== r.id) setCurrent(r);
              setNow(off);
              setSeek((s) => ({ t: off, n: s.n + 1 }));
            }}
            onScrubbing={setScrubbing}
          />

          <div className="flex flex-wrap gap-1">
            {days.slice(0, 21).map((d) => (
              <Chip
                key={d}
                on={d === shownDay}
                onClick={() => {
                  setDay(d);
                  const first = reel.find((r) => dayKey(r.start) === d);
                  if (first) play(first);
                }}
              >
                {dayLabel(d)}
              </Chip>
            ))}
          </div>

          <Group title={`${dayLabel(shownDay)} · ${ofDay.length} recording${ofDay.length === 1 ? "" : "s"}`}>
            {selected.size > 0 && (
              <div className="flex items-center justify-between gap-3 bg-secondary/40 px-4 py-2 text-sm">
                <span>{selected.size} selected</span>
                <Button size="sm" variant="destructive" onClick={() => void remove([...selected])}>
                  <Trash2 className="mr-1.5 h-4 w-4" /> Delete
                </Button>
              </div>
            )}
            {[...ofDay].reverse().map((r) => (
              <div key={r.id} className={cn("flex items-center gap-3 px-4 py-3", current?.id === r.id && "bg-secondary/50")}>
                <input
                  type="checkbox"
                  className="h-4 w-4 accent-current"
                  checked={selected.has(r.id)}
                  onChange={(e) => {
                    const s = new Set(selected);
                    if (e.target.checked) s.add(r.id);
                    else s.delete(r.id);
                    setSelected(s);
                  }}
                  aria-label="Select"
                />
                <button type="button" className="flex min-w-0 flex-1 items-center gap-3 text-left" onClick={() => play(r)}>
                  <div className="relative h-14 w-24 shrink-0 overflow-hidden rounded-lg bg-black">
                    {r.thumb ? (
                      <img src={authedUrl(`/api/admin/recordings/${r.id}.jpg`, "admin")} alt="" className="h-full w-full object-cover" loading="lazy" />
                    ) : (
                      <Video className="m-auto mt-4 h-6 w-6 text-white/40" />
                    )}
                    <Play className="absolute inset-0 m-auto h-6 w-6 text-white drop-shadow" />
                  </div>
                  <div className="min-w-0">
                    <div className="font-medium">
                      {hm(r.start)} – {hm(r.end)} · {r.camera}
                    </div>
                    <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
                      {r.labels.length > 0 && <span className={cn("h-2 w-2 rounded-full", tone(r.labels))} />}
                      <span className="truncate">{what(r)}</span>
                      <span>· {size(r.size)}</span>
                    </div>
                  </div>
                </button>
                <a
                  href={authedUrl(`/api/admin/recordings/${r.id}.mp4?download=1`, "admin")}
                  className="rounded-full p-2 text-muted-foreground hover:bg-secondary hover:text-foreground"
                  aria-label="Download"
                  title="Download"
                >
                  <Download className="h-4 w-4" />
                </a>
                <button
                  type="button"
                  className="rounded-full p-2 text-muted-foreground hover:bg-secondary hover:text-destructive"
                  onClick={() => void remove([r.id])}
                  aria-label="Delete"
                  title="Delete"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </div>
            ))}
          </Group>
        </>
      )}
    </Page>
  );
}

function Chip({ on, onClick, children }: { on: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn("rounded-full px-3 py-1 text-sm transition", on ? "bg-foreground text-background" : "text-muted-foreground hover:bg-secondary")}
    >
      {children}
    </button>
  );
}

function StatusCard({ status }: { status: RecStatus | null }) {
  const { settings } = useSettings();
  const r = settings?.recording;
  if (!r || !status) return null;
  const on = status.recording.length > 0;
  return (
    <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border bg-card/80 px-4 py-3">
      <div className="flex items-center gap-3">
        <CircleDot className={cn("h-5 w-5", on ? "animate-pulse text-red-500" : "text-muted-foreground")} />
        <div>
          <div className="font-medium">{!r.enabled ? "Recording is off" : on ? `Recording now: ${WHY[status.reason] ?? status.reason}` : "Waiting: it records when its rules say"}</div>
          {status.error && on && <div className="text-xs text-destructive">{status.error}</div>}
        </div>
      </div>
      <div className="flex items-center gap-2 text-sm text-muted-foreground">
        <HardDrive className="h-4 w-4" />
        {size(status.used_bytes)} used · {size(status.free_bytes)} free on the server
      </div>
    </div>
  );
}

function Rules() {
  const { settings, update } = useSettings();
  const r = settings?.recording;
  if (!r) return null;
  const set = (patch: Partial<NonNullable<typeof r>>) => update("recording", patch);
  const days = r.schedule_days ?? [];
  return (
    <>
      <Group footer="It records in 5-minute pieces. A piece where nothing happened is deleted when the next one ends; when something happens, it keeps that piece and the ones before and after it, so you see the minutes around it.">
        <ToggleRow label="Record the cameras" hint="on this server" checked={r.enabled} onChange={(v) => set({ enabled: v })} />
        {r.enabled && (
          <SelectRow
            label="What to keep"
            value={r.keep}
            options={[
              { value: "events", label: "Only when something happens (saves space)" },
              { value: "all", label: "Everything it records" },
            ]}
            onChange={(v) => set({ keep: v })}
          />
        )}
      </Group>

      {r.enabled && (
        <>
          <Group title="When it records">
            <ToggleRow label="In anti-intruder mode" hint="while it is on" checked={r.when_guard} onChange={(v) => set({ when_guard: v })} />
            <ToggleRow label="When nobody is home" hint="«salí de casa» to Nova, /salgo on Telegram, or the switch below" checked={r.when_away} onChange={(v) => set({ when_away: v })} />
            {r.when_away && (
              <div className="flex items-center justify-between gap-4 px-4 py-3 pl-8">
                <span className="text-sm">{r.away ? "Away now" : "At home now"}</span>
                <Switch checked={r.away} onCheckedChange={(v) => set({ away: v })} aria-label="Away now" />
              </div>
            )}
            <ToggleRow label="Between two hours" hint="for example every night" checked={r.when_schedule} onChange={(v) => set({ when_schedule: v })} />
            {r.when_schedule && (
              <div className="space-y-3 px-4 py-3 pl-8">
                <div className="flex items-center gap-2 text-sm">
                  From
                  <Input type="time" className="w-32" value={r.schedule_from} onChange={(e) => set({ schedule_from: e.target.value })} />
                  to
                  <Input type="time" className="w-32" value={r.schedule_to} onChange={(e) => set({ schedule_to: e.target.value })} />
                </div>
                <div className="flex flex-wrap gap-1">
                  {DAYS.map((d, i) => {
                    const on = !days.length || days.includes(i);
                    return (
                      <button
                        key={d}
                        type="button"
                        className={cn("rounded-full border px-3 py-1 text-xs", on ? "border-foreground bg-foreground text-background" : "text-muted-foreground")}
                        onClick={() => {
                          const all = days.length ? days : [0, 1, 2, 3, 4, 5, 6];
                          const next = on ? all.filter((x) => x !== i) : [...all, i].sort();
                          set({ schedule_days: next.length === 7 ? [] : next });
                        }}
                      >
                        {d}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
            <ToggleRow label="All the time" hint="still keeping only what matters, unless «Everything» is chosen" checked={r.always} onChange={(v) => set({ always: v })} />
          </Group>

          <Group title="What counts as something">
            <Row label="People, vehicles and animals" hint="seen by the detector">
              <span className="text-sm text-muted-foreground">Always</span>
            </Row>
            <ToggleRow label="Unusual motion" hint="part of the picture moving (not a light switching on)" checked={r.motion} onChange={(v) => set({ motion: v })} />
          </Group>

          <Group title="Space">
            <SliderRow label="Keep recordings for" value={r.days} min={1} max={90} format={(v) => (v === 1 ? "1 day" : `${v} days`)} onChange={(v) => set({ days: v })} />
            <SliderRow label="Use at most" hint="the oldest go first when full" value={r.max_gb} min={5} max={1000} step={5} format={(v) => `${v} GB`} onChange={(v) => set({ max_gb: v })} />
            <SelectRow
              label="Quality"
              value={r.quality}
              options={[
                { value: "high", label: "High (the camera's main stream)" },
                { value: "low", label: "Low (smaller files)" },
              ]}
              onChange={(v) => set({ quality: v })}
            />
          </Group>
        </>
      )}
    </>
  );
}

function Player({
  rec,
  seek,
  scrubbing,
  onTime,
  onEnded,
  onStep,
  onSeekEvent,
  onStart,
}: {
  rec: Recording | null;
  seek: { t: number; n: number };
  scrubbing: boolean;
  onTime: (s: number) => void;
  onEnded: () => void;
  onStep: (dir: 1 | -1) => void;
  onSeekEvent: (r: Recording, offset: number) => void;
  onStart: () => void;
}) {
  const ref = useRef<HTMLVideoElement>(null);
  const [playing, setPlaying] = useState(false);
  const [now, setNow] = useState(0);
  const scrubRef = useRef(scrubbing);
  scrubRef.current = scrubbing;
  const durRef = useRef(rec?.duration ?? 0);
  durRef.current = rec?.duration ?? 0;
  const recId = rec?.id;

  // Go to the moment asked for (a tap, a drag on the reel, an event); play unless still dragging
  useEffect(() => {
    const v = ref.current;
    if (!v || !recId) return;
    const go = () => {
      const t = Math.max(0, Math.min(seek.t, (v.duration || durRef.current) - 0.1));
      if (Math.abs(v.currentTime - t) > 0.05) v.currentTime = t;
      if (scrubRef.current) v.pause();
      else void v.play().catch(() => undefined);
    };
    if (v.readyState >= 1) go();
    else v.addEventListener("loadedmetadata", go, { once: true });
    return () => v.removeEventListener("loadedmetadata", go);
    // Only a new moment asked for (not the list refreshing every 30 s)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [recId, seek.n]);

  // Let go of the reel: carry on playing from there
  const wasScrubbing = useRef(false);
  useEffect(() => {
    if (wasScrubbing.current && !scrubbing && ref.current) void ref.current.play().catch(() => undefined);
    wasScrubbing.current = scrubbing;
  }, [scrubbing]);

  if (!rec) {
    return (
      <button
        type="button"
        onClick={onStart}
        className="flex aspect-video w-full flex-col items-center justify-center gap-2 rounded-2xl border bg-black/90 text-sm text-white/70"
      >
        <Play className="h-10 w-10" />
        Play the latest, or drag along the reel below
      </button>
    );
  }
  const jump = (s: number) => {
    if (ref.current) ref.current.currentTime = Math.max(0, Math.min(rec.duration, ref.current.currentTime + s));
  };
  const events = rec.events.filter((e, i, a) => i === 0 || e.t - a[i - 1].t > 15 || e.labels.join() !== a[i - 1].labels.join());
  return (
    <div className="space-y-2">
      <div className="relative overflow-hidden rounded-2xl border bg-black">
        <video
          ref={ref}
          key={rec.id}
          src={authedUrl(`/api/admin/recordings/${rec.id}.mp4`, "admin")}
          controls
          playsInline
          preload="auto"
          className="aspect-video w-full"
          onPlay={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
          onTimeUpdate={(e) => {
            setNow(e.currentTarget.currentTime);
            if (!scrubRef.current) onTime(e.currentTarget.currentTime);
          }}
          onEnded={onEnded}
        />
        <div className="pointer-events-none absolute left-3 top-3 rounded-md bg-black/60 px-2 py-1 text-xs font-medium text-white">
          {rec.camera} · {dayLabel(dayKey(rec.start))} {hms(rec.start + now)}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button size="icon" variant="outline" onClick={() => onStep(-1)} title="Previous recording" aria-label="Previous recording">
          <ChevronLeft className="h-4 w-4" />
        </Button>
        <Button size="icon" variant="outline" onClick={() => jump(-10)} title="Back 10 s" aria-label="Back 10 seconds">
          <RotateCcw className="h-4 w-4" />
        </Button>
        <Button size="icon" onClick={() => (ref.current?.paused ? void ref.current.play() : ref.current?.pause())} aria-label={playing ? "Pause" : "Play"}>
          {playing ? <Pause className="h-4 w-4" /> : <Play className="h-4 w-4" />}
        </Button>
        <Button size="icon" variant="outline" onClick={() => jump(10)} title="Forward 10 s" aria-label="Forward 10 seconds">
          <RotateCw className="h-4 w-4" />
        </Button>
        <Button size="icon" variant="outline" onClick={() => onStep(1)} title="Next recording" aria-label="Next recording">
          <ChevronRight className="h-4 w-4" />
        </Button>
        <div className="ml-1 text-sm text-muted-foreground">{what(rec)}</div>
        <a
          href={authedUrl(`/api/admin/recordings/${rec.id}.mp4?download=1`, "admin")}
          className="ml-auto inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-sm hover:bg-secondary"
        >
          <Download className="h-4 w-4" /> Download
        </a>
      </div>
      {events.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {events.slice(0, 12).map((e) => (
            <button
              key={e.t}
              type="button"
              onClick={() => onSeekEvent(rec, Math.max(0, e.t - rec.start - 3))}
              className="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs hover:bg-secondary"
            >
              <span className={cn("h-2 w-2 rounded-full", tone(e.labels))} />
              {hms(e.t)} · {e.labels.map((l) => NAMES[l] ?? l).join(", ")}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

const PX_PER_S = 0.4; // 5 minutes = 120 px
const GAP_PX = 56;

type Block =
  | { kind: "rec"; r: Recording; x: number; w: number }
  | { kind: "gap"; x: number; w: number; seconds: number; day: string | null };

/** Only what was recorded, one piece after another; the time between them folds into a small gap. */
function layout(items: Recording[]): { blocks: Block[]; width: number } {
  const blocks: Block[] = [];
  let x = 0;
  let prev: Recording | null = null;
  for (const r of items) {
    const newDay = !prev || dayKey(prev.start) !== dayKey(r.start);
    if (prev && (r.start - prev.end > 20 || newDay)) {
      blocks.push({ kind: "gap", x, w: GAP_PX, seconds: Math.max(0, r.start - prev.end), day: newDay ? dayKey(r.start) : null });
      x += GAP_PX;
    } else if (!prev) {
      blocks.push({ kind: "gap", x, w: 8, seconds: 0, day: dayKey(r.start) });
      x += 8;
    }
    const w = Math.max(28, r.duration * PX_PER_S);
    blocks.push({ kind: "rec", r, x, w });
    x += w;
    prev = r;
  }
  return { blocks, width: x + 24 };
}

const gapText = (s: number) => (s >= 86400 ? `${Math.round(s / 86400)} d` : s >= 3600 ? `${Math.floor(s / 3600)} h${s % 3600 >= 600 ? ` ${Math.round((s % 3600) / 60)}m` : ""}` : `${Math.max(1, Math.round(s / 60))} min`);

/** The reel: drag along it with the mouse (or a finger) and the video follows, across pieces, without a break. */
function Reel({
  items,
  current,
  now,
  scrubbing,
  onScrub,
  onScrubbing,
}: {
  items: Recording[];
  current: Recording | null;
  now: number;
  scrubbing: boolean;
  onScrub: (r: Recording, offset: number) => void;
  onScrubbing: (v: boolean) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const { blocks, width } = useMemo(() => layout(items), [items]);
  const [hover, setHover] = useState<{ x: number; t: number } | null>(null);
  const userScrolled = useRef(0);
  const frame = useRef(0);
  const lastId = useRef<string | null>(null);

  /** A point on the reel: the piece under it and the second inside the piece (a gap snaps to the next piece). */
  const at = useCallback(
    (x: number): { r: Recording; off: number } | null => {
      let next: Block | undefined;
      for (const b of blocks) {
        if (b.kind !== "rec") continue;
        if (x >= b.x && x <= b.x + b.w) return { r: b.r, off: ((x - b.x) / b.w) * b.r.duration };
        if (b.x > x) {
          next = b;
          break;
        }
      }
      if (next && next.kind === "rec") return { r: next.r, off: 0 };
      const last = [...blocks].reverse().find((b) => b.kind === "rec");
      return last && last.kind === "rec" ? { r: last.r, off: Math.max(0, last.r.duration - 1) } : null;
    },
    [blocks],
  );

  const xOf = (clientX: number) => {
    const el = box.current;
    if (!el) return 0;
    return clientX - el.getBoundingClientRect().left + el.scrollLeft;
  };

  const scrubTo = (clientX: number) => {
    const x = xOf(clientX);
    cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(() => {
      const p = at(x);
      if (p) onScrub(p.r, p.off);
    });
  };

  // The mouse wheel moves along the reel
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const wheel = (e: WheelEvent) => {
      if (Math.abs(e.deltaY) <= Math.abs(e.deltaX)) return;
      e.preventDefault();
      el.scrollLeft += e.deltaY;
      userScrolled.current = Date.now();
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, []);

  const cur = current ? blocks.find((b) => b.kind === "rec" && b.r.id === current.id) : undefined;
  const head = cur ? cur.x + (Math.min(now, current!.duration) / current!.duration) * cur.w : null;

  // Keep the playhead in view while it plays (not while you look elsewhere on the reel)
  useEffect(() => {
    const el = box.current;
    if (!el || head == null || scrubbing) return;
    const jumped = current?.id !== lastId.current;
    lastId.current = current?.id ?? null;
    if (!jumped && Date.now() - userScrolled.current < 4000) return;
    if (jumped || head < el.scrollLeft + 40 || head > el.scrollLeft + el.clientWidth - 80) {
      el.scrollTo({ left: Math.max(0, head - el.clientWidth / 2), behavior: jumped ? "smooth" : "auto" });
    }
  }, [head, scrubbing, current]);

  // Start at the newest
  useEffect(() => {
    const el = box.current;
    if (el && !current) el.scrollLeft = el.scrollWidth;
  }, [width, current]);

  if (!items.length) return null;
  return (
    <div className="rounded-2xl border bg-card/80 py-3">
      <div
        ref={box}
        className={cn("relative overflow-x-auto px-3 pb-2 [scrollbar-width:thin] select-none", scrubbing ? "cursor-grabbing" : "cursor-grab")}
        onScroll={() => !scrubbing && (userScrolled.current = Date.now())}
        onPointerDown={(e) => {
          if (e.button !== 0 || e.target === e.currentTarget) return; // the scrollbar scrolls, it doesn't scrub
          (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
          onScrubbing(true);
          scrubTo(e.clientX);
        }}
        onPointerMove={(e) => {
          const x = xOf(e.clientX);
          const p = at(x);
          setHover(p ? { x, t: p.r.start + p.off } : null);
          if (scrubbing) {
            scrubTo(e.clientX);
            // Near an edge while dragging: the reel moves along
            const el = box.current!;
            const rel = e.clientX - el.getBoundingClientRect().left;
            if (rel < 30) el.scrollLeft -= 12;
            else if (rel > el.clientWidth - 30) el.scrollLeft += 12;
          }
        }}
        onPointerUp={() => onScrubbing(false)}
        onPointerCancel={() => onScrubbing(false)}
        onPointerLeave={() => setHover(null)}
      >
        <div className="relative h-[104px]" style={{ width }}>
          {blocks.map((b, i) =>
            b.kind === "gap" ? (
              <div key={`g${i}`} className="absolute top-5 flex h-16 flex-col items-center justify-center" style={{ left: b.x, width: b.w }}>
                {b.day && (
                  <span className="absolute -top-5 left-1 whitespace-nowrap rounded bg-foreground px-1.5 py-0.5 text-[10px] font-semibold text-background">
                    {dayLabel(b.day)}
                  </span>
                )}
                {b.seconds > 0 && (
                  <>
                    <div className="h-full w-px border-l border-dashed border-muted-foreground/50" />
                    <span className="absolute rounded bg-card px-1 text-[10px] text-muted-foreground">{gapText(b.seconds)}</span>
                  </>
                )}
              </div>
            ) : (
              <div key={b.r.id} className="absolute top-5" style={{ left: b.x, width: b.w }}>
                <div
                  className={cn(
                    "relative h-16 overflow-hidden rounded-md border-x border-background bg-zinc-800 bg-cover bg-center",
                    current?.id === b.r.id && "ring-2 ring-foreground",
                  )}
                  style={b.r.thumb ? { backgroundImage: `url(${authedUrl(`/api/admin/recordings/${b.r.id}.jpg`, "admin")})` } : undefined}
                >
                  <div className="absolute inset-0 bg-black/30" />
                  {b.r.events.map((e) => (
                    <div
                      key={e.t}
                      className={cn("absolute top-0 h-full w-[2px] opacity-80", tone(e.labels))}
                      style={{ left: `${Math.max(0, Math.min(100, ((e.t - b.r.start) / b.r.duration) * 100))}%` }}
                    />
                  ))}
                </div>
                {b.w >= 60 && <span className="mt-1 block text-[10px] text-muted-foreground">{hm(b.r.start)}</span>}
              </div>
            ),
          )}
          {head != null && (
            <div className="pointer-events-none absolute top-3 h-[76px] w-0.5 -translate-x-1/2 bg-red-500" style={{ left: head }}>
              <div className="absolute -top-1 left-1/2 h-2.5 w-2.5 -translate-x-1/2 rounded-full bg-red-500" />
            </div>
          )}
          {hover && (
            <div
              className="pointer-events-none absolute top-0 -translate-x-1/2 whitespace-nowrap rounded bg-foreground px-1.5 py-0.5 text-[10px] text-background"
              style={{ left: hover.x }}
            >
              {hms(hover.t)}
            </div>
          )}
        </div>
      </div>
      <div className="flex flex-wrap gap-3 px-4 text-[11px] text-muted-foreground">
        <Legend c="bg-red-500" label="person" />
        <Legend c="bg-sky-500" label="vehicle" />
        <Legend c="bg-emerald-500" label="animal" />
        <Legend c="bg-zinc-400" label="motion" />
        <span className="ml-auto">Drag to move through the recordings · the wheel scrolls</span>
      </div>
    </div>
  );
}

function Legend({ c, label }: { c: string; label: string }) {
  return (
    <span className="inline-flex items-center gap-1">
      <span className={cn("h-2 w-2 rounded-full", c)} />
      {label}
    </span>
  );
}
