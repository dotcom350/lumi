import { motion } from "motion/react";
import { useId } from "react";

/** Glass-style 3D weather glyphs (sun, moon, frosted clouds, precipitation). */
export function WeatherIcon({ condition, isDay = true, size = 120, animate = true }: { condition: string; isDay?: boolean; size?: number; animate?: boolean }) {
  const id = useId().replace(/:/g, "");
  const showSun = ["clear", "mostly-clear", "partly-cloudy"].includes(condition);
  const showCloud = condition !== "clear";
  const heavyCloud = ["cloudy", "rain", "drizzle", "snow", "storm", "fog"].includes(condition);
  const float = animate ? { y: [0, -3, 0] } : undefined;

  return (
    <svg width={size} height={size * 0.78} viewBox="0 0 140 110" role="img" aria-label={condition} className="overflow-visible">
      <defs>
        <radialGradient id={`sun-${id}`} cx="40%" cy="35%" r="70%">
          <stop offset="0" stopColor="#fff6c9" />
          <stop offset="0.35" stopColor="#ffcc3d" />
          <stop offset="1" stopColor="#ff8a00" />
        </radialGradient>
        <radialGradient id={`glow-${id}`} cx="50%" cy="50%" r="50%">
          <stop offset="0" stopColor="#ffb300" stopOpacity="0.55" />
          <stop offset="1" stopColor="#ff8a00" stopOpacity="0" />
        </radialGradient>
        <radialGradient id={`moon-${id}`} cx="35%" cy="30%" r="80%">
          <stop offset="0" stopColor="#ffffff" />
          <stop offset="1" stopColor="#b9c6e6" />
        </radialGradient>
        <linearGradient id={`cloud-${id}`} x1="0" y1="0" x2="0.4" y2="1">
          <stop offset="0" stopColor="#ffffff" stopOpacity="0.92" />
          <stop offset="0.55" stopColor="#e9eef7" stopOpacity="0.62" />
          <stop offset="1" stopColor="#b9c4d6" stopOpacity="0.55" />
        </linearGradient>
        <linearGradient id={`cloudDark-${id}`} x1="0" y1="0" x2="0.3" y2="1">
          <stop offset="0" stopColor="#dfe5ef" stopOpacity="0.85" />
          <stop offset="1" stopColor="#7d8899" stopOpacity="0.7" />
        </linearGradient>
        <linearGradient id={`rim-${id}`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#fff" stopOpacity="0.95" />
          <stop offset="0.5" stopColor="#fff" stopOpacity="0.15" />
          <stop offset="1" stopColor="#fff" stopOpacity="0.5" />
        </linearGradient>
        <filter id={`soft-${id}`} x="-30%" y="-30%" width="160%" height="160%">
          <feGaussianBlur stdDeviation="6" />
        </filter>
      </defs>

      {showSun && (
        <motion.g animate={animate ? { scale: [1, 1.03, 1] } : undefined} transition={{ duration: 6, repeat: Infinity, ease: "easeInOut" }} style={{ originX: "92px", originY: "38px" }}>
          {isDay ? (
            <>
              <circle cx="92" cy="38" r="34" fill={`url(#glow-${id})`} />
              <circle cx="92" cy="38" r="22" fill={`url(#sun-${id})`} />
            </>
          ) : (
            <path d="M100 16a24 24 0 1 0 0 44 20 20 0 1 1 0-44z" fill={`url(#moon-${id})`} transform="translate(-6 0)" />
          )}
        </motion.g>
      )}

      {showCloud && (
        <motion.g animate={float} transition={{ duration: 5, repeat: Infinity, ease: "easeInOut" }}>
          {heavyCloud && (
            <path d="M58 42a18 18 0 0 1 34-6 14 14 0 0 1 14 22H62a14 14 0 0 1-4-16z" fill={`url(#cloudDark-${id})`} opacity="0.75" transform="translate(14 -10)" />
          )}
          <path
            d="M34 88a22 22 0 0 1-2-43.9A30 30 0 0 1 89 40a24 24 0 0 1 9 47.8z"
            fill={heavyCloud && condition !== "fog" ? `url(#cloudDark-${id})` : `url(#cloud-${id})`}
            filter={undefined}
          />
          <path d="M34 88a22 22 0 0 1-2-43.9A30 30 0 0 1 89 40a24 24 0 0 1 9 47.8z" fill="none" stroke={`url(#rim-${id})`} strokeWidth="1.2" />
          <ellipse cx="52" cy="56" rx="16" ry="7" fill="#fff" opacity="0.35" filter={`url(#soft-${id})`} />
        </motion.g>
      )}

      {(condition === "rain" || condition === "drizzle" || condition === "storm") &&
        [0, 1, 2].map((i) => (
          <motion.line
            key={i}
            x1={46 + i * 18}
            x2={42 + i * 18}
            y1={94}
            y2={106}
            stroke="#8fd0ff"
            strokeWidth="3.5"
            strokeLinecap="round"
            animate={animate ? { opacity: [0, 1, 0], y: [0, 6, 10] } : undefined}
            transition={{ duration: 1.2, repeat: Infinity, delay: i * 0.3 }}
          />
        ))}
      {condition === "snow" &&
        [0, 1, 2].map((i) => (
          <motion.circle key={i} cx={46 + i * 18} cy={98} r="3.2" fill="#fff" animate={animate ? { opacity: [0, 1, 0], y: [0, 8] } : undefined} transition={{ duration: 2, repeat: Infinity, delay: i * 0.5 }} />
        ))}
      {condition === "storm" && <path d="M70 88l-8 14h8l-4 10 12-16h-8l4-8z" fill="#ffd60a" />}
      {condition === "fog" && [0, 1].map((i) => <rect key={i} x={26 + i * 8} y={94 + i * 8} width={70} height="4" rx="2" fill="#fff" opacity="0.55" />)}
    </svg>
  );
}
