/** Extract a small palette from an image (for artwork-driven backgrounds). */
export interface Palette {
  primary: [number, number, number];
  secondary: [number, number, number];
  luminance: number;
}

const cache = new Map<string, Palette>();

export async function extractPalette(src: string): Promise<Palette | null> {
  if (cache.has(src)) return cache.get(src)!;
  const img = new Image();
  img.crossOrigin = "anonymous";
  img.decoding = "async";
  img.src = src;
  try {
    await img.decode();
  } catch {
    return null;
  }
  const size = 32;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  const ctx = canvas.getContext("2d", { willReadFrequently: true });
  if (!ctx) return null;
  ctx.drawImage(img, 0, 0, size, size);
  let data: Uint8ClampedArray;
  try {
    data = ctx.getImageData(0, 0, size, size).data;
  } catch {
    return null; // tainted canvas
  }
  // Bucket colors (4 bits per channel), weight by saturation so accents win over greys.
  const buckets = new Map<number, { r: number; g: number; b: number; w: number }>();
  let lumSum = 0;
  for (let i = 0; i < data.length; i += 4) {
    const r = data[i], g = data[i + 1], b = data[i + 2];
    const max = Math.max(r, g, b), min = Math.min(r, g, b);
    const sat = max === 0 ? 0 : (max - min) / max;
    const lum = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255;
    lumSum += lum;
    const key = ((r >> 4) << 8) | ((g >> 4) << 4) | (b >> 4);
    const w = 0.2 + sat * (lum > 0.08 && lum < 0.95 ? 1 : 0.2);
    const e = buckets.get(key) ?? { r: 0, g: 0, b: 0, w: 0 };
    e.r += r * w; e.g += g * w; e.b += b * w; e.w += w;
    buckets.set(key, e);
  }
  const sorted = [...buckets.values()].sort((a, b) => b.w - a.w);
  const toRgb = (e: { r: number; g: number; b: number; w: number }) =>
    [Math.round(e.r / e.w), Math.round(e.g / e.w), Math.round(e.b / e.w)] as [number, number, number];
  const primary = toRgb(sorted[0]);
  const secondary =
    sorted.slice(1).map(toRgb).find((c) => Math.abs(c[0] - primary[0]) + Math.abs(c[1] - primary[1]) + Math.abs(c[2] - primary[2]) > 90) ??
    (primary.map((v) => Math.round(v * 0.45)) as [number, number, number]);
  const palette = { primary, secondary, luminance: lumSum / (data.length / 4) };
  cache.set(src, palette);
  return palette;
}

export function rgb(c: [number, number, number], a = 1) {
  return `rgb(${c[0]} ${c[1]} ${c[2]} / ${a})`;
}
