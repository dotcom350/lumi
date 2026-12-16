/** Browser engine facts the player and the glass effects depend on. */
const ua = typeof navigator === "undefined" ? "" : navigator.userAgent;

/** iPad / iPhone (iPadOS Safari reports itself as a Mac with touch). */
export const isAppleTouch = /iPad|iPhone|iPod/.test(ua) || (typeof navigator !== "undefined" && navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

/** Safari, and every browser on iPad/iPhone (Chrome there is WebKit: "CriOS", no "Chrome/"). */
export const isWebKit = isAppleTouch || (/AppleWebKit/.test(ua) && !/Chrome\/|Chromium|Edg\/|Android/.test(ua));

/** WebKit only plays video it can fetch by byte ranges, so it gets HLS (its native format). */
export const prefersHls = isWebKit;

export const isChromium = !isWebKit && /Chrome\/|Chromium/.test(ua);

let volumeSettable: boolean | null = null;

/** iOS/iPadOS ignore HTMLMediaElement.volume (only the hardware buttons change it): mute instead. */
export function canSetVolume(): boolean {
  if (volumeSettable != null) return volumeSettable;
  try {
    const probe = document.createElement("audio");
    probe.volume = 0.5;
    volumeSettable = Math.abs(probe.volume - 0.5) < 0.01 && !isAppleTouch;
  } catch {
    volumeSettable = false;
  }
  return volumeSettable;
}
