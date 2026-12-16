import { Check, Loader2 } from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";

import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Slider } from "@/components/ui/slider";
import { Switch } from "@/components/ui/switch";
import { adminApi } from "@/lib/api";
import type { Settings } from "@/lib/types";
import { cn } from "@/lib/utils";

type Section = keyof Settings;
interface Ctx {
  settings: Settings | null;
  update: <S extends Section>(section: S, patch: Partial<Settings[S]>) => void;
  saving: "idle" | "saving" | "saved" | "error";
  error: string | null;
}

const SettingsCtx = createContext<Ctx | null>(null);

export function SettingsProvider({ children }: { children: React.ReactNode }) {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [saving, setSaving] = useState<Ctx["saving"]>("idle");
  const [error, setError] = useState<string | null>(null);
  const pending = useRef<Partial<Record<Section, Record<string, unknown>>>>({});
  const timer = useRef<number>();

  useEffect(() => {
    adminApi.get<Settings>("/api/settings").then(setSettings).catch((e) => setError(e.message));
  }, []);

  const flush = useCallback(async () => {
    const patch = pending.current;
    pending.current = {};
    setSaving("saving");
    try {
      const saved = await adminApi.patch<Settings>("/api/admin/settings", patch);
      setSettings(saved);
      setSaving("saved");
      setError(null);
      window.setTimeout(() => setSaving("idle"), 1500);
    } catch (e) {
      setSaving("error");
      setError((e as Error).message);
      adminApi.get<Settings>("/api/settings").then(setSettings).catch(() => undefined);
    }
  }, []);

  const update = useCallback<Ctx["update"]>(
    (section, patch) => {
      setSettings((s) => (s ? { ...s, [section]: { ...s[section], ...patch } } : s));
      pending.current[section] = { ...(pending.current[section] ?? {}), ...patch };
      clearTimeout(timer.current);
      timer.current = window.setTimeout(flush, 450);
    },
    [flush],
  );

  return <SettingsCtx.Provider value={{ settings, update, saving, error }}>{children}</SettingsCtx.Provider>;
}

export function useSettings() {
  const ctx = useContext(SettingsCtx);
  if (!ctx) throw new Error("SettingsProvider missing");
  return ctx;
}

export function SaveIndicator() {
  const { saving, error } = useSettings();
  if (saving === "saving") return <span className="flex items-center gap-1.5 text-xs text-muted-foreground"><Loader2 className="h-3.5 w-3.5 animate-spin" /> Saving</span>;
  if (saving === "saved") return <span className="flex items-center gap-1.5 text-xs text-[#30d158]"><Check className="h-3.5 w-3.5" /> Saved</span>;
  if (saving === "error") return <span className="max-w-xs truncate text-xs text-destructive">{error}</span>;
  return null;
}

export function Page({ title, description, children, actions }: { title: string; description?: string; children: React.ReactNode; actions?: React.ReactNode }) {
  return (
    <div className="mx-auto w-full max-w-3xl space-y-6 pb-16">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-3xl font-bold tracking-tight">{title}</h1>
          {description && <p className="mt-1 text-muted-foreground">{description}</p>}
        </div>
        {actions}
      </header>
      {children}
    </div>
  );
}

export function Group({ title, footer, children }: { title?: string; footer?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section>
      {title && <h2 className="mb-2 px-4 text-xs font-semibold uppercase tracking-wide text-muted-foreground">{title}</h2>}
      <div className="divide-y divide-border overflow-hidden rounded-2xl border bg-card/80 backdrop-blur-xl">{children}</div>
      {footer && <p className="mt-2 px-4 text-xs leading-relaxed text-muted-foreground">{footer}</p>}
    </section>
  );
}

export function Row({ label, hint, children, stack, htmlFor }: { label: string; hint?: React.ReactNode; children: React.ReactNode; stack?: boolean; htmlFor?: string }) {
  return (
    <div className={cn("flex gap-4 px-4 py-3", stack ? "flex-col" : "flex-col sm:flex-row sm:items-center sm:justify-between")}>
      <div className="min-w-0">
        <Label htmlFor={htmlFor} className="text-[15px] font-normal">
          {label}
        </Label>
        {hint && <p className="mt-0.5 text-xs text-muted-foreground">{hint}</p>}
      </div>
      <div className={cn("shrink-0", stack ? "w-full" : "w-full sm:w-auto sm:min-w-[14rem] sm:max-w-[20rem]")}>{children}</div>
    </div>
  );
}

export function ToggleRow({ label, hint, checked, onChange }: { label: string; hint?: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <div className="flex items-center justify-between gap-4 px-4 py-3">
      <div>
        <p className="text-[15px]">{label}</p>
        {hint && <p className="mt-0.5 text-xs text-muted-foreground">{hint}</p>}
      </div>
      <Switch checked={checked} onCheckedChange={onChange} aria-label={label} />
    </div>
  );
}

export function SliderRow({ label, hint, value, min, max, step = 1, format, onChange }: { label: string; hint?: string; value: number; min: number; max: number; step?: number; format?: (v: number) => string; onChange: (v: number) => void }) {
  const shown = format ? format(value) : String(value);
  return (
    <Row label={label} hint={hint ? `${shown} · ${hint}` : shown}>
      <Slider value={[value]} min={min} max={max} step={step} onValueChange={([v]) => onChange(v)} aria-label={label} />
    </Row>
  );
}

export function SelectRow<T extends string>({ label, hint, value, options, onChange }: { label: string; hint?: string; value: T; options: { value: T; label: string }[]; onChange: (v: T) => void }) {
  return (
    <Row label={label} hint={hint}>
      <Select value={value} onValueChange={(v) => onChange(v as T)}>
        <SelectTrigger aria-label={label}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {options.map((o) => (
            <SelectItem key={o.value} value={o.value}>
              {o.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </Row>
  );
}

export function StatusDot({ ok, label }: { ok: boolean | null; label: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-sm">
      <span className={cn("h-2.5 w-2.5 rounded-full", ok === null ? "bg-muted-foreground" : ok ? "bg-[#30d158]" : "bg-[#ff453a]")} />
      {label}
    </span>
  );
}

export function Notice({ tone = "info", children }: { tone?: "info" | "warn" | "error"; children: React.ReactNode }) {
  return (
    <div className={cn("rounded-2xl border px-4 py-3 text-sm leading-relaxed", tone === "warn" && "border-[#ff9f0a]/40 bg-[#ff9f0a]/10", tone === "error" && "border-destructive/40 bg-destructive/10", tone === "info" && "bg-secondary/50")}>
      {children}
    </div>
  );
}
