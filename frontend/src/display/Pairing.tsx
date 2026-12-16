import { Loader2 } from "lucide-react";
import { motion } from "motion/react";
import { useState } from "react";

import { Glass } from "@/components/glass/Glass";
import { api, tokens } from "@/lib/api";
import { t } from "@/lib/i18n";

import { Background } from "./Background";

export function Pairing({ onPaired }: { onPaired: () => void }) {
  const lang = navigator.language.startsWith("es") ? "es" : "en";
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await api.post<{ token: string }>("/api/pair", { code });
      tokens.setDisplay(res.token);
      onPaired();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex h-dvh items-center justify-center p-6">
      <Background wallpaper="gradient:blue" rotateMinutes={0} artwork={null} night={false} weather={null} lang={lang} showCredit={false} reducedMotion={false} onLuminance={() => undefined} />
      <motion.form onSubmit={submit} initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} className="w-full max-w-md">
        <Glass strong className="flex flex-col items-center gap-5 rounded-[2.25rem] p-8 text-center text-white">
          <img src="/icon.svg" alt="" className="h-16 w-16 rounded-2xl shadow-lg" />
          <div>
            <h1 className="text-2xl font-bold">{t(lang, "pairTitle")}</h1>
            <p className="mt-1 text-white/70">{t(lang, "pairHint")}</p>
          </div>
          <input
            inputMode="numeric"
            autoComplete="one-time-code"
            pattern="\d{6}"
            maxLength={6}
            value={code}
            onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
            aria-label="Pairing code"
            className="tabular h-16 w-full rounded-2xl bg-black/25 text-center text-4xl font-semibold tracking-[0.4em] text-white outline-none ring-1 ring-white/20 focus:ring-2 focus:ring-white/60"
            autoFocus
          />
          {error && <p className="text-sm text-[#ffb4ab]">{error}</p>}
          <button type="submit" disabled={code.length !== 6 || busy} className="flex h-12 w-full items-center justify-center gap-2 rounded-full bg-white font-semibold text-black transition active:scale-[0.98] disabled:opacity-50">
            {busy && <Loader2 className="h-4 w-4 animate-spin" />} {t(lang, "pair")}
          </button>
        </Glass>
      </motion.form>
    </div>
  );
}
