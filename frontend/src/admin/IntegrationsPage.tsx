import { Check, ExternalLink, Loader2, Play, RefreshCw, Search, Square, Unlink, X } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue } from "@/components/ui/select";
import { adminApi, authedUrl } from "@/lib/api";

import { Group, Notice, Page, Row, SelectRow, SliderRow, StatusDot, useSettings } from "./common";

interface IntegrationStatus {
  codex: { connected: boolean; pending?: boolean; email?: string; plan?: string; error?: string; has_key?: boolean };
  spotify: { configured: boolean; linked: boolean; engine: boolean; redirect_uri: string; account?: { name: string; product: string }; error?: string; engines: Record<string, { status: string; connected: boolean; user?: string; error?: string } | null> };
  elevenlabs: { has_key: boolean; provider: string };
  fishaudio: { has_key: boolean; models: string[] };
  omniroute: { has_key: boolean; url: string; model: string; llm: string };
  ollama: { url: string; model: string; has_key: boolean };
  meta: { has_key: boolean; llm: string; stt: string; model: string; models: string[] };
  nvidia: { has_key: boolean; model: string; recommended: string; asr_model: string; tts_voices?: { en: string; es: string } };
  openrouter: { has_key: boolean; stt_model: string; chat_model: string; voices: string[] };
  gemini: { has_key: boolean; keys?: number; model: string; recommended: string; tts_model: string; tts_models: string[] };
  chatgpt: { connected: boolean; email?: string; name?: string; plan_usage?: boolean; usage_url?: string; model: string; reasoning: string; redirect_uri: string };
  stt: string;
  local_music: { available: boolean; root: string; scanning: boolean; last_scan: number | null; tracks: number };
  youtube: { mode: string };
  lights?: { url: string; has_key: boolean; health: { status?: string; strip?: string; error?: string } | null };
}

export function IntegrationsPage() {
  const { settings, update } = useSettings();
  const [status, setStatus] = useState<IntegrationStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const refresh = () => adminApi.get<IntegrationStatus>("/api/admin/integrations").then(setStatus).catch((e) => setError(e.message));
  useEffect(() => {
    refresh();
  }, []);
  if (!settings) return null;
  return (
    <Page title="Integrations" description="Music, video, voice and AI services." actions={<Button variant="secondary" size="sm" onClick={refresh}><RefreshCw /> Refresh</Button>}>
      {error && <Notice tone="error">{error}</Notice>}

      <Group
        title="Spotify"
        footer={
          <>
            Playback uses Spotify Connect through librespot on each device and <b>requires Spotify Premium</b>. To connect, open the Spotify app on a phone or computer on the same network and pick the device under “Connect to a device”. No password is ever entered here. Search, your playlists and the queue
            use the Spotify Web API with your own developer app (set <code>LUMI_SPOTIFY_CLIENT_ID</code>, and register this redirect URI: <code>{status?.spotify.redirect_uri}</code>).
          </>
        }
      >
        <SelectRow label="Default music provider" value={settings.media.default_music_provider} options={[{ value: "spotify", label: "Spotify" }, { value: "youtube", label: "YouTube" }, { value: "local", label: "Local library" }, { value: "radio", label: "Internet radio" }]} onChange={(x) => update("media", { default_music_provider: x })} />
        {status &&
          Object.entries(status.spotify.engines).map(([id, eng]) => (
            <Row key={id} label={`Connect receiver · ${id}`} hint={eng?.error ?? (eng?.user ? `Signed in as ${eng.user}` : "Select this device in the Spotify app to sign in")}>
              <div className="flex items-center justify-end gap-3">
                <StatusDot ok={eng ? eng.connected : null} label={eng ? eng.status : "agent offline"} />
                {eng?.connected && (
                  <Button size="sm" variant="ghost" onClick={() => adminApi.post(`/api/admin/devices/${id}/agent`, { method: "spotify.logout" }).then(refresh)}>
                    Sign out
                  </Button>
                )}
              </div>
            </Row>
          ))}
        <Row
          label="Web API account"
          hint={
            status?.spotify.account
              ? `${status.spotify.account.name} · ${status.spotify.account.product}${status.spotify.engine && !status.spotify.linked ? " · via Connect session" : ""}`
              : status?.spotify.engine
                ? "Connected through your Spotify Connect session (no API key)"
                : status?.spotify.configured
                  ? "Not linked"
                  : "Using your Spotify Connect session — sign in a device above, or set LUMI_SPOTIFY_CLIENT_ID"
          }
        >
          {status?.spotify.linked ? (
            <Button variant="outline" size="sm" onClick={() => adminApi.del("/api/admin/integrations/spotify").then(refresh)}>
              <Unlink /> Unlink
            </Button>
          ) : (
            <Button size="sm" disabled={!status?.spotify.configured} onClick={async () => window.open((await adminApi.get<{ url: string }>("/api/admin/integrations/spotify/authorize")).url, "_blank", "noopener")}>
              <ExternalLink /> Link account
            </Button>
          )}
        </Row>
        {status?.spotify.account && status.spotify.account.product !== "premium" && (
          <div className="px-4 py-3">
            <Notice tone="warn">This account isn't Premium. Spotify Connect playback won't work. Search still will.</Notice>
          </div>
        )}
      </Group>

      <AssistantGroup status={status} />

      <CodexGroup status={status} onChange={refresh} />
      <ChatGPTGroup status={status} onChange={refresh} />

      <NvidiaGroup status={status} onChange={refresh} />

      <OpenRouterGroup status={status} onChange={refresh} />

      <GeminiGroup status={status} onChange={refresh} />

      <OmniRouteGroup status={status} onChange={refresh} />

      <MetaGroup status={status} onChange={refresh} />

      <LightsGroup status={status} url={settings.lights?.url ?? ""} onUrl={(url) => update("lights", { url })} onChange={refresh} />

      <VoiceGroup status={status} onChange={refresh} />

      <Group title="Ollama" footer="An API key is only needed when Ollama is behind an authenticating reverse proxy. It's stored encrypted.">
        <Row label="Endpoint" hint={`${status?.ollama.url ?? ""} · ${status?.ollama.model ?? ""}`}>
          <SecretInput placeholder={status?.ollama.has_key ? "Key saved (enter to replace)" : "Optional API key"} onSave={(val) => adminApi.put("/api/admin/integrations/ollama/key", { value: val }).then(refresh)} />
        </Row>
      </Group>

      <Group title="YouTube" footer="Embedded uses the official YouTube player in the display. Native uses mpv + yt-dlp on the device for full-quality playback without the browser. It falls back to embedded when the device has no mpv.">
        <SelectRow label="Playback" value={settings.media.youtube_mode} options={[{ value: "embed", label: "Official embedded player (switches to direct when blocked)" }, { value: "direct", label: "Direct from this server (works on local addresses)" }, { value: "native", label: "Native (mpv + yt-dlp)" }]} onChange={(x) => update("media", { youtube_mode: x })} />
      </Group>

      <Group title="Local music" footer="Mount your music folder into the backend container at /music (read-only).">
        <Row label="Library" hint={status?.local_music.available ? `${status.local_music.tracks} tracks in ${status.local_music.root}` : `${status?.local_music.root ?? "/music"} is not mounted`}>
          <Button size="sm" variant="secondary" disabled={!status?.local_music.available || status.local_music.scanning} onClick={() => adminApi.post("/api/admin/local/rescan").then(() => setTimeout(refresh, 1500))}>
            {status?.local_music.scanning ? <Loader2 className="animate-spin" /> : <RefreshCw />} Rescan
          </Button>
        </Row>
      </Group>

      <Group title="Internet radio">
        <Row label="Directory" hint="Station search uses the community radio-browser.info directory. Only HTTPS streams are listed so they play on secure displays.">
          <StatusDot ok label="Enabled" />
        </Row>
      </Group>
    </Page>
  );
}

