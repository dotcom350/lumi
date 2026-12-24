import { Bluetooth, Copy, KeyRound, Loader2, MonitorSmartphone, Plus, Power, QrCode, RefreshCw, Speaker, Trash2, Mic } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { adminApi } from "@/lib/api";
import type { Device, DeviceConfig } from "@/lib/types";

import { Group, Notice, Page, Row, StatusDot } from "./common";

export function DevicesPage() {
  const [devices, setDevices] = useState<Device[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [secret, setSecret] = useState<{ title: string; value: string; note: string } | null>(null);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [room, setRoom] = useState("");

  const load = useCallback(() => adminApi.get<Device[]>("/api/admin/devices").then(setDevices).catch((e) => setError(e.message)), []);
  useEffect(() => {
    load();
    const id = window.setInterval(load, 10_000);
    return () => clearInterval(id);
  }, [load]);

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    const res = await adminApi.post<{ device: Device; agent_token: string }>("/api/admin/devices", { name, room });
    setCreating(false);
    setName("");
    setRoom("");
    setSecret({ title: "Agent token", value: res.agent_token, note: "Set this as LUMI_DEVICE_TOKEN on the device agent. It is shown only once." });
    load();
  };

  return (
    <Page
      title="Devices"
      description="Smart displays and speakers connected to this server."
      actions={
        <Button onClick={() => setCreating(true)}>
          <Plus /> Add device
        </Button>
      }
    >
      {error && <Notice tone="error">{error}</Notice>}
      {!devices && <Loader2 className="mx-auto h-6 w-6 animate-spin text-muted-foreground" />}
      {devices?.map((d) => <DeviceCard key={d.id} device={d} onChange={load} onSecret={setSecret} />)}

      <Dialog open={creating} onOpenChange={setCreating}>
        <DialogContent>
          <DialogTitle>New device</DialogTitle>
          <DialogDescription>Each device has its own room, volume, microphone and playback.</DialogDescription>
          <form onSubmit={create} className="space-y-3">
            <Input required value={name} onChange={(e) => setName(e.target.value)} placeholder="Kitchen Display" aria-label="Device name" />
            <Input value={room} onChange={(e) => setRoom(e.target.value)} placeholder="Kitchen" aria-label="Room" />
            <Button type="submit" className="w-full" disabled={!name.trim()}>
              Create
            </Button>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog open={!!secret} onOpenChange={(o) => !o && setSecret(null)}>
        <DialogContent>
          <DialogTitle>{secret?.title}</DialogTitle>
          <DialogDescription>{secret?.note}</DialogDescription>
          <div className="flex gap-2">
            <code className="flex-1 break-all rounded-xl bg-secondary p-3 text-center font-mono text-lg">{secret?.value}</code>
            <Button variant="secondary" size="icon" aria-label="Copy" onClick={() => navigator.clipboard?.writeText(secret?.value ?? "")}>
              <Copy />
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </Page>
  );
}

