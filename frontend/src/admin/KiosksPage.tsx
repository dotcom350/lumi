import { Check, Download, Loader2, Lock, LockOpen, PackageCheck, Power, RefreshCw, RotateCcw, ShieldAlert, Tablet, Trash2, Unplug } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { adminApi } from "@/lib/api";
import type { Device, Kiosk, KioskSettings } from "@/lib/types";

import { Group, Notice, Page, Row, StatusDot } from "./common";

interface ApkVersion {
  versionCode: number;
  versionName: string;
}

const selectClass = "h-11 w-full rounded-xl border bg-secondary/60 px-3 text-sm";

export function KiosksPage() {
  const [kiosks, setKiosks] = useState<Kiosk[] | null>(null);
  const [settings, setSettings] = useState<KioskSettings | null>(null);
  const [devices, setDevices] = useState<Device[]>([]);
  const [apk, setApk] = useState<ApkVersion | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const r = await adminApi.get<{ kiosks: Kiosk[]; settings: KioskSettings }>("/api/admin/kiosks");
      setKiosks(r.kiosks);
      setSettings(r.settings);
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    load();
    adminApi.get<Device[]>("/api/admin/devices").then(setDevices).catch(() => undefined);
    fetch("/APP/version.json", { cache: "no-store" })
      .then((r) => (r.ok ? r.json() : null))
      .then(setApk)
      .catch(() => undefined);
    const id = window.setInterval(load, 5000);
    return () => clearInterval(id);
  }, [load]);

  const saveSettings = async (patch: Partial<KioskSettings> & { unlock_pin?: string }) => {
    try {
      setSettings(await adminApi.put<KioskSettings>("/api/admin/kiosks/settings", patch));
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const pending = kiosks?.filter((k) => !k.approved) ?? [];
  const approved = kiosks?.filter((k) => k.approved) ?? [];

  return (
    <Page
      title="Kiosks"
      description="Android tablets running the Lumi kiosk app. They find this server on the network, enroll and lock themselves to the display."
      actions={
        <Button variant="secondary" asChild>
          <a href="/APP" target="_blank" rel="noreferrer">
            <Download /> Get the app
          </a>
        </Button>
      }
    >
      {error && <Notice tone="error">{error}</Notice>}
      {!kiosks && !error && <Loader2 className="mx-auto h-6 w-6 animate-spin text-muted-foreground" />}

      {kiosks?.length === 0 && (
        <Notice>
          No tablets yet. Open <a className="underline" href="/APP">/APP</a> on the tablet, install the app and open it: it appears here within a few seconds.
        </Notice>
      )}

      {pending.length > 0 && (
        <Group title="Waiting for approval" footer="A tablet locks itself as soon as it connects, but only shows the display once you approve it and choose a device.">
          {pending.map((k) => (
            <PendingRow key={k.id} kiosk={k} devices={devices} defaultDevice={settings?.default_device_id ?? null} onChange={load} />
          ))}
        </Group>
      )}

      {approved.map((k) => (
        <KioskCard key={k.id} kiosk={k} devices={devices} apk={apk} onChange={load} />
      ))}

      {settings && (
        <Group title="Enrollment" footer="The kiosk PIN unlocks a tablet from the device itself (tap the top-left corner 7 times), also without connection. The admin password works too while the server is reachable.">
          <div className="flex items-center justify-between gap-4 px-4 py-3">
            <div>
              <p className="text-[15px]">Approve new tablets automatically</p>
              <p className="mt-0.5 text-xs text-muted-foreground">Any tablet on your network running the app gets the default device. Leave off unless the network is trusted.</p>
            </div>
            <Switch checked={settings.auto_approve} onCheckedChange={(v) => saveSettings({ auto_approve: v })} aria-label="Approve automatically" />
          </div>
          <div className="flex items-center justify-between gap-4 px-4 py-3">
            <div>
              <p className="text-[15px]">Lock tablets when they connect</p>
              <p className="mt-0.5 text-xs text-muted-foreground">New tablets start locked to the display.</p>
            </div>
            <Switch checked={settings.lock_on_enroll} onCheckedChange={(v) => saveSettings({ lock_on_enroll: v })} aria-label="Lock on enroll" />
          </div>
          <Row label="Default device" hint="Shown by auto-approved tablets and preselected when approving.">
            <select className={selectClass} value={settings.default_device_id ?? ""} onChange={(e) => saveSettings({ default_device_id: e.target.value || null })} aria-label="Default device">
              <option value="">First device</option>
              {devices.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name}
                </option>
              ))}
            </select>
          </Row>
          <PinRow isSet={settings.unlock_pin_set} onSave={(pin) => saveSettings({ unlock_pin: pin })} />
        </Group>
      )}
    </Page>
  );
}

