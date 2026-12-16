import { Download, Loader2, Power, RefreshCw, Upload } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { adminApi, tokens } from "@/lib/api";
import { cn } from "@/lib/utils";

import { Group, Notice, Page, Row, StatusDot } from "./common";

interface Health {
  version: string;
  uptime_s: number;
  services: { name: string; ok: boolean; latency_ms?: number; error?: string; detail?: unknown }[];
  devices: { id: string; name: string; agent_online: boolean; displays: number; last_seen: number | null }[];
}
interface LogRecord {
  ts: number;
  level: string;
  logger: string;
  message: string;
}

export function SystemPage() {
  const [health, setHealth] = useState<Health | null>(null);
  const [logs, setLogs] = useState<LogRecord[]>([]);
  const [level, setLevel] = useState("INFO");
  const [message, setMessage] = useState<{ tone: "info" | "error"; text: string } | null>(null);
  const [pw, setPw] = useState({ current: "", next: "" });

  const load = useCallback(() => {
    adminApi.get<Health>("/api/admin/health").then(setHealth).catch((e) => setMessage({ tone: "error", text: e.message }));
    adminApi.get<LogRecord[]>(`/api/admin/logs?level=${level}&limit=300`).then(setLogs).catch(() => undefined);
  }, [level]);
  useEffect(() => {
    load();
    const id = window.setInterval(load, 15_000);
    return () => clearInterval(id);
  }, [load]);

  const backup = async () => {
    const blob = await adminApi.get<Blob>("/api/admin/backup");
    const url = URL.createObjectURL(blob instanceof Blob ? blob : new Blob([JSON.stringify(blob, null, 2)], { type: "application/json" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `lumi-backup-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const restore = async (file: File) => {
    const form = new FormData();
    form.append("file", file);
    try {
      const r = await adminApi.post<{ devices: number; secrets: number; secrets_skipped: number }>("/api/admin/restore", form);
      setMessage({ tone: "info", text: `Restored settings and ${r.devices} devices. ${r.secrets} credentials restored${r.secrets_skipped ? `, ${r.secrets_skipped} skipped (made with a different secret key)` : ""}.` });
      load();
    } catch (e) {
      setMessage({ tone: "error", text: (e as Error).message });
    }
  };

  const uptime = health ? `${Math.floor(health.uptime_s / 86400)}d ${Math.floor((health.uptime_s % 86400) / 3600)}h ${Math.floor((health.uptime_s % 3600) / 60)}m` : "";

  return (
    <Page title="System" description="Service health, logs, backups and security." actions={<Button variant="secondary" size="sm" onClick={load}><RefreshCw /> Refresh</Button>}>
      {message && <Notice tone={message.tone}>{message.text}</Notice>}

      <Group title="Services" footer={health ? `Lumi ${health.version} · up ${uptime}` : undefined}>
        {!health && <Loader2 className="m-4 h-5 w-5 animate-spin text-muted-foreground" />}
        {health?.services.map((s) => (
          <Row key={s.name} label={s.name} hint={s.ok ? `${s.latency_ms} ms` : s.error}>
            <StatusDot ok={s.ok} label={s.ok ? "Healthy" : "Unavailable"} />
          </Row>
        ))}
        {health?.devices.map((d) => (
          <Row key={d.id} label={`Device · ${d.name}`} hint={d.last_seen ? `Last seen ${new Date(d.last_seen * 1000).toLocaleString()}` : "Never connected"}>
            <StatusDot ok={d.agent_online || d.displays > 0} label={d.agent_online ? "Agent online" : d.displays ? "Display only" : "Offline"} />
          </Row>
        ))}
      </Group>

      <Group title="Maintenance" footer="Updates: pull new images and recreate the stack (docker compose pull && docker compose up -d) or redeploy in Dokploy. Your data lives in volumes and is kept.">
        <Row label="Backup configuration" hint="Settings, devices and encrypted credentials">
          <Button size="sm" variant="secondary" onClick={backup}>
            <Download /> Download
          </Button>
        </Row>
        <Row label="Restore configuration">
          <label className="inline-flex h-9 cursor-pointer items-center gap-2 rounded-full bg-secondary px-4 text-xs font-medium hover:bg-secondary/80">
            <Upload className="h-4 w-4" /> Choose file
            <input type="file" accept="application/json" className="sr-only" onChange={(e) => e.target.files?.[0] && restore(e.target.files[0])} />
          </label>
        </Row>
        <Row label="Restart backend" hint="The container restart policy brings it back within seconds.">
          <Button
            size="sm"
            variant="outline"
            onClick={async () => {
              if (!confirm("Restart the backend now?")) return;
              await adminApi.post("/api/admin/restart");
              setMessage({ tone: "info", text: "Restarting… this page reconnects automatically." });
              setTimeout(load, 6000);
            }}
          >
            <Power /> Restart
          </Button>
        </Row>
      </Group>

      <Group title="Admin password">
        <form
          className="flex flex-col gap-2 p-4 sm:flex-row"
          onSubmit={async (e) => {
            e.preventDefault();
            try {
              await adminApi.post("/api/admin/password", { current: pw.current, new: pw.next });
              tokens.setAdmin(null);
              location.reload();
            } catch (err) {
              setMessage({ tone: "error", text: (err as Error).message });
            }
          }}
        >
          <Input type="password" autoComplete="current-password" placeholder="Current password" value={pw.current} onChange={(e) => setPw({ ...pw, current: e.target.value })} aria-label="Current password" />
          <Input type="password" autoComplete="new-password" minLength={8} placeholder="New password (8+ characters)" value={pw.next} onChange={(e) => setPw({ ...pw, next: e.target.value })} aria-label="New password" />
          <Button type="submit" disabled={!pw.current || pw.next.length < 8}>
            Change
          </Button>
        </form>
      </Group>

      <Group title="Logs">
        <div className="flex gap-2 px-4 py-3">
          {["DEBUG", "INFO", "WARNING", "ERROR"].map((l) => (
            <Button key={l} size="sm" variant={level === l ? "default" : "secondary"} onClick={() => setLevel(l)}>
              {l}
            </Button>
          ))}
        </div>
        <pre className="max-h-[28rem] overflow-auto bg-black/40 p-4 font-mono text-xs leading-relaxed">
          {logs.length === 0 && <span className="text-muted-foreground">No log entries.</span>}
          {logs
            .slice()
            .reverse()
            .map((r, i) => (
              <div key={i} className={cn(r.level === "ERROR" && "text-[#ff6961]", r.level === "WARNING" && "text-[#ffb340]")}>
                <span className="text-muted-foreground">{new Date(r.ts * 1000).toLocaleTimeString()}</span> {r.level.padEnd(7)} {r.logger}: {r.message}
              </div>
            ))}
        </pre>
      </Group>
    </Page>
  );
}