function SecretInput({ placeholder, onSave }: { placeholder: string; onSave: (v: string) => Promise<unknown> }) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <form
      className="flex flex-col gap-1"
      onSubmit={async (e) => {
        e.preventDefault();
        setBusy(true);
        setError(null);
        try {
          await onSave(value);
          setValue("");
        } catch (err) {
          setError((err as Error).message);
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="flex gap-2">
        <Input type="password" autoComplete="off" value={value} onChange={(e) => setValue(e.target.value)} placeholder={placeholder} aria-label={placeholder} />
        <Button type="submit" size="sm" variant="secondary" disabled={busy} className="h-11">
          {busy ? <Loader2 className="animate-spin" /> : "Save"}
        </Button>
      </div>
      {error && <span className="text-xs text-destructive">{error}</span>}
    </form>
  );
}

const openAIOptions = [
  { value: "codex", label: "ChatGPT (Codex)" },
  { value: "openai", label: "OpenAI API" },
  { value: "auto", label: "Auto (Codex → OpenAI API)" },
] as const;

function CodexGroup({ status, onChange }: { status: IntegrationStatus | null; onChange: () => void }) {
  const { settings, update } = useSettings();
  const [url, setUrl] = useState("");
  const [error, setError] = useState("");
  const c = status?.codex;
  const path = "/api/admin/integrations/codex";
  useEffect(() => {
    if (!url && !c?.pending) return;
    const id = window.setInterval(async () => {
      try {
        const result = await adminApi.get<IntegrationStatus["codex"]>(path);
        if (!result.pending) {
          window.clearInterval(id);
          setUrl("");
          onChange();
        }
      } catch (e) {
        window.clearInterval(id);
        setError((e as Error).message);
      }
    }, 1500);
    return () => window.clearInterval(id);
  }, [url, c?.pending, onChange]);

  async function toggle() {
    setError("");
    if (c?.connected || c?.pending || url) {
      try {
        await adminApi.del(path);
        setUrl("");
        onChange();
      } catch (e) { setError((e as Error).message); }
      return;
    }
    const tab = window.open("about:blank", "_blank");
    if (tab) tab.opener = null;
    try {
      const result = await adminApi.post<{ authorize_url: string }>(path + "/login");
      setUrl(result.authorize_url);
      if (tab) tab.location.href = result.authorize_url;
    } catch (e) {
      tab?.close();
      setError((e as Error).message);
    }
  }

  return (
    <Group title="ChatGPT (Codex) / OpenAI API" footer="Elige el proveedor de chat y voz en Assistant. Auto usa la sesión de Codex y, si no hay sesión, la API de pago.">
      <Row label={c?.connected ? [c.email, c.plan].filter(Boolean).join(" · ") || "ChatGPT" : "Cuenta de ChatGPT"}
           hint={error || (!url && c?.error) || "Abre el navegador en el servidor de Lumi. El enlace caduca en 5 minutos."}>
        <Button onClick={toggle}>{c?.connected ? "Cerrar sesión" : url || c?.pending ? "Cancelar" : "Iniciar sesión con ChatGPT"}</Button>
      </Row>
      {url && <a href={url} target="_blank" rel="noreferrer">Abrir ChatGPT en otra pestaña</a>}
      {settings && <Row label="Modelo de chat">
        <Input value={settings.voice.openai_model} onChange={(e) => update("voice", { openai_model: e.target.value })} />
      </Row>}
      <Row label="OpenAI API key">
        <SecretInput placeholder={c?.has_key ? "Clave guardada" : "Opcional"} onSave={(value) => adminApi.put("/api/admin/integrations/openai/key", { value }).then(onChange)} />
      </Row>
    </Group>
  );
}

const BRAIN_LABEL: Record<string, string> = { codex: "ChatGPT Codex", auto: "OpenAI auto", openai: "OpenAI", chatgpt: "ChatGPT", meta: "Meta Muse", omniroute: "OmniRoute", nvidia: "NVIDIA", openrouter: "OpenRouter", gemini: "Gemini", ollama: "Ollama" };
const STT_LABEL: Record<string, string> = { codex: "ChatGPT Codex", auto: "OpenAI auto", openai: "OpenAI", nvidia: "NVIDIA Whisper", openrouter: "OpenRouter Whisper", gemini: "Gemini", meta: "Meta Muse Voice", whisper: "Whisper (your server)" };

function brainLabel(provider: string) {
  return BRAIN_LABEL[provider] ?? "Ollama";
}

function AssistantGroup({ status }: { status: IntegrationStatus | null }) {
  const { settings, update } = useSettings();
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<string | null>(null);
  const [hearing, setHearing] = useState<string | null>(null);
  const [heard, setHeard] = useState<string | null>(null);
  if (!settings) return null;
  const v = settings.voice;
  const keyFor: Record<string, boolean | undefined> = { meta: status?.meta.has_key, nvidia: status?.nvidia.has_key, gemini: status?.gemini.has_key, chatgpt: status?.chatgpt.connected };
  const fallback = openAIOptions.some(o => o.value === v.llm_provider) ? undefined :
    v.llm_provider === "omniroute" && !(v.omniroute_url && status?.omniroute.has_key)
      ? "OmniRoute needs its server URL and API key (below). Until then Ollama answers."
      : v.llm_provider === "chatgpt" && status && !status.chatgpt.connected
        ? "ChatGPT is selected but nobody is signed in yet (Continue with ChatGPT, below). Until then the other cloud brains answer."
      : v.llm_provider !== "ollama" && v.llm_provider !== "omniroute" && status && !keyFor[v.llm_provider]
        ? `${brainLabel(v.llm_provider)} is selected but its API key isn't saved yet (below), so Ollama answers for now.`
        : undefined;
  const sttFallback = !openAIOptions.some(o => o.value === v.stt_provider) && v.stt_provider !== "whisper" && status && !keyFor[v.stt_provider] ? `${STT_LABEL[v.stt_provider]} has no API key yet (below), so Whisper on your server listens for now.` : undefined;

  const test = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      const res = await adminApi.post<{ provider: string; model: string; reply: string; latency_ms: number }>("/api/admin/integrations/ai/test", { language: settings.general.language });
      setTestResult(`${brainLabel(res.provider)} · ${res.model} · ${(res.latency_ms / 1000).toFixed(1)} s: “${res.reply}”`);
    } catch (e) {
      setTestResult((e as Error).message);
    } finally {
      setTesting(false);
    }
  };

  const testHearing = async (lang: "en" | "es") => {
    setHearing(lang);
    setHeard(null);
    try {
      const res = await adminApi.post<{ provider: string; text: string; latency_ms: number }>("/api/admin/integrations/stt/test", { language: lang });
      setHeard(`${STT_LABEL[res.provider] ?? res.provider} · ${(res.latency_ms / 1000).toFixed(1)} s: “${res.text}”`);
    } catch (e) {
      setHeard((e as Error).message);
    } finally {
      setHearing(null);
    }
  };

  return (
    <Group
      title="Assistant"
      footer="The brain understands what you ask and decides what to do (play music, set timers, answer questions). Speech recognition turns your voice into text first. If the selected cloud service fails, Lumi tries the other cloud services that have a key, then the ones on your server (Ollama, Whisper)."
    >
      <SelectRow
        label="Assistant brain"
        hint={fallback}
        value={v.llm_provider}
        options={[
          ...openAIOptions,
          { value: "chatgpt", label: "ChatGPT (your plan)" },
          { value: "nvidia", label: "NVIDIA (fastest, about 1 s)" },
          { value: "omniroute", label: "OmniRoute (your gateway, Claude first)" },
          { value: "gemini", label: "Google Gemini" },
          { value: "meta", label: "Meta Muse (cloud)" },
          { value: "ollama", label: "Ollama (your server)" },
        ]}
        onChange={(x) => update("voice", { llm_provider: x })}
      />
      <Row label="Test the brain" hint={testResult ?? "Asks the selected model for a short greeting"}>
        <Button size="sm" variant="secondary" onClick={test} disabled={testing}>
          {testing ? <Loader2 className="animate-spin" /> : <Play />} Test
        </Button>
      </Row>
      <SelectRow
        label="Speech recognition"
        hint={sttFallback ?? "NVIDIA runs Whisper large-v3 in the cloud in about half a second. Whisper on this server takes several seconds."}
        value={v.stt_provider}
        options={[
          ...openAIOptions,
          { value: "nvidia", label: "NVIDIA Whisper large-v3 (fastest)" },
          { value: "gemini", label: "Google Gemini" },
          { value: "meta", label: "Meta Muse Voice" },
          { value: "whisper", label: "Whisper (your server, offline)" },
        ]}
        onChange={(x) => update("voice", { stt_provider: x })}
      />
      <Row label="Test speech recognition" hint={heard ?? "Speaks a sample sentence and times how long it takes to understand it"}>
        <div className="flex gap-2">
          {(["es", "en"] as const).map((lang) => (
            <Button key={lang} size="sm" variant="secondary" onClick={() => testHearing(lang)} disabled={!!hearing}>
              {hearing === lang ? <Loader2 className="animate-spin" /> : <Play />} {LANG_NAME[lang]}
            </Button>
          ))}
        </div>
      </Row>
    </Group>
  );
}

