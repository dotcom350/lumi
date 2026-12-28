import { BellRing, Cctv, Check, Eye, EyeOff, Loader2, Move, Pencil, Plus, ScanSearch, Search, Send, ShieldAlert, Trash2, Volume2, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { adminApi, authedUrl } from "@/lib/api";
import { serverNow } from "@/lib/time";
import type { CameraItem } from "@/lib/types";
import { cn } from "@/lib/utils";

import { Group, Notice, Page, SliderRow, useSettings } from "./common";

interface Probe {
  ok: boolean;
  error?: string;
  protocol?: string;
  host?: string;
  model?: string;
  streams?: { label: string; uri: string; width: number; height: number }[];
  ptz?: boolean;
  audio?: boolean;
  username?: string;
}

const EXAMPLES = [
  { label: "ONVIF", value: "onvif://admin:password@192.168.1.64:8000", hint: "Most IP cameras. Lumi finds the streams and the controls by itself." },
  { label: "RTSP", value: "rtsp://admin:password@192.168.1.64:554/stream1", hint: "The camera's video address, from its manual or app." },
  { label: "HTTP / MJPEG", value: "http://192.168.1.64/video.mjpg", hint: "Older cameras and phone camera apps. A snapshot address (.jpg) works too." },
  { label: "Just the IP", value: "192.168.1.64", hint: "Lumi looks for ONVIF on the usual ports. Add the user and password below." },
];

/** What can raise an alert (the detector knows 90 kinds of things; these are the ones worth an alert). */
const ALERT_KINDS: { id: string; label: string }[] = [
  { id: "person", label: "Person" },
  { id: "car", label: "Car" },
  { id: "truck", label: "Truck" },
  { id: "motorcycle", label: "Motorcycle" },
  { id: "bicycle", label: "Bicycle" },
  { id: "dog", label: "Dog" },
  { id: "cat", label: "Cat" },
  { id: "bird", label: "Bird" },
  { id: "backpack", label: "Backpack" },
  { id: "suitcase", label: "Suitcase" },
];

/** What an address says, shown as the person types it (the password masked). */
function readAddress(text: string): { protocol: string; host: string; user: string; password: string } | null {
  const raw = text.trim();
  if (!raw) return null;
  const m = raw.match(/^([a-z]+):\/\/(.*)$/i);
  const protocol = m ? m[1].toLowerCase() : "onvif";
  let rest = m ? m[2] : raw;
  let user = "";
  let password = "";
  const ats = [...rest.matchAll(/@/g)].map((x) => x.index ?? 0).reverse();
  for (const at of ats) {
    if (/^[A-Za-z0-9.\-[\]]+(:\d+)?(\/|\?|$)/.test(rest.slice(at + 1))) {
      const auth = rest.slice(0, at);
      rest = rest.slice(at + 1);
      const colon = auth.indexOf(":");
      user = colon < 0 ? auth : auth.slice(0, colon);
      password = colon < 0 ? "" : auth.slice(colon + 1);
      break;
    }
  }
  const host = rest.split(/[/?]/)[0];
  return { protocol, host, user: decodeURIComponent(user), password: decodeURIComponent(password) };
}

/** The address without its password, for showing back. */
function masked(text: string): string {
  const a = readAddress(text);
  if (!a?.password) return text;
  return text.replace(a.password, "•".repeat(Math.min(10, a.password.length)));
}

function Facts({ p }: { p: Probe | CameraItem }) {
  const streams = p.streams ?? [];
  return (
    <div className="flex flex-wrap gap-1.5 text-xs">
      <span className="rounded-full bg-white/10 px-2.5 py-1 uppercase tracking-wide">{p.protocol}</span>
      {p.model && <span className="rounded-full bg-white/10 px-2.5 py-1">{p.model}</span>}
      {streams.map((s) => (
        <span key={s.uri} className="rounded-full bg-white/10 px-2.5 py-1">
          {s.label}
        </span>
      ))}
      {p.ptz && (
        <span className="flex items-center gap-1 rounded-full bg-sky-500/20 px-2.5 py-1 text-sky-200">
          <Move className="h-3 w-3" /> Moves (PTZ)
        </span>
      )}
      {p.audio && (
        <span className="flex items-center gap-1 rounded-full bg-white/10 px-2.5 py-1">
          <Volume2 className="h-3 w-3" /> Audio
        </span>
      )}
    </div>
  );
}

/** Add a camera: paste its address (or type the IP and the login), Lumi checks it, then name it. */
function AddCamera({ onAdded, onCancel }: { onAdded: () => void; onCancel?: () => void }) {
  const [address, setAddress] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPw, setShowPw] = useState(false);
  const [typing, setTyping] = useState(false);
  const [name, setName] = useState("");
  const [room, setRoom] = useState("");
  const [busy, setBusy] = useState<"probe" | "save" | null>(null);
  const [probe, setProbe] = useState<Probe | null>(null);
  const [error, setError] = useState<string | null>(null);

  const parsed = useMemo(() => readAddress(address), [address]);
  // The login written in the address fills the fields (and the address keeps only the camera).
  useEffect(() => {
    if (parsed?.user && !username) setUsername(parsed.user);
    if (parsed?.password && !password) setPassword(parsed.password);
  }, [parsed, username, password]);

  const body = () => ({ address: address.trim(), username: username || null, password: password || null });

  const check = async () => {
    setBusy("probe");
    setError(null);
    setProbe(null);
    try {
      const r = await adminApi.post<Probe>("/api/admin/cameras/probe", body());
      if (r.ok) {
        setProbe(r);
        if (!name) setName(r.model?.split(" ").slice(-2).join(" ") || "Camera");
      } else setError(r.error ?? "The camera did not answer");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const save = async () => {
    setBusy("save");
    setError(null);
    try {
      await adminApi.post("/api/admin/cameras", { ...body(), name: name.trim() || null, room: room.trim() || null });
      onAdded();
      setAddress("");
      setUsername("");
      setPassword("");
      setName("");
      setRoom("");
      setProbe(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  return (
    <Group title="Add a camera">
      <div className="space-y-4 p-4">
        <div className="space-y-2">
          <label className="text-sm font-medium" htmlFor="cam-address">
            Camera address
          </label>
          <div className="flex gap-2">
            <Input
              id="cam-address"
              className="flex-1 font-mono text-sm"
              placeholder="onvif://admin:password@192.168.1.64:8000"
              value={showPw || typing ? address : masked(address)}
              onFocus={() => setTyping(true)}
              onBlur={() => setTyping(false)}
              onChange={(e) => {
                setAddress(e.target.value);
                setProbe(null);
                setError(null);
              }}
              onPaste={(e) => {
                e.preventDefault();
                setAddress(e.clipboardData.getData("text").trim());
                setProbe(null);
                setError(null);
              }}
              autoComplete="off"
              spellCheck={false}
            />
            <Button type="button" onClick={check} disabled={!address.trim() || busy !== null}>
              {busy === "probe" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Search className="h-4 w-4" />}
              <span className="ml-2">Find camera</span>
            </Button>
          </div>
          {parsed && (
            <p className="text-xs text-muted-foreground">
              {parsed.protocol.toUpperCase()} · {parsed.host || "no host yet"}
              {parsed.user ? ` · user ${parsed.user}` : ""}
              {parsed.password ? " · password included" : ""}
            </p>
          )}
          <div className="flex flex-wrap gap-2 pt-1">
            {EXAMPLES.map((ex) => (
              <button
                key={ex.label}
                type="button"
                title={ex.hint}
                onClick={() => {
                  setAddress(ex.value.replace(":password", ""));
                  setProbe(null);
                }}
                className="rounded-full border border-white/15 px-3 py-1 text-xs text-white/80 transition hover:bg-white/10"
              >
                {ex.label}
              </button>
            ))}
          </div>
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1.5">
            <label className="text-sm font-medium" htmlFor="cam-user">
              User
            </label>
            <Input id="cam-user" placeholder="admin" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="off" />
          </div>
          <div className="space-y-1.5">
            <label className="text-sm font-medium" htmlFor="cam-pw">
              Password
            </label>
            <div className="relative">
              <Input
                id="cam-pw"
                type={showPw ? "text" : "password"}
                placeholder="The camera's password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete="new-password"
                className="pr-10"
              />
              <button
                type="button"
                onClick={() => setShowPw((v) => !v)}
                aria-label={showPw ? "Hide password" : "Show password"}
                className="absolute right-2 top-1/2 -translate-y-1/2 p-1 text-white/60 hover:text-white"
              >
                {showPw ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>
          </div>
        </div>

        {error && <Notice tone="error">{error}</Notice>}

        {probe?.ok && (
          <div className="space-y-4 rounded-2xl border border-emerald-400/30 bg-emerald-400/5 p-4">
            <div className="flex items-center gap-2 text-sm font-medium text-emerald-200">
              <Check className="h-4 w-4" /> Camera found at {probe.host}
            </div>
            <Facts p={probe} />
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1.5">
                <label className="text-sm font-medium" htmlFor="cam-name">
                  Name
                </label>
                <Input id="cam-name" placeholder="Entrada" value={name} onChange={(e) => setName(e.target.value)} />
              </div>
              <div className="space-y-1.5">
                <label className="text-sm font-medium" htmlFor="cam-room">
                  Room (optional)
                </label>
                <Input id="cam-room" placeholder="Sala" value={room} onChange={(e) => setRoom(e.target.value)} />
              </div>
            </div>
            <p className="text-xs text-muted-foreground">Nova finds it by this name or room: "muéstrame la cámara de la {room.trim() || name.trim() || "sala"}".</p>
            <div className="flex gap-2">
              <Button type="button" onClick={save} disabled={busy !== null || !name.trim()}>
                {busy === "save" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Plus className="h-4 w-4" />}
                <span className="ml-2">Add camera</span>
              </Button>
              {onCancel && (
                <Button type="button" variant="ghost" onClick={onCancel}>
                  Cancel
                </Button>
              )}
            </div>
          </div>
        )}
      </div>
    </Group>
  );
}

function CameraCard({ cam, onChange }: { cam: CameraItem; onChange: () => void }) {
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(cam.name);
  const [room, setRoom] = useState(cam.room);
  const [address, setAddress] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [live, setLive] = useState(false);
  const [tick, setTick] = useState(0);

  // A still picture that refreshes; the live view only while asked for (it costs the camera a stream).
  useEffect(() => {
    if (live) return;
    const id = window.setInterval(() => setTick((t) => t + 1), 10_000);
    return () => clearInterval(id);
  }, [live]);

  const update = async (patch: Record<string, unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await adminApi.put(`/api/admin/cameras/${cam.id}`, patch);
      onChange();
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const src = live
    ? authedUrl(`/api/cameras/${cam.id}/stream.mjpg?quality=low`, "admin")
    : authedUrl(`/api/cameras/${cam.id}/snapshot.jpg?t=${tick}`, "admin");

  return (
    <div className={cn("overflow-hidden rounded-2xl border border-white/10 bg-white/[0.03]", !cam.enabled && "opacity-60")}>
      <button type="button" className="relative block aspect-video w-full bg-black" onClick={() => setLive((v) => !v)} title={live ? "Stop live view" : "Watch live"}>
        {cam.enabled ? (
          <img src={src} alt={cam.name} className="h-full w-full object-contain" />
        ) : (
          <div className="grid h-full place-items-center text-sm text-white/50">Hidden from the displays</div>
        )}
        <span className={cn("absolute left-3 top-3 rounded-full px-2 py-0.5 text-[11px] font-medium", live ? "bg-red-500 text-white" : "bg-black/60 text-white/80")}>
          {live ? "LIVE" : "Tap for live"}
        </span>
      </button>
      <div className="space-y-3 p-4">
        {!editing ? (
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <p className="truncate font-medium">{cam.name}</p>
              <p className="truncate text-xs text-muted-foreground">
                {cam.room ? `${cam.room} · ` : ""}
                {cam.host}
                {cam.username ? ` · ${cam.username}` : ""}
              </p>
            </div>
            <div className="flex shrink-0 items-center gap-1">
              <Switch checked={cam.enabled} onCheckedChange={(v) => void update({ enabled: v })} aria-label="Show on the displays" />
              <Button size="icon" variant="ghost" onClick={() => setEditing(true)} aria-label="Edit">
                <Pencil className="h-4 w-4" />
              </Button>
              <Button
                size="icon"
                variant="ghost"
                aria-label="Delete"
                onClick={async () => {
                  if (!confirm(`Delete the camera ${cam.name}?`)) return;
                  await adminApi.del(`/api/admin/cameras/${cam.id}`);
                  onChange();
                }}
              >
                <Trash2 className="h-4 w-4" />
              </Button>
            </div>
          </div>
        ) : (
          <div className="space-y-3">
            <div className="grid gap-2 sm:grid-cols-2">
              <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Name" aria-label="Name" />
              <Input value={room} onChange={(e) => setRoom(e.target.value)} placeholder="Room" aria-label="Room" />
            </div>
            <Input
              value={address}
              onChange={(e) => setAddress(e.target.value)}
              placeholder="New address (leave empty to keep it)"
              aria-label="New address"
              className="font-mono text-sm"
              autoComplete="off"
            />
            <Input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder={cam.has_password ? "Password saved (type to change)" : "Password"}
              aria-label="Password"
              autoComplete="new-password"
            />
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-muted-foreground">Quality on the display</span>
              {(["auto", "low", "high"] as const).map((q) => (
                <button
                  key={q}
                  type="button"
                  onClick={() => void update({ quality: q })}
                  className={cn("rounded-full px-3 py-1 text-xs", cam.quality === q ? "bg-white text-black" : "bg-white/10 text-white/80")}
                >
                  {q === "auto" ? "Auto" : q === "low" ? "Light" : "Sharp"}
                </button>
              ))}
            </div>
            <div className="flex gap-2">
              <Button
                size="sm"
                disabled={busy || !name.trim()}
                onClick={async () => {
                  const ok = await update({ name: name.trim(), room: room.trim(), address: address.trim() || null, password: password || null });
                  if (ok) {
                    setEditing(false);
                    setAddress("");
                    setPassword("");
                  }
                }}
              >
                {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />}
                <span className="ml-1.5">Save</span>
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
                <X className="h-4 w-4" />
                <span className="ml-1.5">Cancel</span>
              </Button>
            </div>
          </div>
        )}
        <Facts p={cam} />
        <div className="space-y-2.5 rounded-xl bg-white/[0.04] p-3">
          <div className="flex items-center justify-between gap-3">
            <div>
              <p className="flex items-center gap-1.5 text-sm font-medium">
                <BellRing className="h-4 w-4" /> Alerts
              </p>
              <p className="text-xs text-muted-foreground">The server watches this camera and alerts the displays and Telegram.</p>
            </div>
            <Switch checked={!!cam.alerts} onCheckedChange={(v) => void update({ alerts: v })} aria-label="Alerts" />
          </div>
          {cam.alerts && (
            <>
              <div className="flex flex-wrap gap-1.5">
                {ALERT_KINDS.map((k) => {
                  const labels = cam.alert_labels?.length ? cam.alert_labels : ["person"];
                  const on = labels.includes(k.id);
                  return (
                    <button
                      key={k.id}
                      type="button"
                      onClick={() => {
                        const next = on ? labels.filter((x) => x !== k.id) : [...labels, k.id];
                        void update({ alert_labels: next.length ? next : ["person"] });
                      }}
                      className={cn("rounded-full px-3 py-1 text-xs transition", on ? "bg-amber-300 text-black" : "bg-white/10 text-white/75 hover:bg-white/15")}
                    >
                      {k.label}
                    </button>
                  );
                })}
              </div>
              <Button
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  setError(null);
                  try {
                    await adminApi.post(`/api/admin/cameras/${cam.id}/test-alert`);
                  } catch (e) {
                    setError((e as Error).message);
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                <Send className="h-3.5 w-3.5" />
                <span className="ml-1.5">Send a test alert</span>
              </Button>
            </>
          )}
        </div>
        {(error || cam.error) && <Notice tone="error">{error || cam.error}</Notice>}
      </div>
    </div>
  );
}

export function CamerasPage() {
  const [cams, setCams] = useState<CameraItem[] | null>(null);
  const [adding, setAdding] = useState(false);
  const load = useCallback(async () => setCams(await adminApi.get<CameraItem[]>("/api/admin/cameras")), []);
  useEffect(() => {
    void load();
  }, [load]);

  return (
    <Page
      title="Cameras"
      description="IP cameras on your network: ONVIF, RTSP or HTTP. They show on the displays (the camera button) and Nova can open them: «muéstrame la cámara de la entrada»."
      actions={
        cams && cams.length > 0 && !adding ? (
          <Button size="sm" onClick={() => setAdding(true)}>
            <Plus className="h-4 w-4" />
            <span className="ml-1.5">Add camera</span>
          </Button>
        ) : undefined
      }
    >
      {cams === null ? (
        <div className="grid place-items-center py-16 text-muted-foreground">
          <Loader2 className="h-6 w-6 animate-spin" />
        </div>
      ) : (
        <>
          {(adding || cams.length === 0) && (
            <AddCamera
              onAdded={() => {
                setAdding(false);
                void load();
              }}
              onCancel={cams.length ? () => setAdding(false) : undefined}
            />
          )}
          {cams.length === 0 && !adding && (
            <div className="flex items-center gap-3 rounded-2xl border border-dashed border-white/15 p-5 text-sm text-muted-foreground">
              <Cctv className="h-5 w-5 shrink-0" />
              Paste the camera's address above. With ONVIF, Lumi finds the video, the qualities and the movement controls by itself.
            </div>
          )}
          {cams.length > 0 && <GuardGroup />}
          {cams.length > 0 && <DetectionGroup />}
          {cams.length > 0 && <RecentAlerts />}
          {cams.length > 0 && (
            <div className="grid gap-4 md:grid-cols-2">
              {cams.map((c) => (
                <CameraCard key={c.id + c.name + c.room + c.quality + String(c.enabled)} cam={c} onChange={() => void load()} />
              ))}
            </div>
          )}
        </>
      )}
    </Page>
  );
}

/** How sure the detector must be, and how often a camera may alert. */
function DetectionGroup() {
  const { settings, update } = useSettings();
  const c = settings?.cameras;
  if (!c) return null;
  const muted = (c.alerts_muted_until ?? 0) * 1000 > serverNow();
  return (
    <Group
      title="Object detection"
      footer="Detection runs on the server (EfficientDet, 90 kinds of things): live boxes on the displays (the Detection button over a camera), alerts, and Nova can say what a camera sees («¿qué hay en la cámara de la entrada?»)."
    >
      <SliderRow
        label="Certainty"
        hint="higher means fewer false alerts"
        value={Math.round((c.min_score ?? 0.55) * 100)}
        min={35}
        max={90}
        step={5}
        format={(v) => `${v}%`}
        onChange={(v) => update("cameras", { min_score: v / 100 })}
      />
      <SliderRow
        label="Time between alerts"
        hint="per camera"
        value={c.alert_cooldown_s ?? 120}
        min={30}
        max={1800}
        step={30}
        format={(v) => (v < 60 ? `${v} s` : `${Math.round(v / 60)} min`)}
        onChange={(v) => update("cameras", { alert_cooldown_s: v })}
      />
      {muted && (
        <div className="flex items-center justify-between gap-3 px-4 py-3 text-sm">
          <span>Alerts paused until {new Date((c.alerts_muted_until ?? 0) * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span>
          <Button size="sm" variant="outline" onClick={() => update("cameras", { alerts_muted_until: 0 })}>
            Resume now
          </Button>
        </div>
      )}
    </Group>
  );
}

/** Anti-intruder mode: a person on a camera hears every display order them out, in English. */
function GuardGroup() {
  const { settings, update } = useSettings();
  const c = settings?.cameras;
  const [message, setMessage] = useState<string | null>(null);
  if (!c) return null;
  return (
    <Group
      title="Anti-intruder mode"
      footer="While it is on, every camera is watched. When a person appears, all displays say out loud, in English, that they are being watched, to leave right now and that the police are being called. You get the photo on Telegram. Turn it on when nobody is home: anyone at home who walks in front of a camera will hear it too."
    >
      <div className="flex items-center justify-between gap-3 px-4 py-3">
        <div className="flex items-center gap-3">
          <ShieldAlert className={cn("size-5", c.guard ? "text-red-500" : "text-muted-foreground")} />
          <div>
            <div className="text-sm font-medium">{c.guard ? "On: watching for people" : "Off"}</div>
            <div className="text-xs text-muted-foreground">Also from Telegram, or tell Nova «activa el modo anti intrusos»</div>
          </div>
        </div>
        <Switch checked={!!c.guard} onCheckedChange={(v) => update("cameras", { guard: v })} aria-label="Anti-intruder mode" />
      </div>
      <div className="flex items-center justify-between gap-3 px-4 py-3">
        <div>
          <div className="text-sm font-medium">Police lights</div>
          <div className="text-xs text-muted-foreground">The house lights flash red and blue for about 40 seconds, then go back to how they were</div>
        </div>
        <Switch checked={c.guard_lights ?? true} onCheckedChange={(v) => update("cameras", { guard_lights: v })} aria-label="Police lights" />
      </div>
      <SliderRow
        label="Warn again every"
        hint="while the person stays"
        value={c.guard_repeat_s ?? 20}
        min={10}
        max={120}
        step={5}
        format={(v) => `${v} s`}
        onChange={(v) => update("cameras", { guard_repeat_s: v })}
      />
      <div className="space-y-2 px-4 py-3">
        <div className="text-sm font-medium">What it says</div>
        <Input
          value={message ?? c.guard_message ?? ""}
          placeholder="Hey! What are you doing here? I can see you. Get out of here right now. I'm calling the police."
          onChange={(e) => setMessage(e.target.value)}
          onBlur={() => {
            if (message !== null) void update("cameras", { guard_message: message.trim() });
            setMessage(null);
          }}
        />
        <div className="text-xs text-muted-foreground">Leave it empty to use Lumi's own warnings, which change each time.</div>
      </div>
    </Group>
  );
}

interface AlertItem {
  id: string;
  camera: string;
  labels: string[];
  score: number;
  at: number;
}

function RecentAlerts() {
  const [items, setItems] = useState<AlertItem[]>([]);
  useEffect(() => {
    const load = () => adminApi.get<AlertItem[]>("/api/camera-alerts").then(setItems).catch(() => undefined);
    void load();
    const id = window.setInterval(load, 15_000);
    return () => clearInterval(id);
  }, []);
  if (!items.length) return null;
  return (
    <Group title="Latest alerts">
      <div className="flex gap-3 overflow-x-auto p-4">
        {items.slice(0, 12).map((a) => (
          <a
            key={a.id}
            href={authedUrl(`/api/camera-alerts/${a.id}.jpg`, "admin")}
            target="_blank"
            rel="noreferrer"
            className="w-44 shrink-0 overflow-hidden rounded-xl border border-white/10 bg-black/30"
          >
            <img src={authedUrl(`/api/camera-alerts/${a.id}.jpg`, "admin")} alt="" className="aspect-video w-full object-cover" />
            <div className="p-2 text-xs">
              <p className="flex items-center gap-1 font-medium capitalize">
                <ScanSearch className="h-3 w-3" /> {a.labels.join(", ")}
              </p>
              <p className="text-muted-foreground">
                {a.camera} · {new Date(a.at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
              </p>
            </div>
          </a>
        ))}
      </div>
    </Group>
  );
}
