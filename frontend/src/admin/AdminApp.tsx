import { AudioLines, Blocks, Cctv, Film, Send, Sparkles, Loader2, LogOut, Menu, MonitorSmartphone, Palette, Server, SlidersHorizontal, Speaker, Tablet, X } from "lucide-react";
import { useState } from "react";
import { NavLink, Navigate, Route, Routes } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { adminApi, api, tokens } from "@/lib/api";
import { cn } from "@/lib/utils";

import { SaveIndicator, SettingsProvider } from "./common";
import { CamerasPage } from "./CamerasPage";
import { DevicesPage } from "./DevicesPage";
import { IntegrationsPage } from "./IntegrationsPage";
import { KiosksPage } from "./KiosksPage";
import { AppearancePage, AudioPage, GeneralPage, VoicePage } from "./SettingsPages";
import { SkillsPage } from "./SkillsPage";
import { SystemPage } from "./SystemPage";
import { RecordingsPage } from "./RecordingsPage";
import { TelegramPage } from "./TelegramPage";

const NAV = [
  { to: "general", label: "General", icon: SlidersHorizontal },
  { to: "appearance", label: "Appearance", icon: Palette },
  { to: "audio", label: "Audio", icon: Speaker },
  { to: "voice", label: "Voice assistant", icon: AudioLines },
  { to: "skills", label: "Skills", icon: Sparkles },
  { to: "integrations", label: "Integrations", icon: Blocks },
  { to: "cameras", label: "Cameras", icon: Cctv },
  { to: "recordings", label: "Recordings", icon: Film },
  { to: "telegram", label: "Telegram", icon: Send },
  { to: "devices", label: "Devices", icon: MonitorSmartphone },
  { to: "kiosks", label: "Kiosks", icon: Tablet },
  { to: "system", label: "System", icon: Server },
];

export function AdminApp() {
  const [token, setToken] = useState(tokens.admin());
  if (!token) return <Login onLogin={() => setToken(tokens.admin())} />;
  return <Shell onLogout={() => setToken(null)} />;
}

function Login({ onLogin }: { onLogin: () => void }) {
  const [password, setPassword] = useState("");
  const [remember, setRemember] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <div className="grid min-h-dvh place-items-center bg-[radial-gradient(90%_70%_at_25%_20%,#23233a,#0d0d17_55%,#030305)] p-6">
      <form
        className="w-full max-w-sm space-y-4 rounded-[2rem] border bg-card/70 p-8 shadow-2xl backdrop-blur-2xl"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError(null);
          try {
            const r = await api.post<{ token: string }>("/api/auth/login", { password });
            tokens.setAdmin(r.token, remember);
            onLogin();
          } catch (err) {
            setError((err as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <img src="/icon.svg" alt="" className="mx-auto h-14 w-14 rounded-2xl" />
        <h1 className="text-center text-2xl font-bold">Lumi Admin</h1>
        <Input type="password" autoComplete="current-password" autoFocus value={password} onChange={(e) => setPassword(e.target.value)} placeholder="Password" aria-label="Password" />
        <label className="flex items-center gap-2 text-sm text-muted-foreground">
          <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} className="h-4 w-4" /> Keep me signed in on this device
        </label>
        {error && <p className="text-sm text-destructive">{error}</p>}
        <Button type="submit" className="w-full" disabled={!password || busy}>
          {busy && <Loader2 className="animate-spin" />} Sign in
        </Button>
      </form>
    </div>
  );
}

function Shell({ onLogout }: { onLogout: () => void }) {
  const [open, setOpen] = useState(false);
  const logout = async () => {
    await adminApi.post("/api/admin/logout").catch(() => undefined);
    tokens.setAdmin(null);
    onLogout();
  };
  return (
    <SettingsProvider>
      <div className="min-h-dvh bg-[radial-gradient(80%_60%_at_10%_0%,#1b1b2e,#0a0a10_60%)]">
        <header className="sticky top-0 z-30 flex h-14 items-center justify-between border-b bg-background/70 px-4 backdrop-blur-xl lg:hidden">
          <Button variant="ghost" size="icon" aria-label="Menu" onClick={() => setOpen((o) => !o)}>
            {open ? <X /> : <Menu />}
          </Button>
          <span className="font-semibold">Lumi</span>
          <SaveIndicator />
        </header>
        <div className="flex">
          <aside className={cn("fixed inset-y-0 left-0 z-20 w-64 border-r bg-background/80 p-4 pt-20 backdrop-blur-2xl transition-transform lg:sticky lg:top-0 lg:h-dvh lg:translate-x-0 lg:pt-6", open ? "translate-x-0" : "-translate-x-full")}>
            <div className="mb-6 hidden items-center gap-3 px-2 lg:flex">
              <img src="/icon.svg" alt="" className="h-9 w-9 rounded-xl" />
              <span className="text-lg font-bold">Lumi</span>
            </div>
            <nav className="space-y-1" aria-label="Settings sections">
              {NAV.map(({ to, label, icon: Icon }) => (
                <NavLink
                  key={to}
                  to={to}
                  onClick={() => setOpen(false)}
                  className={({ isActive }) => cn("flex h-11 items-center gap-3 rounded-xl px-3 text-[15px] transition-colors", isActive ? "bg-primary text-primary-foreground" : "hover:bg-accent")}
                >
                  <Icon className="h-5 w-5" /> {label}
                </NavLink>
              ))}
            </nav>
            <div className="absolute inset-x-4 bottom-4 space-y-2">
              <div className="hidden px-3 lg:block">
                <SaveIndicator />
              </div>
              <a href="/" className="flex h-11 items-center gap-3 rounded-xl px-3 text-[15px] hover:bg-accent">
                <MonitorSmartphone className="h-5 w-5" /> Open display
              </a>
              <button type="button" onClick={logout} className="flex h-11 w-full items-center gap-3 rounded-xl px-3 text-[15px] text-destructive hover:bg-accent">
                <LogOut className="h-5 w-5" /> Sign out
              </button>
            </div>
          </aside>
          <main className="min-w-0 flex-1 px-4 py-6 sm:px-8 lg:py-10">
            <Routes>
              <Route index element={<Navigate to="general" replace />} />
              <Route path="general" element={<GeneralPage />} />
              <Route path="appearance" element={<AppearancePage />} />
              <Route path="audio" element={<AudioPage />} />
              <Route path="voice" element={<VoicePage />} />
              <Route path="skills" element={<SkillsPage />} />
              <Route path="integrations" element={<IntegrationsPage />} />
              <Route path="cameras" element={<CamerasPage />} />
              <Route path="recordings" element={<RecordingsPage />} />
              <Route path="telegram" element={<TelegramPage />} />
              <Route path="devices" element={<DevicesPage />} />
              <Route path="kiosks" element={<KiosksPage />} />
              <Route path="system" element={<SystemPage />} />
              <Route path="*" element={<Navigate to="general" replace />} />
            </Routes>
          </main>
        </div>
      </div>
    </SettingsProvider>
  );
}
