import { ChevronLeft, ChevronRight, CircleDot, Download, HardDrive, Loader2, Pause, Play, RotateCcw, RotateCw, Trash2, Video } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { adminApi, authedUrl } from "@/lib/api";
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
const hm = (ts: number) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const hms = (ts: number) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const dayKey = (ts: number) => {
  const d = new Date(ts * 1000);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};
const dayStart = (key: string) => new Date(`${key}T00:00:00`).getTime() / 1000;
const dayLabel = (key: string) => {
  const today = dayKey(Date.now() / 1000);
  const yesterday = dayKey(Date.now() / 1000 - 86400);
  if (key === today) return "Today";
  if (key === yesterday) return "Yesterday";
  return new Date(`${key}T12:00:00`).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
};
const what = (r: Recording) => (r.labels.length ? r.labels.map((l) => NAMES[l] ?? l).join(", ") : "minutes around an event");

export function RecordingsPage() {
  const [items, setItems] = useState<Recording[]>([]);
  const [status, setStatus] = useState<RecStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [camera, setCamera] = useState("");
  const [day, setDay] = useState("");
  const [current, setCurrent] = useState<Recording | null>(null);
  const [seekTo, setSeekTo] = useState(0);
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
  const forCamera = useMemo(() => items.filter((r) => !camera || r.camera_id === camera), [items, camera]);
  const days = useMemo(() => [...new Set(forCamera.map((r) => dayKey(r.start)))].sort().reverse(), [forCamera]);
  const shownDay = day && days.includes(day) ? day : days[0] ?? "";
  const ofDay = useMemo(() => forCamera.filter((r) => dayKey(r.start) === shownDay).sort((a, b) => a.start - b.start), [forCamera, shownDay]);

  const play = (r: Recording, offset = 0) => {
    setCurrent(r);
    setSeekTo(offset);
  };

  const step = (dir: 1 | -1) => {
    if (!current) return;
    const list = [...forCamera].sort((a, b) => a.start - b.start);
    const i = list.findIndex((r) => r.id === current.id);
    const next = list[i + dir];
    if (next) {
      setDay(dayKey(next.start));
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
    <Page title="Recordings" description="The cameras recorded on this server, only when something happens. Watch them on a timeline, download or delete them.">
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
          <div className="flex flex-wrap items-center gap-2">
            {cameras.length > 1 && (
              <div className="flex gap-1 rounded-full border p-1">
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
            <div className="flex flex-wrap gap-1">
              {days.slice(0, 14).map((d) => (
                <Chip key={d} on={d === shownDay} onClick={() => setDay(d)}>
                  {dayLabel(d)}
                </Chip>
              ))}
            </div>
          </div>

          <Player
            rec={current}
            seekTo={seekTo}
            onEnded={() => step(1)}
            onStep={step}
            onSeekEvent={(r, off) => play(r, off)}
          />

          <Timeline day={shownDay} items={ofDay} current={current} onPick={play} />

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
  seekTo,
  onEnded,
  onStep,
  onSeekEvent,
}: {
  rec: Recording | null;
  seekTo: number;
  onEnded: () => void;
  onStep: (dir: 1 | -1) => void;
  onSeekEvent: (r: Recording, offset: number) => void;
}) {
  const ref = useRef<HTMLVideoElement>(null);
  const [playing, setPlaying] = useState(false);
  const [now, setNow] = useState(0);

  useEffect(() => {
    const v = ref.current;
    if (!v || !rec) return;
    const go = () => {
      v.currentTime = Math.max(0, seekTo);
      void v.play().catch(() => undefined);
    };
    if (v.readyState >= 1) go();
    else v.addEventListener("loadedmetadata", go, { once: true });
    return () => v.removeEventListener("loadedmetadata", go);
  }, [rec, seekTo]);

  if (!rec) {
    return (
      <div className="flex aspect-video w-full items-center justify-center rounded-2xl border bg-black/90 text-sm text-white/60">
        Pick a recording, or a moment on the timeline
      </div>
    );
  }
  const jump = (s: number) => {
    if (ref.current) ref.current.currentTime = Math.max(0, Math.min(rec.duration, ref.current.currentTime + s));
  };
  const events = rec.events.filter((e, i, a) => i === 0 || e.t - a[i - 1].t > 15 || e.labels.join() !== a[i - 1].labels.join());
  return (
    <div className="space-y-2">
      <div className="overflow-hidden rounded-2xl border bg-black">
        <video
          ref={ref}
          key={rec.id}
          src={authedUrl(`/api/admin/recordings/${rec.id}.mp4`, "admin")}
          controls
          playsInline
          className="aspect-video w-full"
          onPlay={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
          onTimeUpdate={(e) => setNow(e.currentTarget.currentTime)}
          onEnded={onEnded}
        />
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button size="icon" variant="outline" onClick={() => onStep(-1)} title="Previous recording" aria-label="Previous recording">
          <ChevronLeft className="h-4 w-4" />
        </Button>
        <Button size="icon" variant="outline" onClick={() => jump(-10)} title="Back 10 s" aria-label="Back 10 seconds">
          <RotateCcw className="h-4 w-4" />
        </Button>
        <Button
          size="icon"
          onClick={() => (ref.current?.paused ? void ref.current.play() : ref.current?.pause())}
          aria-label={playing ? "Pause" : "Play"}
        >
          {playing ? <Pause className="h-4 w-4" /> : <Play className="h-4 w-4" />}
        </Button>
        <Button size="icon" variant="outline" onClick={() => jump(10)} title="Forward 10 s" aria-label="Forward 10 seconds">
          <RotateCw className="h-4 w-4" />
        </Button>
        <Button size="icon" variant="outline" onClick={() => onStep(1)} title="Next recording" aria-label="Next recording">
          <ChevronRight className="h-4 w-4" />
        </Button>
        <div className="ml-1 text-sm">
          <span className="font-medium">{rec.camera}</span> · {hms(rec.start + now)}
        </div>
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

/** The day, midnight to midnight: a block for each recording and a mark for each event; tap anywhere to go there. */
function Timeline({ day, items, current, onPick }: { day: string; items: Recording[]; current: Recording | null; onPick: (r: Recording, offset: number) => void }) {
  const bar = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<number | null>(null);
  if (!day) return null;
  const from = dayStart(day);
  const span = 86400;
  const pct = (t: number) => `${Math.max(0, Math.min(100, ((t - from) / span) * 100))}%`;
  const at = (clientX: number) => {
    const box = bar.current?.getBoundingClientRect();
    if (!box) return null;
    return from + ((clientX - box.left) / box.width) * span;
  };
  const pick = (clientX: number) => {
    const t = at(clientX);
    if (t == null || !items.length) return;
    // The recording at that moment, or the nearest one
    const inside = items.find((r) => t >= r.start && t <= r.end);
    const r = inside ?? items.reduce((best, x) => (Math.abs(x.start - t) < Math.abs(best.start - t) ? x : best), items[0]);
    onPick(r, inside ? t - r.start : 0);
  };
  return (
    <div className="rounded-2xl border bg-card/80 px-4 pb-2 pt-4">
      <div
        ref={bar}
        className="relative h-12 cursor-pointer rounded-lg bg-secondary/60"
        onClick={(e) => pick(e.clientX)}
        onMouseMove={(e) => setHover(at(e.clientX))}
        onMouseLeave={() => setHover(null)}
      >
        {items.map((r) => (
          <div
            key={r.id}
            className={cn("absolute top-1 bottom-1 min-w-[4px] rounded-sm", current?.id === r.id ? "bg-foreground/70" : "bg-foreground/25")}
            style={{ left: pct(r.start), width: `${((r.end - r.start) / span) * 100}%` }}
            title={`${hm(r.start)} – ${hm(r.end)} · ${what(r)}`}
          />
        ))}
        {items.flatMap((r) =>
          r.events.map((e) => (
            <div key={`${r.id}-${e.t}`} className={cn("pointer-events-none absolute top-0 h-2.5 w-[3px] -translate-x-1/2 rounded-full", tone(e.labels))} style={{ left: pct(e.t) }} />
          )),
        )}
        {hover != null && (
          <div className="pointer-events-none absolute -top-6 -translate-x-1/2 rounded bg-foreground px-1.5 py-0.5 text-[10px] text-background" style={{ left: pct(hover) }}>
            {hm(hover)}
          </div>
        )}
      </div>
      <div className="relative mt-1 h-4 text-[10px] text-muted-foreground">
        {[0, 3, 6, 9, 12, 15, 18, 21, 24].map((h) => (
          <span key={h} className="absolute -translate-x-1/2" style={{ left: `${(h / 24) * 100}%` }}>
            {String(h % 24).padStart(2, "0")}:00
          </span>
        ))}
      </div>
      <div className="mt-2 flex flex-wrap gap-3 text-[11px] text-muted-foreground">
        <Legend c="bg-red-500" label="person" />
        <Legend c="bg-sky-500" label="vehicle" />
        <Legend c="bg-emerald-500" label="animal" />
        <Legend c="bg-zinc-400" label="motion" />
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