function DeviceCard({ device, onChange, onSecret }: { device: Device; onChange: () => void; onSecret: (s: { title: string; value: string; note: string }) => void }) {
  const [name, setName] = useState(device.name);
  const [room, setRoom] = useState(device.room);
  const [busy, setBusy] = useState<string | null>(null);
  const [result, setResult] = useState<string | null>(null);
  const [audio, setAudio] = useState<{ inputs: { name: string; default: boolean }[]; outputs: { name: string; default: boolean }[] } | null>(null);
  const [bt, setBt] = useState<{ mac: string; name: string; paired: boolean; connected: boolean }[] | null>(null);

  const patch = async (body: { name?: string; room?: string; config?: DeviceConfig }) => {
    await adminApi.patch(`/api/admin/devices/${device.id}`, body);
    onChange();
  };
  const setConfig = (c: Partial<DeviceConfig>) => patch({ config: { ...device.config, ...c } });

  const agent = async <T,>(method: string, params: Record<string, unknown> = {}): Promise<T | null> => {
    setBusy(method);
    setResult(null);
    try {
      const res = await adminApi.post<{ result: T }>(`/api/admin/devices/${device.id}/agent`, { method, params });
      return res.result;
    } catch (e) {
      setResult((e as Error).message);
      return null;
    } finally {
      setBusy(null);
    }
  };

  const spin = (m: string) => (busy === m ? <Loader2 className="animate-spin" /> : null);

  return (
    <Group
      title={`${device.room || "No room"} · ${device.id}`}
      footer={result ?? undefined}
    >
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
        <div className="flex items-center gap-3">
          <MonitorSmartphone className="h-8 w-8 text-muted-foreground" />
          <div>
            <p className="font-semibold">{device.name}</p>
            <div className="flex flex-wrap gap-3">
              <StatusDot ok={device.agent_online} label={device.agent_online ? "Agent online" : "Agent offline"} />
              <StatusDot ok={device.displays > 0} label={`${device.displays} display${device.displays === 1 ? "" : "s"}`} />
            </div>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="secondary"
            onClick={async () => {
              const r = await adminApi.post<{ code: string }>(`/api/admin/devices/${device.id}/pairing-code`);
              onSecret({ title: "Display pairing code", value: r.code, note: "Open Lumi on the display and enter this code. Valid for 10 minutes, single use." });
            }}
          >
            <QrCode /> Pair display
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onClick={async () => {
              if (!confirm("Issue a new agent token? The current agent and paired displays will be disconnected.")) return;
              const r = await adminApi.post<{ agent_token: string }>(`/api/admin/devices/${device.id}/rotate-token`);
              onSecret({ title: "New agent token", value: r.agent_token, note: "Update LUMI_DEVICE_TOKEN on the agent and re-pair displays." });
              onChange();
            }}
          >
            <KeyRound /> New token
          </Button>
          <Button
            size="sm"
            variant="ghost"
            className="text-destructive"
            onClick={async () => {
              if (!confirm(`Delete ${device.name}?`)) return;
              await adminApi.del(`/api/admin/devices/${device.id}`);
              onChange();
            }}
          >
            <Trash2 /> Delete
          </Button>
        </div>
      </div>
      <Row label="Name">
        <Input value={name} onChange={(e) => setName(e.target.value)} onBlur={() => name !== device.name && name.trim() && patch({ name })} />
      </Row>
      <Row label="Room" hint="Used for voice commands like “play music in the kitchen”.">
        <Input value={room} onChange={(e) => setRoom(e.target.value)} onBlur={() => room !== device.room && patch({ room })} />
      </Row>
      <div className="flex items-center justify-between gap-4 px-4 py-3">
        <div>
          <p className="text-[15px]">Microphone</p>
          <p className="text-xs text-muted-foreground">When off, the agent closes the microphone completely.</p>
        </div>
        <Switch checked={device.config.mic_enabled} onCheckedChange={(v) => setConfig({ mic_enabled: v })} aria-label="Microphone enabled" />
      </div>
      <div className="flex items-center justify-between gap-4 px-4 py-3">
        <div>
          <p className="text-[15px]">Hand gestures</p>
          <p className="text-xs text-muted-foreground">
            Uses the display's front camera, on the device only (no video leaves it). One finger up: cursor · rest it 1 s on something: tap (on sliders and lists it holds on to drag) · pinch: tap · pinch and move: scroll or drag the timeline ·
            two fingers: scroll · open hand held still (time below): play/pause, swipe: next/previous · both hands open: pause all · thumb up/down: volume · fist held: back ·
            index and little finger held: night mode · wave: talk to the assistant.
          </p>
        </div>
        <Switch checked={!!device.config.gestures} onCheckedChange={(v) => setConfig({ gestures: v })} aria-label="Hand gestures" />
      </div>
      {device.config.gestures && (
        <Row label="Pause / play hold" hint={`Open hand held still ${((device.config.gesture_hold_ms ?? 2000) / 1000).toFixed(1)} s (both hands: pause all)`}>
          <Slider
            value={[device.config.gesture_hold_ms ?? 2000]}
            min={1000}
            max={4000}
            step={500}
            onValueCommit={([v]) => setConfig({ gesture_hold_ms: v })}
            aria-label="Pause / play hold"
          />
        </Row>
      )}

      {device.agent_online && (
        <>
          <Row label="Output volume" hint={`${device.config.volume}% (system volume on the device)`}>
            <Slider
              value={[device.config.volume]}
              min={0}
              max={100}
              onValueCommit={async ([v]) => {
                await agent("system.volume", { value: v });
                setConfig({ volume: v });
              }}
              aria-label="Device volume"
            />
          </Row>
          {device.capabilities.backlight && (
            <Row label="Screen brightness" hint={device.config.brightness != null ? `${device.config.brightness}%` : "Unchanged"}>
              <Slider
                value={[device.config.brightness ?? 100]}
                min={5}
                max={100}
                onValueCommit={async ([v]) => {
                  await agent("system.brightness", { value: v });
                  setConfig({ brightness: v });
                }}
                aria-label="Brightness"
              />
            </Row>
          )}
          <Row label="Audio devices" hint={audio ? undefined : "Load the device's inputs and outputs"} stack={!!audio}>
            {!audio ? (
              <Button size="sm" variant="secondary" onClick={async () => setAudio(await agent("audio.devices"))}>
                {spin("audio.devices") ?? <RefreshCw />} Load
              </Button>
            ) : (
              <div className="grid gap-2 sm:grid-cols-2">
                <select
                  className="h-11 rounded-xl border bg-secondary/60 px-3 text-sm"
                  value={device.config.input_device ?? ""}
                  aria-label="Input device"
                  onChange={async (e) => {
                    await agent("audio.set_devices", { input: e.target.value || null, output: device.config.output_device });
                    setConfig({ input_device: e.target.value || null });
                  }}
                >
                  <option value="">Default input</option>
                  {audio.inputs.map((i) => <option key={i.name}>{i.name}</option>)}
                </select>
                <select
                  className="h-11 rounded-xl border bg-secondary/60 px-3 text-sm"
                  value={device.config.output_device ?? ""}
                  aria-label="Output device"
                  onChange={async (e) => {
                    await agent("audio.set_devices", { input: device.config.input_device, output: e.target.value || null });
                    setConfig({ output_device: e.target.value || null });
                  }}
                >
                  <option value="">Default output</option>
                  {audio.outputs.map((o) => <option key={o.name}>{o.name}</option>)}
                </select>
              </div>
            )}
          </Row>
          <div className="flex flex-wrap gap-2 px-4 py-3">
            <Button size="sm" variant="secondary" onClick={async () => (await agent("audio.test_speaker")) && setResult("Played a test tone on the device speaker.")}>
              {spin("audio.test_speaker") ?? <Speaker />} Test speaker
            </Button>
            <Button
              size="sm"
              variant="secondary"
              onClick={async () => {
                const r = await agent<{ peak: number; average: number }>("audio.test_mic", { seconds: 3 });
                if (r) setResult(`Microphone level: peak ${Math.round(r.peak * 100)}%, average ${Math.round(r.average * 100)}%. ${r.peak < 0.2 ? "Very quiet: check the input device and gain." : "Looks good."}`);
              }}
            >
              {spin("audio.test_mic") ?? <Mic />} Test microphone (3s)
            </Button>
            {device.capabilities.bluetooth && (
              <Button size="sm" variant="secondary" onClick={async () => setBt(await agent("bluetooth.scan", { seconds: 8 }))}>
                {spin("bluetooth.scan") ?? <Bluetooth />} Scan Bluetooth
              </Button>
            )}
            <Button size="sm" variant="ghost" onClick={async () => (await agent("system.restart")) && setResult("Agent restarting…")}>
              {spin("system.restart") ?? <Power />} Restart agent
            </Button>
          </div>
          {bt && (
            <ul className="divide-y">
              {bt.length === 0 && <li className="px-4 py-3 text-sm text-muted-foreground">No Bluetooth devices found.</li>}
              {bt.map((b) => (
                <li key={b.mac} className="flex items-center justify-between gap-2 px-4 py-2.5 text-sm">
                  <span>
                    {b.name} <span className="text-muted-foreground">{b.mac}</span>
                  </span>
                  <span className="flex gap-1">
                    {!b.paired && <Button size="sm" variant="secondary" onClick={async () => (await agent("bluetooth.pair", { mac: b.mac })) && setBt(await agent("bluetooth.list"))}>Pair</Button>}
                    {b.paired && (
                      <Button size="sm" variant="secondary" onClick={async () => (await agent(b.connected ? "bluetooth.disconnect" : "bluetooth.connect", { mac: b.mac })) && setBt(await agent("bluetooth.list"))}>
                        {b.connected ? "Disconnect" : "Connect"}
                      </Button>
                    )}
                    {b.paired && <Button size="sm" variant="ghost" onClick={async () => (await agent("bluetooth.remove", { mac: b.mac })) && setBt(await agent("bluetooth.list"))}>Forget</Button>}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
      {!device.agent_online && (
        <div className="px-4 py-3">
          <Notice>Audio, Bluetooth, brightness and voice need the device agent running on this device. See docs/DEVICES.md.</Notice>
        </div>
      )}
    </Group>
  );
}