function PinRow({ isSet, onSave }: { isSet: boolean; onSave: (pin: string) => Promise<void> }) {
  const [pin, setPin] = useState("");
  const [saved, setSaved] = useState(false);
  return (
    <Row label="Kiosk PIN" hint={isSet ? "Set. Enter a new one to change it." : "Not set: only the admin password unlocks, and only online."}>
      <form
        className="flex gap-2"
        onSubmit={async (e) => {
          e.preventDefault();
          await onSave(pin);
          setPin("");
          setSaved(true);
          window.setTimeout(() => setSaved(false), 1500);
        }}
      >
        <Input inputMode="numeric" autoComplete="off" placeholder="4–12 digits" value={pin} onChange={(e) => setPin(e.target.value.replace(/\D/g, "").slice(0, 12))} aria-label="Kiosk PIN" />
        <Button type="submit" variant="secondary" disabled={pin.length > 0 && pin.length < 4}>
          {saved ? <Check /> : pin ? "Save" : isSet ? "Clear" : "Save"}
        </Button>
      </form>
    </Row>
  );
}

/** Applied live while dragging (throttled), so the tablet dims under your finger. */
function BrightnessRow({ value, onChange }: { value: number | null; onChange: (v: number | null) => Promise<void> }) {
  const [live, setLive] = useState<number | null>(null);
  const last = useRef(0);
  const timer = useRef<number>();
  const shown = live ?? value;
  const send = (v: number) => {
    window.clearTimeout(timer.current);
    const wait = 300 - (Date.now() - last.current);
    if (wait <= 0) {
      last.current = Date.now();
      onChange(v);
    } else {
      timer.current = window.setTimeout(() => send(v), wait);
    }
  };
  return (
    <Row label="Screen brightness" hint={shown != null ? `${shown}%` : "Tablet setting (automatic)"}>
      <div className="flex items-center gap-3">
        <Slider
          value={[value ?? 100]}
          min={1}
          max={100}
          onValueChange={([v]) => {
            setLive(v);
            send(v);
          }}
          onValueCommit={async ([v]) => {
            window.clearTimeout(timer.current);
            last.current = Date.now();
            await onChange(v);
            setLive(null);
          }}
          aria-label="Brightness"
        />
        <Button size="sm" variant={value == null ? "secondary" : "ghost"} disabled={value == null} onClick={() => onChange(null)}>
          Auto
        </Button>
      </div>
    </Row>
  );
}

function describe(k: Kiosk) {
  const s = k.status;
  return [s.model ?? k.info.model, s.android ? `Android ${s.android}` : null, s.ip ?? k.info.ip, s.app_version ? `app ${s.app_version}` : null].filter(Boolean).join(" · ");
}

function PendingRow({ kiosk, devices, defaultDevice, onChange }: { kiosk: Kiosk; devices: Device[]; defaultDevice: string | null; onChange: () => void }) {
  const [device, setDevice] = useState(kiosk.device_id ?? defaultDevice ?? devices[0]?.id ?? "");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!device && devices[0]) setDevice(defaultDevice ?? devices[0].id);
  }, [devices, defaultDevice, device]);
  return (
    <div className="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="flex min-w-0 items-center gap-3">
        <Tablet className="h-8 w-8 shrink-0 text-muted-foreground" />
        <div className="min-w-0">
          <p className="font-semibold">
            {kiosk.name} <span className="font-mono text-xs text-muted-foreground">{kiosk.id}</span>
          </p>
          <p className="truncate text-xs text-muted-foreground">{describe(kiosk)}</p>
          <StatusDot ok={kiosk.online} label={kiosk.online ? "Connected" : "Offline"} />
        </div>
      </div>
      <div className="flex shrink-0 gap-2">
        <select className={`${selectClass} sm:w-48`} value={device} onChange={(e) => setDevice(e.target.value)} aria-label="Device to show">
          {devices.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name}
            </option>
          ))}
        </select>
        <Button
          disabled={!device || busy}
          onClick={async () => {
            setBusy(true);
            await adminApi.patch(`/api/admin/kiosks/${kiosk.id}`, { approved: true, device_id: device }).catch(() => undefined);
            setBusy(false);
            onChange();
          }}
        >
          {busy ? <Loader2 className="animate-spin" /> : <Check />} Approve
        </Button>
        <Button
          variant="ghost"
          size="icon"
          className="text-destructive"
          aria-label="Reject"
          onClick={async () => {
            if (!confirm(`Remove ${kiosk.name}? If the app is still running it will ask again.`)) return;
            await adminApi.del(`/api/admin/kiosks/${kiosk.id}`);
            onChange();
          }}
        >
          <Trash2 />
        </Button>
      </div>
    </div>
  );
}

