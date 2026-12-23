import { ArrowRight, Check, Loader2, Play, Plus, Trash2, X } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { adminApi } from "@/lib/api";

import { Group, Notice, Page, Row } from "./common";

interface SkillField {
  path: string;
  label: string;
}

interface Skill {
  id?: string;
  name: string;
  description: string;
  url: string;
  method: "GET" | "POST";
  headers: Record<string, string>;
  body: string;
  fields: SkillField[];
  instructions: string;
  enabled: boolean;
}

interface TestResult {
  ok: boolean;
  error?: string;
  status?: number;
  ms?: number;
  data?: unknown;
  paths?: { path: string; sample: unknown }[];
  mapped?: Record<string, unknown> | null;
}

/** "data.items.0.texto_biblico" -> "Texto biblico": a readable default name for a field. */
function humanize(path: string): string {
  const key = path.split(".").filter((p) => !/^\d+$/.test(p) && p !== "*").pop() ?? path;
  const words = key.replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[_-]+/g, " ").trim().toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

const EMPTY: Skill = { name: "", description: "", url: "https://", method: "GET", headers: {}, body: "", fields: [], instructions: "", enabled: true };
const fieldClass = "h-11 w-full rounded-xl border bg-secondary/60 px-3 text-sm";
const areaClass = "min-h-[5rem] w-full rounded-xl border bg-secondary/60 px-3 py-2 font-mono text-xs";

/** Skills: your own voice commands backed by a webhook, reading back the JSON fields you pick. */
export function SkillsPage() {
  const [skills, setSkills] = useState<Skill[] | null>(null);
  const [editing, setEditing] = useState<Skill | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setSkills(await adminApi.get<Skill[]>("/api/admin/skills"));
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);
  useEffect(() => void load(), [load]);

  if (editing) return <SkillEditor initial={editing} onDone={() => (setEditing(null), void load())} />;

  return (
    <Page
      title="Skills"
      description="Teach the assistant new things with a webhook (n8n, Make, Home Assistant, any URL that returns JSON). Give it a name, say when to use it, pick the fields to read, and ask for it by voice."
      actions={
        <Button onClick={() => setEditing({ ...EMPTY })}>
          <Plus className="mr-1 h-4 w-4" /> New skill
        </Button>
      }
    >
      {error && <Notice tone="error">{error}</Notice>}
      {skills === null ? (
        <Loader2 className="h-5 w-5 animate-spin" />
      ) : skills.length === 0 ? (
        <Group>
          <div className="p-5 text-sm text-muted-foreground">
            No skills yet. Example: a webhook that returns today's agenda, the latest news or the price of something; name it “Agenda” and ask “¿qué tengo hoy en la agenda?”.
          </div>
        </Group>
      ) : (
        <Group>
          {skills.map((s) => (
            <button
              key={s.id}
              type="button"
              onClick={() => setEditing(s)}
              className="flex w-full items-center justify-between gap-4 border-b px-5 py-4 text-left last:border-b-0 hover:bg-secondary/40"
            >
              <span className="min-w-0">
                <span className="block font-medium">{s.name}</span>
                <span className="block truncate text-sm text-muted-foreground">{s.description || s.url}</span>
              </span>
              <span className="shrink-0 text-xs text-muted-foreground">
                {s.method} · {s.fields.length} {s.fields.length === 1 ? "field" : "fields"} {s.enabled ? "" : "· off"}
              </span>
            </button>
          ))}
        </Group>
      )}
    </Page>
  );
}

