import { Droplets, MapPin, Sunrise, Sunset, Wind, X } from "lucide-react";
import { motion } from "motion/react";

import { Glass, IconButton } from "@/components/glass/Glass";
import { WeatherIcon } from "@/components/glass/WeatherIcon";
import { locale, t } from "@/lib/i18n";
import { useDisplay } from "@/lib/store";
import type { Lang, Weather } from "@/lib/types";

export function WeatherScreen({ weather, lang }: { weather: Weather | null; lang: Lang }) {
  const navigate = useDisplay((s) => s.navigate);
  const loc = locale(lang);
  const time = (iso: string) => new Intl.DateTimeFormat(loc, { hour: "numeric", minute: "2-digit" }).format(new Date(iso));
  return (
    <motion.main
      className="@container flex h-full w-full items-center justify-center px-[max(1rem,env(safe-area-inset-left))] py-[max(1rem,env(safe-area-inset-top))]"
      initial={{ opacity: 0, scale: 0.97 }}
      animate={{ opacity: 1, scale: 1 }}
      exit={{ opacity: 0, scale: 0.97 }}
      transition={{ type: "spring", stiffness: 220, damping: 28 }}
    >
      <IconButton label={t(lang, "close")} className="glass absolute right-[max(1rem,env(safe-area-inset-right))] top-[max(1rem,env(safe-area-inset-top))]" onClick={() => navigate("auto")}>
        <X className="h-6 w-6" />
      </IconButton>
      {!weather ? (
        <Glass className="rounded-3xl px-8 py-6 text-white/80">Set a weather location in Admin → General.</Glass>
      ) : (
        <div className="grid w-full max-w-5xl gap-4 text-white @[48rem]:grid-cols-[1.2fr_1fr]">
          <Glass className="flex items-center justify-between gap-4 rounded-[2rem] p-[clamp(1.25rem,4vmin,2.5rem)]">
            <div>
              <p className="flex items-center gap-1.5 text-lg font-medium text-white/80">
                <MapPin className="h-4 w-4" /> {weather.location}
              </p>
              <p className="tabular mt-2 text-[clamp(4rem,14vmin,8rem)] font-bold leading-none tracking-tight">
                {weather.temperature}
                <span className="align-top text-[0.35em] font-medium">{weather.unit}</span>
              </p>
              <p className="mt-2 text-[clamp(1.2rem,3vmin,1.75rem)] font-semibold">{weather.description}</p>
              <p className="text-white/65">
                {t(lang, "feelsLike")} {weather.apparent}° · {t(lang, "high")} {weather.today.max}° · {t(lang, "low")} {weather.today.min}°
              </p>
            </div>
            <WeatherIcon condition={weather.condition} isDay={weather.is_day} size={200} />
          </Glass>
          <div className="grid grid-cols-2 gap-4">
            <Stat icon={<Droplets className="h-5 w-5" />} label="Humidity" value={`${weather.humidity}%`} />
            <Stat icon={<Wind className="h-5 w-5" />} label="Wind" value={`${Math.round(weather.wind)} km/h`} />
            <Stat icon={<Sunrise className="h-5 w-5" />} label="Sunrise" value={time(weather.today.sunrise)} />
            <Stat icon={<Sunset className="h-5 w-5" />} label="Sunset" value={time(weather.today.sunset)} />
          </div>
          <Glass className="no-scrollbar flex gap-2 overflow-x-auto rounded-[2rem] p-4 @[48rem]:col-span-2">
            {weather.hourly.map((h) => (
              <div key={h.time} className="flex min-w-[4.5rem] flex-col items-center gap-1">
                <span className="text-sm text-white/65">{new Intl.DateTimeFormat(loc, { hour: "numeric" }).format(new Date(h.time))}</span>
                <WeatherIcon condition={h.condition} size={44} animate={false} />
                <span className="tabular font-semibold">{h.temperature}°</span>
              </div>
            ))}
          </Glass>
          <Glass className="grid grid-cols-5 gap-2 rounded-[2rem] p-4 @[48rem]:col-span-2">
            {weather.forecast.slice(0, 7).map((d) => (
              <div key={d.date} className="flex flex-col items-center gap-1">
                <span className="text-sm font-medium capitalize text-white/75">{new Intl.DateTimeFormat(loc, { weekday: "short" }).format(new Date(`${d.date}T12:00`))}</span>
                <WeatherIcon condition={d.condition} size={48} animate={false} />
                <span className="tabular text-sm">
                  <b>{d.max}°</b> <span className="text-white/55">{d.min}°</span>
                </span>
              </div>
            ))}
          </Glass>
        </div>
      )}
    </motion.main>
  );
}

function Stat({ icon, label, value }: { icon: React.ReactNode; label: string; value: string }) {
  return (
    <Glass className="flex flex-col justify-between gap-2 rounded-[1.75rem] p-5">
      <span className="flex items-center gap-2 text-sm font-medium text-white/70">
        {icon}
        {label}
      </span>
      <span className="tabular text-[clamp(1.5rem,4vmin,2.25rem)] font-semibold">{value}</span>
    </Glass>
  );
}