function KioskCard({ kiosk, devices, apk, onChange }: { kiosk: Kiosk; devices: Device[]; apk: ApkVersion | null; onChange: () => void }) {
  const [name, setName] = useState(kiosk.name);
  const [message, setMessage] = useState<string | null>(null);
  const s = kiosk.status;

  const patch = async (body: Record<string, unknown>) => {
    try {
      await adminApi.patch(`/api/admin/kiosks/${kiosk.id}`, body);
      onChange();
    } catch (e) {
      setMessage((e as Error).message);
    }
  };
  const command = async (type: string, done: string) => {
    try {
      await adminApi.post(`/api/admin/kiosks/${kiosk.id}/command`, { type });
      setMessage(done);
    } catch (e) {
      setMessage((e as Error).message);
    }
  };

  const outdated = apk && s.app_version_code != null && s.app_version_code < apk.versionCode;
  const lockLabel = s.locked == null ? "Unknown" : s.locked ? (s.lock_mode === "pinned" ? "Locked (screen pinning)" : "Locked") : "Unlocked";
  const pendingLock = s.locked != null && s.locked !== kiosk.locked;

  return (
    <Group title={`${kiosk.device_name ?? "No device"} · ${kiosk.id}`} footer={message ?? s.error ?? undefined}>
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
        <div className="flex min-w-0 items-center gap-3">
          <Tablet className="h-8 w-8 shrink-0 text-muted-foreground" />
          <div className="min-w-0">
            <p className="font-semibold">{kiosk.name}</p>
            <p className="truncate text-xs text-muted-foreground">{describe(kiosk)}</p>
            <div className="flex flex-wrap gap-3">
              <StatusDot ok={kiosk.online} label={kiosk.online ? "Connected" : kiosk.last_seen ? `Last seen ${new Date(kiosk.last_seen * 1000).toLocaleString()}` : "Offline"} />
              <StatusDot ok={s.locked ?? null} label={pendingLock ? `${lockLabel} → ${kiosk.locked ? "locking" : "unlocking"}…` : lockLabel} />
              {s.battery != null && <span className="text-sm text-muted-foreground">{s.battery}%{s.charging ? " (charging)" : ""}</span>}
            </div>
          </div>
        </div>
        <Button variant={kiosk.locked ? "secondary" : "default"} onClick={() => patch({ locked: !kiosk.locked })}>
          {kiosk.locked ? <LockOpen /> : <Lock />} {kiosk.locked ? "Unlock" : "Lock"}
        </Button>
      </div>

      {s.device_owner === false && (
        <div className="px-4 py-3">
          <Notice tone="warn">
            <ShieldAlert className="mr-1 inline h-4 w-4" /> Not device owner: Android only offers screen pinning, which asks for confirmation on the tablet and can be left with Back + Recents. For a full lock, run once over USB:{" "}
            <code className="rounded bg-black/30 px-1.5 py-0.5 text-xs">adb shell dpm set-device-owner com.lumi.kiosk/.AdminReceiver</code>
          </Notice>
        </div>
      )}

      {s.device_owner === false && s.default_home === false && (
        <div className="px-4 py-3">
          <Notice tone="warn">
            Lumi is not the tablet's home app, so after a restart it opens the normal launcher. Unlock the tablet and restart the app: it asks to become the home app (choose Lumi and “Always”).
          </Notice>
        </div>
      )}

      <Row label="Name">
        <Input value={name} onChange={(e) => setName(e.target.value)} onBlur={() => name.trim() && name !== kiosk.name && patch({ name: name.trim() })} aria-label="Kiosk name" />
      </Row>
      <Row label="Shows device" hint="The display of this device: its room, playback and microphone.">
        <select className={selectClass} value={kiosk.device_id ?? ""} onChange={(e) => patch({ device_id: e.target.value || null })} aria-label="Device">
          <option value="">None (waiting screen)</option>
          {devices.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name}
            </option>
          ))}
        </select>
      </Row>
      <BrightnessRow value={kiosk.brightness} onChange={(v) => patch({ brightness: v })} />

      <div className="flex flex-wrap gap-2 px-4 py-3">
        <Button size="sm" variant="secondary" onClick={() => command("reload", "Reloading the display…")}>
          <RefreshCw /> Reload
        </Button>
        <Button size="sm" variant="secondary" onClick={() => command("restart_app", "Restarting the app…")}>
          <RotateCcw /> Restart app
        </Button>
        {apk && (
          <Button
            size="sm"
            variant={outdated ? "default" : "secondary"}
            onClick={() => command("update", s.device_owner ? `Installing ${apk.versionName}…` : `Downloading ${apk.versionName}: confirm the install on the tablet (unlock it first).`)}
          >
            <PackageCheck /> {outdated ? `Update to ${apk.versionName}` : "Reinstall app"}
          </Button>
        )}
        <Button size="sm" variant="ghost" onClick={() => patch({ approved: false })}>
          <Unplug /> Revoke
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => {
            if (confirm(`Release ${kiosk.name}? It unlocks, stops being device owner and can be uninstalled.`)) command("release", "Released. Delete it here once the app is uninstalled.");
          }}
        >
          <Power /> Release
        </Button>
        <Button
          size="sm"
          variant="ghost"
          className="text-destructive"
          onClick={async () => {
            if (!confirm(`Delete ${kiosk.name}? If the app is still running it enrolls again and waits for approval.`)) return;
            await adminApi.del(`/api/admin/kiosks/${kiosk.id}`);
            onChange();
          }}
        >
          <Trash2 /> Delete
        </Button>
      </div>
    </Group>
  );
}