function SkillEditor({ initial, onDone }: { initial: Skill; onDone: () => void }) {
  const [s, setS] = useState<Skill>(initial);
  const [headers, setHeaders] = useState<[string, string][]>(Object.entries(initial.headers));
  const [input, setInput] = useState("");
  const [test, setTest] = useState<TestResult | null>(null);
  const [busy, setBusy] = useState<"" | "test" | "save" | "delete">("");
  const [error, setError] = useState<string | null>(null);
  const set = (patch: Partial<Skill>) => setS((x) => ({ ...x, ...patch }));
  const payload = (): Skill => ({ ...s, headers: Object.fromEntries(headers.filter(([k]) => k.trim()).map(([k, v]) => [k.trim(), v])) });

  const runTest = async () => {
    setBusy("test");
    setError(null);
    try {
      setTest(await adminApi.post<TestResult>("/api/admin/skills/test", { skill: payload(), id: s.id, input }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const save = async () => {
    setBusy("save");
    setError(null);
    try {
      if (s.id) await adminApi.put(`/api/admin/skills/${s.id}`, payload());
      else await adminApi.post("/api/admin/skills", payload());
      onDone();
    } catch (e) {
      setError((e as Error).message);
      setBusy("");
    }
  };

  const remove = async () => {
    if (!s.id || !confirm(`Delete the skill “${s.name}”?`)) return;
    setBusy("delete");
    await adminApi.del(`/api/admin/skills/${s.id}`).catch(() => undefined);
    onDone();
  };

  const mapped = new Set(s.fields.map((f) => f.path));
  const toggleField = (path: string) =>
    set({ fields: mapped.has(path) ? s.fields.filter((f) => f.path !== path) : [...s.fields, { path, label: humanize(path) }] });

  return (
    <Page
      title={s.id ? s.name || "Skill" : "New skill"}
      actions={
        <div className="flex gap-2">
          <Button variant="ghost" onClick={onDone}>
            Cancel
          </Button>
          <Button onClick={save} disabled={!!busy || !s.name.trim() || !/^https?:\/\/.+/.test(s.url)}>
            {busy === "save" ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Check className="mr-1 h-4 w-4" />} Save
          </Button>
        </div>
      }
    >
      {error && <Notice tone="error">{error}</Notice>}
      <Group title="What it is">
        <Row label="Name" hint="How you'll ask for it, e.g. Noticias, Agenda, Precio del bitcoin.">
          <Input value={s.name} maxLength={60} onChange={(e) => set({ name: e.target.value })} aria-label="Skill name" />
        </Row>
        <Row label="When to use it" hint="One sentence for the assistant, e.g. “the latest news headline” or “what's on my calendar today”.">
          <Input value={s.description} maxLength={400} onChange={(e) => set({ description: e.target.value })} aria-label="When to use it" />
        </Row>
        <Row label="Enabled">
          <Switch checked={s.enabled} onCheckedChange={(on) => set({ enabled: on })} aria-label="Enabled" />
        </Row>
      </Group>

      <Group
        title="Webhook"
        footer="Use {input} in the URL or body for a detail said with the request (“the news about Miami” → Miami). Header values are stored encrypted and never shown again; leave one empty to keep its saved value."
      >
        <Row label="Method">
          <select className={fieldClass} value={s.method} onChange={(e) => set({ method: e.target.value as Skill["method"] })} aria-label="Method">
            <option value="GET">GET</option>
            <option value="POST">POST</option>
          </select>
        </Row>
        <Row label="URL" stack>
          <Input value={s.url} onChange={(e) => set({ url: e.target.value })} placeholder="https://n8n.local/webhook/noticias?q={input}" aria-label="URL" />
        </Row>
        <Row label="Headers" stack hint="e.g. Authorization: Bearer …">
          <div className="space-y-2">
            {headers.map(([k, v], i) => (
              <div key={i} className="flex gap-2">
                <Input value={k} placeholder="Name" onChange={(e) => setHeaders(headers.map((h, j) => (j === i ? [e.target.value, h[1]] : h)))} aria-label="Header name" />
                <Input
                  value={v}
                  type="password"
                  placeholder={s.id && k && !v ? "(saved)" : "Value"}
                  onChange={(e) => setHeaders(headers.map((h, j) => (j === i ? [h[0], e.target.value] : h)))}
                  aria-label="Header value"
                />
                <Button variant="ghost" size="icon" onClick={() => setHeaders(headers.filter((_, j) => j !== i))} aria-label="Remove header">
                  <X className="h-4 w-4" />
                </Button>
              </div>
            ))}
            <Button variant="ghost" onClick={() => setHeaders([...headers, ["", ""]])}>
              <Plus className="mr-1 h-4 w-4" /> Add header
            </Button>
          </div>
        </Row>
        {s.method === "POST" && (
          <Row label="Body (JSON)" stack>
            <textarea className={areaClass} value={s.body} onChange={(e) => set({ body: e.target.value })} placeholder='{"city": "{input}"}' aria-label="Body" />
          </Row>
        )}
      </Group>

      <Group title="Test and pick the fields" footer="Run it to see the JSON it returns, then tick the fields the assistant should read and give each a name. With no fields picked it gets the whole answer (shortened).">
        <Row label="Test input" hint="What {input} becomes in this test (optional).">
          <div className="flex gap-2">
            <Input value={input} onChange={(e) => setInput(e.target.value)} placeholder="Miami" aria-label="Test input" />
            <Button onClick={runTest} disabled={!!busy || !/^https?:\/\/.+/.test(s.url)}>
              {busy === "test" ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Play className="mr-1 h-4 w-4" />} Test
            </Button>
          </div>
        </Row>
        {test && !test.ok && (
          <div className="px-5 pb-4">
            <Notice tone="error">{test.error}</Notice>
          </div>
        )}
        {test?.ok && (
          <div className="space-y-3 px-5 pb-5">
            <div className="text-xs text-muted-foreground">
              HTTP {test.status} · {test.ms} ms
            </div>
            {test.paths && test.paths.length > 0 ? (
              <div className="max-h-72 overflow-auto rounded-xl border">
                {test.paths.map((p) => (
                  <label key={p.path} className="flex cursor-pointer items-center gap-3 border-b px-3 py-2 text-sm last:border-b-0 hover:bg-secondary/40">
                    <input type="checkbox" checked={mapped.has(p.path)} onChange={() => toggleField(p.path)} />
                    <code className="shrink-0 text-xs">{p.path}</code>
                    <span className="truncate text-muted-foreground">{JSON.stringify(p.sample)}</span>
                  </label>
                ))}
              </div>
            ) : (
              <pre className="max-h-60 overflow-auto rounded-xl border p-3 text-xs">{typeof test.data === "string" ? test.data : JSON.stringify(test.data, null, 2)}</pre>
            )}
            {test.mapped && (
              <div className="space-y-1 rounded-xl border p-3 text-sm">
                <div className="text-xs font-medium uppercase tracking-wide text-muted-foreground">The assistant gets</div>
                {Object.entries(test.mapped).map(([k, v]) => (
                  <div key={k} className="flex gap-2">
                    <span className="shrink-0 font-medium">{k}:</span>
                    <span className="line-clamp-2 text-muted-foreground">{v == null ? "(empty)" : String(typeof v === "object" ? JSON.stringify(v) : v)}</span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </Group>

      <Group
        title="Fields to read"
        footer="Left: where the value is in the JSON (code; dots and list positions like data.items.0.title, * for every item). Right: the name the assistant knows it by."
      >
        {s.fields.length > 0 && (
          <div className="grid grid-cols-[1fr_auto_1fr_2.5rem] items-center gap-2 border-b px-5 pb-2 pt-3 text-xs font-medium uppercase tracking-wide text-muted-foreground">
            <span>JSON field (code)</span>
            <span />
            <span>Name</span>
            <span />
          </div>
        )}
        {s.fields.map((f, i) => (
          <div key={i} className="grid grid-cols-[1fr_auto_1fr_2.5rem] items-center gap-2 border-b px-5 py-3 last:border-b-0">
            <div className="flex items-center gap-2 rounded-xl border border-dashed bg-black/30 px-3">
              <span className="shrink-0 font-mono text-[11px] text-muted-foreground">{"{ }"}</span>
              <input
                className="h-10 w-full bg-transparent font-mono text-xs text-sky-300 outline-none"
                value={f.path}
                placeholder="data.items.0.title"
                onChange={(e) => set({ fields: s.fields.map((x, j) => (j === i ? { ...x, path: e.target.value } : x)) })}
                aria-label="JSON field path"
                spellCheck={false}
              />
            </div>
            <ArrowRight className="h-4 w-4 text-muted-foreground" aria-hidden />
            <Input
              value={f.label}
              placeholder="e.g. Título"
              className="font-medium"
              onChange={(e) => set({ fields: s.fields.map((x, j) => (j === i ? { ...x, label: e.target.value } : x)) })}
              aria-label="Field name"
            />
            <Button variant="ghost" size="icon" onClick={() => set({ fields: s.fields.filter((_, j) => j !== i) })} aria-label="Remove field">
              <X className="h-4 w-4" />
            </Button>
          </div>
        ))}
        <div className="px-5 py-3">
          <Button variant="ghost" onClick={() => set({ fields: [...s.fields, { path: "", label: "" }] })}>
            <Plus className="mr-1 h-4 w-4" /> Add field by hand
          </Button>
        </div>
        <Row label="How to say it" hint="Optional, e.g. “Lee primero el título y luego la fecha”.">
          <Input value={s.instructions} maxLength={400} onChange={(e) => set({ instructions: e.target.value })} aria-label="How to say it" />
        </Row>
      </Group>

      {s.id && (
        <Button variant="ghost" className="text-[#ff453a]" onClick={remove} disabled={!!busy}>
          <Trash2 className="mr-1 h-4 w-4" /> Delete skill
        </Button>
      )}
    </Page>
  );
}