/**
 * Sign in with ChatGPT: the brain runs on the user's own ChatGPT plan (Go, Plus, Pro, Business).
 * OpenAI only allows a 127.0.0.1 callback, which lands on the admin's computer, so the admin
 * pastes the address the browser ends on and the server finishes the sign-in.
 */
function ChatGPTGroup({ status, onChange }: { status: IntegrationStatus | null; onChange: () => void }) {
  const { settings, update } = useSettings();
  const [link, setLink] = useState<string | null>(null);
  const [pasted, setPasted] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [welcome, setWelcome] = useState(false);
  const [models, setModels] = useState<{ list: { id: string; name: string }[]; recommended: string } | null>(null);
  const c = status?.chatgpt;
  const connected = !!c?.connected;

  useEffect(() => {
    if (!connected) return setModels(null);
    adminApi
      .get<{ models: { id: string; name: string }[]; recommended: string }>("/api/admin/integrations/chatgpt/models")
      .then((res) => setModels({ list: res.models, recommended: res.recommended }))
      .catch((e) => setError((e as Error).message));
  }, [connected]);

  const start = async () => {
    setError(null);
    // Open the tab inside the click (popup blockers), then point it at the sign-in page.
    const tab = window.open("", "_blank");
    try {
      const res = await adminApi.post<{ authorize_url: string }>("/api/admin/integrations/chatgpt/login");
      setLink(res.authorize_url);
      if (tab) tab.location.href = res.authorize_url;
    } catch (e) {
      tab?.close();
      setError((e as Error).message);
    }
  };

  const finish = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await adminApi.post<{ models: { id: string; name: string }[]; recommended: string; warning?: string }>("/api/admin/integrations/chatgpt/callback", { url: pasted.trim() });
      setModels({ list: res.models, recommended: res.recommended });
      setLink(null);
      setPasted("");
      setWelcome(true);
      if (res.warning) setError(res.warning);
      if (settings && settings.voice.llm_provider !== "chatgpt") update("voice", { llm_provider: "chatgpt" });
      onChange();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const signOut = async () => {
    setBusy(true);
    try {
      await adminApi.del("/api/admin/integrations/chatgpt");
      setWelcome(false);
      onChange();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (!settings) return null;
  const v = settings.voice;
  const usage = c?.usage_url ?? "https://chatgpt.com/settings/usage";
  const list = models?.list ?? [];
  if (v.chatgpt_model && !list.some((m) => m.id === v.chatgpt_model)) list.push({ id: v.chatgpt_model, name: v.chatgpt_model });

  return (
    <Group
      title="ChatGPT"
      footer={
        <>
          Uses your own ChatGPT plan (Go, Plus, Pro or Business) through OpenAI's Sign in with ChatGPT, with no API key. Requests count toward your plan's usage limits, shared with ChatGPT and Codex. OpenAI doesn't offer speech recognition on this connection, so listening stays on the engine chosen above. What you ask is sent to OpenAI when ChatGPT is the brain.
        </>
      }
    >
      {welcome && (
        <div className="px-4 pt-3">
          <Notice>
            <strong>You're using your ChatGPT plan.</strong> Lumi's requests use your plan's included usage. You can set a weekly limit for Lumi or disconnect it in ChatGPT.{" "}
            <a className="underline" href={usage} target="_blank" rel="noreferrer">
              Manage usage
            </a>
          </Notice>
        </div>
      )}
      {connected ? (
        <>
          <Row
            label="Account"
            hint={
              <>
                {c?.email || c?.name || "Signed in"} · Using ChatGPT plan ·{" "}
                <a className="underline" href={usage} target="_blank" rel="noreferrer">
                  Manage usage
                </a>
              </>
            }
          >
            <Button size="sm" variant="secondary" onClick={signOut} disabled={busy}>
              <Unlink /> Sign out
            </Button>
          </Row>
          <Row label="Model" hint={error ?? (models ? `Recommended for voice: ${models.recommended || "first listed"}` : "Loading your plan's models…")}>
            <Select value={v.chatgpt_model || AUTO} onValueChange={(x) => update("voice", { chatgpt_model: x === AUTO ? "" : x })}>
              <SelectTrigger aria-label="ChatGPT model">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={AUTO}>Fastest ({models?.recommended || "automatic"})</SelectItem>
                {list.map((m) => (
                  <SelectItem key={m.id} value={m.id}>
                    {m.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Row>
          <SelectRow
            label="Thinking effort"
            hint="Less thinking answers faster; voice commands rarely need more than low."
            value={v.chatgpt_reasoning}
            options={[
              { value: "none", label: "None (fastest, if the model allows it)" },
              { value: "minimal", label: "Minimal" },
              { value: "low", label: "Low (recommended)" },
              { value: "medium", label: "Medium" },
            ]}
            onChange={(x) => update("voice", { chatgpt_reasoning: x })}
          />
        </>
      ) : (
        <>
          <Row label="Account" hint={error && !link ? error : "Not signed in"}>
            <Button size="sm" onClick={start}>
              <ExternalLink /> Continue with ChatGPT
            </Button>
          </Row>
          {link && (
            <Row
              label="Finish signing in"
              stack
              hint={
                <>
                  1. Sign in and approve Lumi in the tab that opened (
                  <a className="underline" href={link} target="_blank" rel="noreferrer">
                    open it again
                  </a>
                  ). 2. It ends on a page that doesn't load, at <code>127.0.0.1:1455</code>. That's expected: copy the whole address from the address bar and paste it here.
                </>
              }
            >
              <form
                className="flex gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  if (pasted.trim()) void finish();
                }}
              >
                <Input value={pasted} onChange={(e) => setPasted(e.target.value)} placeholder="http://127.0.0.1:1455/auth/callback?code=…" aria-label="Address after approving" />
                <Button type="submit" disabled={busy || !pasted.trim()}>
                  {busy ? <Loader2 className="animate-spin" /> : <Check />} Connect
                </Button>
              </form>
              {error && <p className="text-sm text-destructive">{error}</p>}
            </Row>
          )}
        </>
      )}
    </Group>
  );
}

function NvidiaGroup({ status, onChange }: { status: IntegrationStatus | null; onChange: () => void }) {
  const { settings, update } = useSettings();
  const [models, setModels] = useState<{ list: string[]; measured: string[]; recommended: string } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [warning, setWarning] = useState<string | null>(null);
  const hasKey = !!status?.nvidia.has_key;

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await adminApi.get<{ models: string[]; measured: string[]; recommended: string }>("/api/admin/integrations/nvidia/models");
      setModels({ list: res.models, measured: res.measured, recommended: res.recommended });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (hasKey) load();
  }, [hasKey]);

  if (!settings) return null;
  const v = settings.voice;
  const measured = models?.measured ?? [];
  const list = [...new Set([...(models?.list ?? []), ...(v.nvidia_model ? [v.nvidia_model] : [])])];
  const others = list.filter((m) => !measured.includes(m));

  return (
    <Group
      title="NVIDIA"
      footer={
        <>
          Models hosted by NVIDIA at <code>build.nvidia.com</code>, called directly with your key (Get API Key, it starts with <code>nvapi-</code>). The key is checked and stored encrypted. NVIDIA does the speech recognition (Whisper large-v3) and can be the brain. When it is used, your voice clips and what you ask are sent to NVIDIA.
        </>
      }
    >
      <Row label="API key" hint={warning ?? (hasKey ? "Key saved and verified" : "Not configured")}>
        <SecretInput
          placeholder={hasKey ? "Enter to replace" : "nvapi-…"}
          onSave={async (val) => {
            const res = await adminApi.put<{ warning?: string | null }>("/api/admin/integrations/nvidia/key", { value: val });
            setWarning(res.warning ?? null);
            onChange();
          }}
        />
      </Row>
      <Row label="Brain model" hint={error ?? (models ? `Recommended: ${models.recommended}` : hasKey ? "Loading models…" : "Save the key to list the models")}>
        <div className="flex gap-2">
          <Select value={v.nvidia_model || AUTO} onValueChange={(x) => update("voice", { nvidia_model: x === AUTO ? "" : x })} disabled={!hasKey}>
            <SelectTrigger aria-label="NVIDIA model">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={AUTO}>Fastest ({models?.recommended ?? status?.nvidia.recommended ?? "automatic"})</SelectItem>
              {measured.length > 0 && (
                <SelectGroup>
                  <SelectLabel>Fast, tested with Lumi</SelectLabel>
                  {measured.map((m) => (
                    <SelectItem key={m} value={m}>
                      {m}
                    </SelectItem>
                  ))}
                </SelectGroup>
              )}
              {others.length > 0 && (
                <SelectGroup>
                  <SelectLabel>Other models</SelectLabel>
                  {others.map((m) => (
                    <SelectItem key={m} value={m}>
                      {m}
                    </SelectItem>
                  ))}
                </SelectGroup>
              )}
            </SelectContent>
          </Select>
          <Button size="sm" variant="ghost" className="h-11" onClick={load} disabled={loading || !hasKey} aria-label="Reload models">
            {loading ? <Loader2 className="animate-spin" /> : <RefreshCw />}
          </Button>
        </div>
      </Row>
    </Group>
  );
}

interface OpenRouterBalance {
  has_key: boolean;
  free_tier?: boolean;
  limit_remaining?: number | null;
  usage?: number | null;
  error?: string;
}

function OpenRouterGroup({ status, onChange }: { status: IntegrationStatus | null; onChange: () => void }) {
  const [balance, setBalance] = useState<OpenRouterBalance | null>(null);
  const hasKey = !!status?.openrouter?.has_key;
  const o = status?.openrouter;

  useEffect(() => {
    if (!hasKey) return setBalance(null);
    adminApi
      .get<OpenRouterBalance>("/api/admin/integrations/openrouter/status")
      .then(setBalance)
      .catch((e) => setBalance({ has_key: true, error: (e as Error).message }));
  }, [hasKey]);

  const account = balance?.error
    ? balance.error
    : balance?.free_tier
      ? "Free account: the brain and the backup voice work; speech recognition needs credits (at least $0.50)"
      : balance
        ? "Account with credits: speech recognition, brain and voice"
        : hasKey
          ? "Checking the account…"
          : "Not configured";

  return (
    <Group
      title="OpenRouter (backup for NVIDIA)"
      footer={
        <>
          When the NVIDIA key is missing or rejected, Lumi uses the same models through <code>openrouter.ai</code> with this key (it starts with <code>sk-or-</code>): Whisper large-v3 for speech recognition and NVIDIA's Nemotron as a brain. NVIDIA's Magpie voice isn't offered there, so a free voice ({o?.voices?.join(", ") ?? "HeyGen Gareth"}) is used instead. The key is checked and stored encrypted. When it is used, your voice clips and what you ask are sent to OpenRouter.
        </>
      }
    >
      <Row label="API key" hint={account}>
        <SecretInput
          placeholder={hasKey ? "Enter to replace" : "sk-or-…"}
          onSave={async (val) => {
            await adminApi.put("/api/admin/integrations/openrouter/key", { value: val });
            onChange();
          }}
        />
      </Row>
      {hasKey && (
        <Row label="Models" hint="Used only while NVIDIA can't be reached.">
          <div className="text-sm text-muted-foreground">
            {o?.stt_model ?? "openai/whisper-large-v3"} · {o?.chat_model ?? "nvidia/nemotron-3.5-lightning"}
          </div>
        </Row>
      )}
    </Group>
  );
}

function GeminiGroup({ status, onChange }: { status: IntegrationStatus | null; onChange: () => void }) {
  const { settings, update } = useSettings();
  const [models, setModels] = useState<{ list: string[]; recommended: string; tts: string[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const hasKey = !!status?.gemini.has_key;

  useEffect(() => {
    if (!hasKey) return;
    adminApi
      .get<{ models: string[]; recommended: string; tts_models: string[] }>("/api/admin/integrations/gemini/models")
      .then((res) => setModels({ list: res.models, recommended: res.recommended, tts: res.tts_models }))
      .catch((e) => setError((e as Error).message));
  }, [hasKey]);

  if (!settings) return null;
  const v = settings.voice;
  const list = [...new Set([...(models?.list ?? []), ...(v.gemini_model ? [v.gemini_model] : [])])];

  return (
    <Group
      title="Google Gemini"
      footer={
        <>
          Called directly with a key from <code>aistudio.google.com</code> (Get API key). It's checked and stored encrypted. Gemini can be the brain, do the speech recognition, or speak the replies (Voice section). When it is used, your voice clips, what you ask or the replies are sent to Google.
        </>
      }
    >
      <Row
        label="API keys"
        hint={
          hasKey
            ? `${(status?.gemini.keys ?? 1) > 1 ? `${status?.gemini.keys} keys` : "Key"} saved and verified. Several keys, separated by commas: when one fails (quota, overload, rejected) the next is used at once. Saving replaces them all.`
            : "Not configured. Several keys can go in, separated by commas: when one fails the next is used."
        }
      >
        <SecretInput placeholder={hasKey ? "Enter all keys to replace (key1, key2, …)" : "Gemini API key (or key1, key2, …)"} onSave={(val) => adminApi.put("/api/admin/integrations/gemini/key", { value: val }).then(onChange)} />
      </Row>
      <Row label="Brain model" hint={error ?? (models ? `Recommended: ${models.recommended}` : hasKey ? "Loading models…" : "Save the key to list the models")}>
        <Select value={v.gemini_model || AUTO} onValueChange={(x) => update("voice", { gemini_model: x === AUTO ? "" : x })} disabled={!hasKey}>
          <SelectTrigger aria-label="Gemini model">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={AUTO}>Fastest ({models?.recommended ?? status?.gemini.recommended ?? "automatic"})</SelectItem>
            {list.map((m) => (
              <SelectItem key={m} value={m}>
                {m}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </Row>
      <SelectRow
        label="Thinking depth"
        hint="Gemini reasons before it answers or acts. More thinking gives better answers but slower replies. Low suits a voice assistant."
        value={v.gemini_reasoning ?? "low"}
        options={[{ value: "minimal", label: "Minimal (fastest)" }, { value: "low", label: "Low" }, { value: "medium", label: "Medium" }, { value: "high", label: "High (slowest)" }]}
        onChange={(x) => update("voice", { gemini_reasoning: x })}
      />
    </Group>
  );
}

const AUTO = "__auto__";

function OmniRouteGroup({ status, onChange }: { status: IntegrationStatus | null; onChange: () => void }) {
  const { settings, update } = useSettings();
  const [url, setUrl] = useState<string | null>(null);
  const [models, setModels] = useState<{ list: string[]; recommended: string | null } | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const hasKey = !!status?.omniroute.has_key;
  const savedUrl = settings?.voice.omniroute_url ?? "";

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await adminApi.get<{ models: string[]; recommended: string | null }>("/api/admin/integrations/omniroute/models");
      setModels({ list: res.models, recommended: res.recommended });
    } catch (e) {
      setModels(null);
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (hasKey && savedUrl) load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasKey, savedUrl]);

  if (!settings) return null;
  const v = settings.voice;
  const draft = url ?? v.omniroute_url;
  const list = [...new Set([...(models?.list ?? []), ...(v.omniroute_model ? [v.omniroute_model] : [])])];
  const isClaude = (m: string) => /claude|sonnet|opus|haiku|fable/i.test(m);
  const claude = list.filter(isClaude);
  const others = list.filter((m) => !isClaude(m));

  return (
    <Group
      title="OmniRoute"
      footer={
        <>
          Your own OpenAI-compatible gateway. Lumi reads the models it offers and prefers Claude (newest first). The key is checked against the server and stored encrypted. When OmniRoute is the brain, what you ask is sent to your gateway and from there to the model's provider.
        </>
      }
    >
      <Row label="Server URL" hint={v.omniroute_url ? `Saved: ${v.omniroute_url}` : "For example http://your-server/v1"}>
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            update("voice", { omniroute_url: draft.trim().replace(/\/+$/, "") });
            setUrl(null);
          }}
        >
          <Input value={draft} onChange={(e) => setUrl(e.target.value)} placeholder="https://…/v1" aria-label="OmniRoute server URL" inputMode="url" autoComplete="off" />
          <Button type="submit" size="sm" variant="secondary" className="h-11" disabled={draft.trim().replace(/\/+$/, "") === v.omniroute_url}>
            Save
          </Button>
        </form>
      </Row>
      <Row label="API key" hint={hasKey ? "Key saved and verified" : "Not configured"}>
        <SecretInput
          placeholder={hasKey ? "Enter to replace" : "OmniRoute API key"}
          onSave={async (val) => {
            await adminApi.put("/api/admin/integrations/omniroute/key", { value: val, url: draft.trim() });
            if (draft.trim().replace(/\/+$/, "") !== v.omniroute_url) update("voice", { omniroute_url: draft.trim().replace(/\/+$/, "") });
            onChange();
          }}
        />
      </Row>
      <Row
        label="Model"
        hint={
          error ??
          (models
            ? `${models.list.length} models available${models.recommended ? ` · recommended: ${models.recommended}` : ""}`
            : hasKey && v.omniroute_url
              ? "Loading models…"
              : "Save the URL and key to list the models")
        }
      >
        <div className="flex gap-2">
          <Select value={v.omniroute_model || AUTO} onValueChange={(x) => update("voice", { omniroute_model: x === AUTO ? "" : x })} disabled={!list.length && !models}>
            <SelectTrigger aria-label="OmniRoute model">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={AUTO}>Automatic{models?.recommended ? ` (${models.recommended})` : " (best Claude)"}</SelectItem>
              {claude.length > 0 && (
                <SelectGroup>
                  <SelectLabel>Claude</SelectLabel>
                  {claude.map((m) => (
                    <SelectItem key={m} value={m}>
                      {m}
                    </SelectItem>
                  ))}
                </SelectGroup>
              )}
              {others.length > 0 && (
                <SelectGroup>
                  <SelectLabel>Other models</SelectLabel>
                  {others.map((m) => (
                    <SelectItem key={m} value={m}>
                      {m}
                    </SelectItem>
                  ))}
                </SelectGroup>
              )}
            </SelectContent>
          </Select>
          <Button size="sm" variant="ghost" className="h-11" onClick={load} disabled={loading || !v.omniroute_url} aria-label="Reload models">
            {loading ? <Loader2 className="animate-spin" /> : <RefreshCw />}
          </Button>
        </div>
      </Row>
    </Group>
  );
}

function MetaGroup({ status, onChange }: { status: IntegrationStatus | null; onChange: () => void }) {
  const { settings, update } = useSettings();
  if (!settings) return null;
  const v = settings.voice;
  const hasKey = !!status?.meta.has_key;
  const models = [...new Set([...(status?.meta.models ?? []), v.meta_model])];

  return (
    <Group
      title="Meta Muse AI"
      footer={
        <>
          Cloud models from Meta. Create a key at <code>dev.meta.ai</code> (API keys). It's stored encrypted. When Muse is the brain, what you ask is sent to Meta. When it does speech recognition, your voice clips are sent too. Meta has no voice for speaking, so replies are spoken by the voice engine below.
        </>
      }
    >
      <Row label="Meta API key" hint={hasKey ? "Key saved and verified" : "Not configured"}>
        <SecretInput placeholder={hasKey ? "Enter to replace" : "Meta Model API key"} onSave={(val) => adminApi.put("/api/admin/integrations/meta/key", { value: val }).then(onChange)} />
      </Row>
      <SelectRow
        label="Muse model"
        hint="Spark is the recommended all-rounder. Ember is faster and cheaper. Wonder is the most capable and slowest."
        value={v.meta_model}
        options={models.map((m) => ({ value: m, label: m }))}
        onChange={(x) => update("voice", { meta_model: x })}
      />
      <SelectRow
        label="Thinking depth"
        hint="More thinking gives better answers but slower replies. Low suits a voice assistant."
        value={v.meta_reasoning}
        options={[{ value: "minimal", label: "Minimal (fastest)" }, { value: "low", label: "Low" }, { value: "medium", label: "Medium" }, { value: "high", label: "High (slowest)" }]}
        onChange={(x) => update("voice", { meta_reasoning: x })}
      />
    </Group>
  );
}

interface VoiceOption {
  id: string;
  name: string;
  description?: string;
  gender?: string;
  accent?: string;
  languages?: string[];
  author?: string;
  uses?: number;
  preview_url?: string | null;
  cover?: string | null;
}

/** One shared player so a new preview stops the previous one. */
const preview: { audio: HTMLAudioElement | null; id: string | null } = { audio: null, id: null };

function usePreview() {
  const [playing, setPlaying] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  useEffect(() => () => stopPreview(), []);
  const stopPreview = () => {
    preview.audio?.pause();
    preview.audio = null;
    preview.id = null;
    setPlaying(null);
  };
  const play = async (id: string, src: () => Promise<string>) => {
    if (preview.id === id) return stopPreview();
    stopPreview();
    setBusy(id);
    try {
      const audio = new Audio(await src());
      preview.audio = audio;
      preview.id = id;
      audio.onended = () => preview.id === id && stopPreview();
      setPlaying(id);
      await audio.play();
    } catch {
      stopPreview();
    } finally {
      setBusy(null);
    }
  };
  return { playing, busy, play, stop: stopPreview };
}

const LANG_NAME: Record<string, string> = { en: "English", es: "Spanish" };
const SAMPLE: Record<string, (name: string) => string> = {
  en: (n) => `Good evening. I'm ${n}. All systems are ready, how can I help?`,
  es: (n) => `Buenas noches. Soy ${n}. Todo está listo, ¿en qué te ayudo?`,
};

function VoicePicker({ provider, lang }: { provider: "elevenlabs" | "fishaudio" | "gemini" | "nvidia"; lang: "en" | "es" }) {
  const { settings, update } = useSettings();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [mine, setMine] = useState(false);
  const [results, setResults] = useState<VoiceOption[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [manual, setManual] = useState("");
  const { playing, busy, play } = usePreview();
  const field = `${provider === "fishaudio" ? "fish" : provider}_voice_${lang}` as const;

  const search = async (q = query, own = mine) => {
    setLoading(true);
    setError(null);
    try {
      const params = new URLSearchParams({ provider, q, language: lang, mine: String(own) });
      setResults(await adminApi.get<VoiceOption[]>(`/api/admin/integrations/tts/voices?${params}`));
    } catch (e) {
      setResults(null);
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (open && !results && !loading) search();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  if (!settings) return null;
  const v = settings.voice;
  const current = v[field];
  const currentName = current ? v.voice_names[current] ?? current : null;
  const assistant = settings.general.assistant_name;

  const choose = (vo: VoiceOption | null) => {
    if (!vo) return update("voice", { [field]: "" });
    update("voice", { [field]: vo.id, voice_names: { ...v.voice_names, [vo.id]: vo.name } });
    setOpen(false);
  };
  const speak = (id: string) =>
    play(`say:${id}`, async () => {
      const res = await adminApi.post<{ audio_url: string }>("/api/admin/integrations/tts/test", { text: SAMPLE[lang](assistant), language: lang, provider, voice: id });
      return authedUrl(res.audio_url, "admin");
    });

  return (
    <Row label={`Voice for ${LANG_NAME[lang]}`} hint={`Used when you speak ${LANG_NAME[lang]}`} stack>
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <div className="min-w-0 flex-1 truncate rounded-xl border bg-secondary/60 px-3 py-2.5 text-sm">{currentName ?? <span className="text-muted-foreground">Automatic ({provider === "gemini" ? "Charon, calm and informative" : provider === "nvidia" ? (lang === "en" ? "Leo, male, warm" : "Diego, male, Latin American Spanish") : lang === "en" ? "a British male voice" : "a Spanish-speaking male voice"})</span>}</div>
          {current && (
            <Button size="sm" variant="ghost" className="h-11" onClick={() => speak(current)} disabled={busy === `say:${current}`} aria-label="Hear the chosen voice">
              {busy === `say:${current}` ? <Loader2 className="animate-spin" /> : playing === `say:${current}` ? <Square /> : <Play />}
            </Button>
          )}
          {current && (
            <Button size="sm" variant="ghost" className="h-11" onClick={() => choose(null)} aria-label="Use automatic voice">
              <X />
            </Button>
          )}
          <Button size="sm" variant="secondary" className="h-11" onClick={() => setOpen((o) => !o)}>
            {open ? "Close" : "Choose…"}
          </Button>
        </div>
        {open && (
          <div className="space-y-2 rounded-xl border bg-background/40 p-2">
            <form
              className="flex gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                search();
              }}
            >
              <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={provider === "fishaudio" ? "Search the Fish Audio library (name, style, accent)" : provider === "gemini" ? "Filter the Gemini voices (name or style: warm, firm…)" : provider === "nvidia" ? "Filter the NVIDIA voices (name or style: male, female…)" : "Search your ElevenLabs voices"} aria-label="Search voices" />
              <Button type="submit" size="sm" variant="secondary" className="h-11" disabled={loading}>
                {loading ? <Loader2 className="animate-spin" /> : <Search />}
              </Button>
            </form>
            {provider === "fishaudio" && (
              <label className="flex items-center gap-2 px-1 text-xs text-muted-foreground">
                <input
                  type="checkbox"
                  checked={mine}
                  onChange={(e) => {
                    setMine(e.target.checked);
                    search(query, e.target.checked);
                  }}
                />
                Only my voices (the ones I created or cloned in Fish Audio)
              </label>
            )}
            {error && <p className="px-1 text-xs text-destructive">{error}</p>}
            {provider !== "gemini" && (
              <form
                className="flex gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  const id = manual.trim();
                  if (!id) return;
                  choose({ id, name: `Voice ${id.slice(0, 8)}` });
                  setManual("");
                }}
              >
                <Input value={manual} onChange={(e) => setManual(e.target.value)} placeholder={provider === "elevenlabs" ? "…or paste a voice ID (Voice Library → ID)" : "…or paste a voice model ID"} aria-label="Voice ID" autoComplete="off" />
                <Button type="button" size="sm" variant="ghost" className="h-11" disabled={!manual.trim() || busy === `say:${manual.trim()}`} onClick={() => speak(manual.trim())} aria-label="Hear this voice ID">
                  <Play />
                </Button>
                <Button type="submit" size="sm" variant="outline" className="h-11" disabled={!manual.trim()}>
                  Use
                </Button>
              </form>
            )}
            {results && results.length === 0 && !loading && <p className="px-1 py-3 text-center text-xs text-muted-foreground">No voices found.</p>}
            <ul className="max-h-80 space-y-1 overflow-y-auto">
              {(results ?? []).map((vo) => {
                const meta = [vo.description && provider === "gemini" ? vo.description : "", vo.gender, vo.accent, vo.languages?.length ? vo.languages.join(", ") : "", vo.author ? `by ${vo.author}` : "", vo.uses ? `${vo.uses.toLocaleString()} uses` : ""].filter(Boolean).join(" · ");
                const selected = vo.id === current;
                return (
                  <li key={vo.id} className={`flex items-center gap-2 rounded-lg px-2 py-1.5 ${selected ? "bg-primary/10" : "hover:bg-secondary/60"}`}>
                    {vo.cover ? <img src={vo.cover} alt="" className="h-9 w-9 shrink-0 rounded-md object-cover" loading="lazy" referrerPolicy="no-referrer" /> : <div className="h-9 w-9 shrink-0 rounded-md bg-secondary" />}
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-sm font-medium">{vo.name}</div>
                      {meta && <div className="truncate text-xs text-muted-foreground">{meta}</div>}
                    </div>
                    <Button
                      size="sm"
                      variant="ghost"
                      className="h-9 shrink-0 px-2"
                      aria-label={`Listen to ${vo.name}`}
                      disabled={busy === vo.id || busy === `say:${vo.id}`}
                      onClick={() => (vo.preview_url ? play(vo.id, async () => vo.preview_url as string) : speak(vo.id))}
                    >
                      {busy === vo.id || busy === `say:${vo.id}` ? <Loader2 className="animate-spin" /> : playing === vo.id || playing === `say:${vo.id}` ? <Square /> : <Play />}
                    </Button>
                    <Button size="sm" variant="ghost" className="h-9 shrink-0 px-2 text-xs" onClick={() => speak(vo.id)} disabled={busy === `say:${vo.id}`} title={`Hear it say a ${LANG_NAME[lang]} sentence`}>
                      {LANG_NAME[lang].slice(0, 2).toUpperCase()}
                    </Button>
                    <Button size="sm" variant={selected ? "secondary" : "outline"} className="h-9 shrink-0" onClick={() => choose(vo)} disabled={selected}>
                      {selected ? <Check /> : "Use"}
                    </Button>
                  </li>
                );
              })}
            </ul>
          </div>
        )}
      </div>
    </Row>
  );
}

const ENGINE_LABEL: Record<string, string> = { nvidia: "NVIDIA Magpie", openrouter: "OpenRouter (free voice)", elevenlabs: "ElevenLabs", fishaudio: "Fish Audio", gemini: "Gemini", piper: "Piper" };

const FISH_MODEL_LABEL: Record<string, string> = {
  "s3-pro": "S3 Pro (best quality)",
  "s3-pro-free": "S3 Pro Free (free tier)",
  "s2.1-pro": "S2.1 Pro",
  "drama-3": "Drama 3 (expressive)",
};

function VoiceGroup({ status, onChange }: { status: IntegrationStatus | null; onChange: () => void }) {
  const { settings, update } = useSettings();
  const [piper, setPiper] = useState<{ installed: string[]; recommended: string[] } | null>(null);
  const [testing, setTesting] = useState<string | null>(null);
  const [testResult, setTestResult] = useState<string | null>(null);

  useEffect(() => {
    adminApi.get<typeof piper>("/api/admin/integrations/piper/voices").then(setPiper).catch(() => setPiper(null));
  }, []);

  if (!settings) return null;
  const v = settings.voice;
  const piperOptions = [...new Set([...(piper?.installed ?? []), ...(piper?.recommended ?? []), v.tts_voice_en, v.tts_voice_es])];
  const elevenKey = !!status?.elevenlabs.has_key;
  const fishKey = !!status?.fishaudio.has_key;
  const geminiKey = !!status?.gemini.has_key;
  const nvidiaKey = !!status?.nvidia.has_key;
  const geminiTts = [...new Set([...(status?.gemini.tts_models ?? []), ...(v.gemini_tts_model ? [v.gemini_tts_model] : [])])];
  const fishModels = [...new Set([...(status?.fishaudio.models ?? Object.keys(FISH_MODEL_LABEL)), v.fish_model])];
  const engineFallback =
    (v.tts_provider === "elevenlabs" && !elevenKey) || (v.tts_provider === "fishaudio" && !fishKey) || (v.tts_provider === "gemini" && !geminiKey) || (v.tts_provider === "nvidia" && !nvidiaKey)
      ? "There's no key for this engine yet, so another voice speaks for now."
      : undefined;

  const test = async (lang: "en" | "es") => {
    setTesting(lang);
    setTestResult(null);
    try {
      const res = await adminApi.post<{ audio_url: string; provider: string }>("/api/admin/integrations/tts/test", { text: SAMPLE[lang](settings.general.assistant_name), language: lang });
      setTestResult(`${LANG_NAME[lang]} played with ${ENGINE_LABEL[res.provider] ?? res.provider}`);
      await new Audio(authedUrl(res.audio_url, "admin")).play();
    } catch (e) {
      setTestResult((e as Error).message);
    } finally {
      setTesting(null);
    }
  };

  return (
    <Group
      title="Voice (text-to-speech)"
      footer="Lumi answers in the language you spoke, with the voice chosen for that language. NVIDIA, Fish Audio, ElevenLabs and Gemini are cloud services: replies are sent to them to be spoken. Keys are stored encrypted. If the chosen engine fails (no key, no credit, no network), Lumi uses another cloud voice that has a key, then Piper, which runs fully offline on your server."
    >
      <SelectRow
        label="Voice engine"
        hint={engineFallback}
        value={v.tts_provider}
        options={[
          { value: "nvidia", label: "NVIDIA Magpie (cloud, fast)" },
          { value: "fishaudio", label: "Fish Audio (cloud)" },
          { value: "elevenlabs", label: "ElevenLabs (cloud)" },
          { value: "gemini", label: "Google Gemini (cloud)" },
          { value: "piper", label: "Piper (offline)" },
        ]}
        onChange={(x) => update("voice", { tts_provider: x })}
      />

      {v.tts_provider === "fishaudio" && (
        <>
          <Row label="Fish Audio API key" hint={fishKey ? "Key saved and verified" : <>Not configured. Create one at <code>fish.audio</code> → API keys.</>}>
            <SecretInput placeholder={fishKey ? "Enter to replace" : "Fish Audio API key"} onSave={(val) => adminApi.put("/api/admin/integrations/fishaudio/key", { value: val }).then(onChange)} />
          </Row>
          {fishKey && (
            <>
              <SelectRow label="Fish Audio model" value={v.fish_model} options={fishModels.map((m) => ({ value: m, label: FISH_MODEL_LABEL[m] ?? m }))} onChange={(x) => update("voice", { fish_model: x })} />
              <VoicePicker provider="fishaudio" lang="en" />
              <VoicePicker provider="fishaudio" lang="es" />
            </>
          )}
        </>
      )}

      {v.tts_provider === "elevenlabs" && (
        <>
          <Row label="ElevenLabs API key" hint={elevenKey ? "Key saved and verified" : "Not configured"}>
            <SecretInput placeholder={elevenKey ? "Enter to replace" : "xi-api-key"} onSave={(val) => adminApi.put("/api/admin/integrations/elevenlabs/key", { value: val }).then(onChange)} />
          </Row>
          {elevenKey && (
            <>
              <VoicePicker provider="elevenlabs" lang="en" />
              <VoicePicker provider="elevenlabs" lang="es" />
              <SelectRow
                label="Model"
                hint="Flash and Multilingual speak both English and Spanish."
                value={v.elevenlabs_model}
                options={[
                  { value: "eleven_flash_v2_5", label: "Flash v2.5 (lowest latency)" },
                  { value: "eleven_multilingual_v2", label: "Multilingual v2 (highest quality)" },
                  ...(v.elevenlabs_model === "eleven_turbo_v2_5" ? [{ value: "eleven_turbo_v2_5", label: "Turbo v2.5 (deprecated)" }] : []),
                ]}
                onChange={(x) => update("voice", { elevenlabs_model: x })}
              />
              <SliderRow label="Stability" value={v.elevenlabs_stability} min={0} max={1} step={0.05} format={(x) => x.toFixed(2)} onChange={(x) => update("voice", { elevenlabs_stability: x })} />
              <SliderRow label="Similarity" value={v.elevenlabs_similarity} min={0} max={1} step={0.05} format={(x) => x.toFixed(2)} onChange={(x) => update("voice", { elevenlabs_similarity: x })} />
            </>
          )}
        </>
      )}

      {v.tts_provider === "nvidia" &&
        (nvidiaKey ? (
          <>
            <VoicePicker provider="nvidia" lang="en" />
            <VoicePicker provider="nvidia" lang="es" />
          </>
        ) : (
          <Row label="NVIDIA API key" hint="Save it in the NVIDIA section above.">
            <StatusDot ok={false} label="Not configured" />
          </Row>
        ))}

      {v.tts_provider === "gemini" &&
        (geminiKey ? (
          <>
            <VoicePicker provider="gemini" lang="en" />
            <VoicePicker provider="gemini" lang="es" />
            <SelectRow
              label="Gemini voice model"
              hint="Flash-Lite answers faster. Flash sounds a little richer."
              value={v.gemini_tts_model || geminiTts[0] || "gemini-3.8-flash-lite-tts"}
              options={(geminiTts.length ? geminiTts : ["gemini-3.8-flash-lite-tts"]).map((m) => ({ value: m, label: m }))}
              onChange={(x) => update("voice", { gemini_tts_model: x })}
            />
          </>
        ) : (
          <Row label="Gemini API key" hint="Save it in the Google Gemini section above.">
            <StatusDot ok={false} label="Not configured" />
          </Row>
        ))}

      <SliderRow label="Speaking speed" value={v.tts_speed} min={0.5} max={2} step={0.05} format={(x) => `${x.toFixed(2)}×`} onChange={(x) => update("voice", { tts_speed: x })} />
      <SelectRow label="Piper voice (English)" hint={v.tts_provider === "piper" ? undefined : "Offline fallback"} value={v.tts_voice_en} options={piperOptions.filter((p) => p.startsWith("en_")).map((p) => ({ value: p, label: p }))} onChange={(x) => update("voice", { tts_voice_en: x })} />
      <SelectRow label="Piper voice (Spanish)" hint={v.tts_provider === "piper" ? undefined : "Offline fallback"} value={v.tts_voice_es} options={piperOptions.filter((p) => p.startsWith("es_")).map((p) => ({ value: p, label: p }))} onChange={(x) => update("voice", { tts_voice_es: x })} />
      <Row label="Test voice" hint={testResult ?? "Plays a sample in this browser with the current settings"}>
        <div className="flex gap-2">
          {(["en", "es"] as const).map((lang) => (
            <Button key={lang} size="sm" variant="secondary" onClick={() => test(lang)} disabled={!!testing}>
              {testing === lang ? <Loader2 className="animate-spin" /> : <Play />} {LANG_NAME[lang]}
            </Button>
          ))}
        </div>
      </Row>
    </Group>
  );
}

function LightsGroup({ status, url, onUrl, onChange }: { status: IntegrationStatus | null; url: string; onUrl: (url: string) => unknown; onChange: () => void }) {
  const [draft, setDraft] = useState<string | null>(null);
  const h = status?.lights?.health;
  const value = draft ?? url;
  return (
    <Group
      title="Lights"
      footer="The LED Lights API on your network (for example http://10.0.0.182:8765). Nova can then turn the lights on and off, change color, brightness, effects and scenes, and the display gets a lights button. The key is stored encrypted."
    >
      <Row label="Server" hint={!url ? "Not set up" : h ? (h.status === "ok" ? `Connected · strip ${h.strip ?? "ok"}` : `Not reachable: ${h.error ?? h.status ?? "unknown"}`) : "…"}>
        <form
          className="flex gap-2"
          onSubmit={async (e) => {
            e.preventDefault();
            await onUrl(value.trim());
            setDraft(null);
            setTimeout(onChange, 300);
          }}
        >
          <Input className="w-64" placeholder="http://10.0.0.182:8765" value={value} onChange={(e) => setDraft(e.target.value)} />
          <Button size="sm" type="submit" disabled={draft == null || draft.trim() === url}>
            Save
          </Button>
        </form>
      </Row>
      <Row label="API key" hint={h?.status === "ok" ? <StatusDot ok label={status?.lights?.has_key ? "Key saved" : "No key"} /> : undefined}>
        <SecretInput
          placeholder={status?.lights?.has_key ? "Key saved (enter to replace)" : "API key"}
          onSave={(val) => adminApi.put("/api/admin/integrations/lights/key", { value: val }).then(onChange)}
        />
      </Row>
    </Group>
  );
}
