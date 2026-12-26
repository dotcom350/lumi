import { Check, Copy, ExternalLink, KeyRound, Link2, Loader2, MessageCircle, Send, Trash2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { adminApi } from "@/lib/api";
import type { Device } from "@/lib/types";
import { cn } from "@/lib/utils";

import { Group, Notice, Page, Row, SelectRow, ToggleRow, useSettings } from "./common";

interface Status {
  has_token: boolean;
  bot: { username: string; name: string } | null;
  error: string;
  running: boolean;
  enabled: boolean;
  chats: { id: number; name: string }[];
  device_id: string;
  alerts: boolean;
  language: "es" | "en";
}

function Step({ n, done, title, children }: { n: number; done: boolean; title: string; children: React.ReactNode }) {
  return (
    <div className="flex gap-4 p-4">
      <span className={cn("grid h-8 w-8 shrink-0 place-items-center rounded-full text-sm font-semibold", done ? "bg-emerald-500 text-white" : "bg-white/10 text-white/80")}>
        {done ? <Check className="h-4 w-4" /> : n}
      </span>
      <div className="min-w-0 flex-1 space-y-3">
        <p className="font-medium">{title}</p>
        {children}
      </div>
    </div>
  );
}

export function TelegramPage() {
  const { settings, update } = useSettings();
  const [status, setStatus] = useState<Status | null>(null);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [link, setLink] = useState<{ code: string; expires: number; bot: string } | null>(null);
  const [devices, setDevices] = useState<Device[]>([]);
  const [copied, setCopied] = useState(false);
  const [tested, setTested] = useState<number | null>(null);

  const load = useCallback(async () => setStatus(await adminApi.get<Status>("/api/admin/telegram")), []);
  useEffect(() => {
    void load();
    adminApi.get<Device[]>("/api/admin/devices").then(setDevices).catch(() => undefined);
  }, [load]);

  // While a link code is waiting, look for the chat that uses it.
  useEffect(() => {
    if (!link) return;
    const before = status?.chats.length ?? 0;
    const id = window.setInterval(async () => {
      const s = await adminApi.get<Status>("/api/admin/telegram");
      setStatus(s);
      if (s.chats.length > before) setLink(null);
      if (Date.now() > link.expires) setLink(null);
    }, 2500);
    return () => clearInterval(id);
  }, [link, status?.chats.length]);

  const run = async (what: string, fn: () => Promise<unknown>) => {
    setBusy(what);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const bot = status?.bot;
  const tg = settings?.telegram;
  const linked = (status?.chats.length ?? 0) > 0;

  return (
    <Page
      title="Telegram"
      description="Your own Telegram bot: camera alerts with a photo, and the house from your phone (cameras, lights, music, and anything you would say to Nova)."
    >
      {!status ? (
        <div className="grid place-items-center py-16 text-muted-foreground">
          <Loader2 className="h-6 w-6 animate-spin" />
        </div>
      ) : (
        <>
          <Group title="Set up">
            <Step n={1} done={!!bot} title="Create the bot and paste its token">
              {bot ? (
                <div className="flex flex-wrap items-center gap-3 text-sm">
                  <span className="flex items-center gap-2 rounded-full bg-emerald-500/15 px-3 py-1 text-emerald-200">
                    <Check className="h-4 w-4" /> {bot.name} · @{bot.username}
                  </span>
                  <a href={`https://t.me/${bot.username}`} target="_blank" rel="noreferrer" className="flex items-center gap-1 text-sky-300 hover:underline">
                    Open in Telegram <ExternalLink className="h-3.5 w-3.5" />
                  </a>
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => void run("remove", async () => setStatus(await adminApi.put<Status>("/api/admin/telegram/token", { value: "" })))}
                  >
                    Remove token
                  </Button>
                </div>
              ) : (
                <>
                  <ol className="list-decimal space-y-1 pl-5 text-sm text-muted-foreground">
                    <li>
                      In Telegram, open{" "}
                      <a href="https://t.me/BotFather" target="_blank" rel="noreferrer" className="text-sky-300 hover:underline">
                        @BotFather
                      </a>{" "}
                      and send <code className="rounded bg-white/10 px-1">/newbot</code>.
                    </li>
                    <li>Choose its name (for example «Lumi Casa») and a username ending in «bot».</li>
                    <li>BotFather answers with a token like 123456789:AA…: paste it here.</li>
                  </ol>
                  <form
                    className="flex gap-2"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void run("token", async () => {
                        setStatus(await adminApi.put<Status>("/api/admin/telegram/token", { value: token.trim() }));
                        setToken("");
                      });
                    }}
                  >
                    <div className="relative flex-1">
                      <KeyRound className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-white/40" />
                      <Input
                        type="password"
                        value={token}
                        onChange={(e) => setToken(e.target.value)}
                        placeholder="Bot token"
                        className="pl-9 font-mono"
                        autoComplete="off"
                      />
                    </div>
                    <Button type="submit" disabled={!token.trim() || busy !== null}>
                      {busy === "token" ? <Loader2 className="h-4 w-4 animate-spin" /> : "Save"}
                    </Button>
                  </form>
                  <p className="text-xs text-muted-foreground">The token is checked with Telegram and stored encrypted.</p>
                </>
              )}
              {status.error && <Notice tone="error">Telegram: {status.error}</Notice>}
            </Step>

            <Step n={2} done={linked} title="Link your chat">
              {!bot ? (
                <p className="text-sm text-muted-foreground">First save the bot's token.</p>
              ) : link ? (
                <div className="space-y-3">
                  <p className="text-sm text-muted-foreground">
                    Open{" "}
                    <a href={`https://t.me/${link.bot}?start=${link.code}`} target="_blank" rel="noreferrer" className="text-sky-300 hover:underline">
                      @{link.bot}
                    </a>{" "}
                    and press Start, or send it this code:
                  </p>
                  <div className="flex items-center gap-3">
                    <span className="rounded-2xl bg-white/10 px-5 py-3 font-mono text-3xl tracking-[0.3em]">{link.code}</span>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        void navigator.clipboard?.writeText(link.code);
                        setCopied(true);
                        setTimeout(() => setCopied(false), 1500);
                      }}
                    >
                      {copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
                    </Button>
                  </div>
                  <p className="flex items-center gap-2 text-xs text-muted-foreground">
                    <Loader2 className="h-3.5 w-3.5 animate-spin" /> Waiting for the message (the code lasts 10 minutes)
                  </p>
                </div>
              ) : (
                <Button
                  variant={linked ? "outline" : "default"}
                  disabled={busy !== null}
                  onClick={() =>
                    void run("link", async () => {
                      const r = await adminApi.post<{ code: string; expires_in: number; bot: { username: string } }>("/api/admin/telegram/link");
                      setLink({ code: r.code, expires: Date.now() + r.expires_in * 1000, bot: r.bot.username });
                    })
                  }
                >
                  <Link2 className="h-4 w-4" />
                  <span className="ml-2">{linked ? "Link another chat" : "Link a chat"}</span>
                </Button>
              )}
              {linked && (
                <div className="divide-y divide-white/5 rounded-xl border border-white/10">
                  {status.chats.map((c) => (
                    <div key={c.id} className="flex items-center justify-between gap-3 px-3 py-2 text-sm">
                      <span className="flex items-center gap-2">
                        <MessageCircle className="h-4 w-4 text-sky-300" /> {c.name}
                      </span>
                      <Button
                        size="icon"
                        variant="ghost"
                        aria-label={`Unlink ${c.name}`}
                        onClick={() => void run("unlink", async () => setStatus(await adminApi.del<Status>(`/api/admin/telegram/chats/${c.id}`)))}
                      >
                        <Trash2 className="h-4 w-4" />
                      </Button>
                    </div>
                  ))}
                </div>
              )}
            </Step>

            <Step n={3} done={tested !== null && tested > 0} title="Try it">
              <div className="flex flex-wrap items-center gap-3">
                <Button
                  variant="outline"
                  disabled={!linked || busy !== null}
                  onClick={() => void run("test", async () => setTested((await adminApi.post<{ sent: number }>("/api/admin/telegram/test")).sent))}
                >
                  {busy === "test" ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
                  <span className="ml-2">Send a test message</span>
                </Button>
                {tested !== null && <span className="text-sm text-muted-foreground">Sent to {tested} chat{tested === 1 ? "" : "s"}.</span>}
              </div>
              <p className="text-xs text-muted-foreground">
                In the chat: /menu opens the control panel. Writing anything else talks to Nova («enciende las luces», «¿qué hay en la cámara?»).
              </p>
            </Step>
          </Group>

          {error && <Notice tone="error">{error}</Notice>}

          {tg && bot && (
            <Group title="Options">
              <ToggleRow label="Bot on" hint="Off: the bot neither answers nor sends alerts." checked={tg.enabled} onChange={(v) => update("telegram", { enabled: v })} />
              <ToggleRow label="Camera alerts" hint="Photo alerts from the cameras with alerts on (Admin > Cameras)." checked={tg.alerts} onChange={(v) => update("telegram", { alerts: v })} />
              <SelectRow
                label="Who answers"
                hint="What you write to the bot (anything that is not a button) goes to this AI, with all of Nova's abilities."
                value={tg.ai ?? "gpt"}
                options={[
                  { value: "gpt", label: "GPT (your ChatGPT account), else Nova's model" },
                  { value: "nova", label: "Nova's usual model" },
                ]}
                onChange={(v) => update("telegram", { ai: v })}
              />
              <SelectRow
                label="Language"
                value={tg.language}
                options={[
                  { value: "es", label: "Español" },
                  { value: "en", label: "English" },
                ]}
                onChange={(v) => update("telegram", { language: v })}
              />
              <Row label="Display it controls" hint="What you ask from Telegram happens here unless you name another display. Music commands go to the display that is playing.">
                <select
                  className="h-9 rounded-md border border-input bg-transparent px-3 text-sm"
                  value={tg.device_id}
                  onChange={(e) => update("telegram", { device_id: e.target.value })}
                >
                  <option value="">Automatic (a connected one; music goes to the one playing)</option>
                  {devices.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.name}
                    </option>
                  ))}
                </select>
              </Row>
            </Group>
          )}
        </>
      )}
    </Page>
  );
}
