import { AlertCircle, Mic, MicOff, Moon } from "lucide-react";
import { AnimatePresence, motion, useReducedMotion, useSpring } from "motion/react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { Glass, GlassButton } from "@/components/glass/Glass";
import { api, authedUrl } from "@/lib/api";
import { isNight } from "@/lib/appearance";
import { t } from "@/lib/i18n";
import { noEmoji } from "@/lib/utils";
import { mediaPlaying, panelGivesWayTo, useDisplay } from "@/lib/store";
import type { AssistantPhase, Lang } from "@/lib/types";

import { runLive } from "./live";
import { useNightNow } from "./NightControl";
import { supportedWakeWords, WAKE_LABELS } from "./wake/detector";
import { voiceListener } from "./wake/listener";

const ACTIVE: AssistantPhase[] = ["listening", "processing", "speaking", "responded", "error"];

/** Full-screen-aware overlay with the glass orb, transcript and reply. */
export function AssistantOverlay({ lang }: { lang: Lang }) {
  const assistant = useDisplay((s) => s.assistant);
  const levels = useDisplay((s) => s.levels);
  const panel = useDisplay((s) => s.panel);
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    if (ACTIVE.includes(assistant.state)) {
      setVisible(true);
      // Done states fade quickly; the others too after a while, in case the state is stale
      // (a display reloaded in the middle of a command never reports it finished).
      const after = assistant.state === "error" ? 3500 : assistant.state === "responded" ? 5000 : 30000;
      const id = window.setTimeout(() => setVisible(false), after);
      return () => clearTimeout(id);
    } else {
      const id = window.setTimeout(() => setVisible(false), 1200);
      return () => clearTimeout(id);
    }
  }, [assistant.state, assistant.ts]);

  const level = assistant.state === "listening" ? levels.mic : assistant.state === "speaking" ? levels.assistant : 0;
  const caption =
    assistant.state === "listening" ? t(lang, "listening") : assistant.state === "processing" ? assistant.transcript || t(lang, "thinking") : assistant.reply || assistant.message;

  return (
    <AnimatePresence>
      {visible && assistant.state !== "error" && !panel && (
        <motion.div
          className="pointer-events-none fixed inset-x-0 bottom-0 z-[66] flex flex-col items-center gap-4 pb-[max(1.5rem,env(safe-area-inset-bottom))]"
          initial={{ opacity: 0, y: 40 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: 40 }}
          transition={{ type: "spring", stiffness: 240, damping: 28 }}
          role="status"
          aria-live="polite"
        >
          <div
            className="absolute inset-x-0 bottom-0 -z-10 h-[45vh] bg-gradient-to-t from-black/45 to-transparent backdrop-blur-xl"
            style={{ maskImage: "linear-gradient(to top, black 55%, transparent)", WebkitMaskImage: "linear-gradient(to top, black 55%, transparent)" }}
          />
          {caption && (
            <Glass strong className="pointer-events-auto max-w-[min(44rem,calc(100vw-2rem))] rounded-[1.75rem] px-6 py-4 text-center text-[clamp(1.05rem,2.6vmin,1.6rem)] font-medium leading-snug text-white">
              {assistant.state === "speaking" || assistant.state === "responded" ? (
                <>
                  {assistant.transcript && <span className="mb-1 block text-[0.8em] font-normal text-white/60">“{assistant.transcript}”</span>}
                  {caption}
                </>
              ) : (
                caption
              )}
            </Glass>
          )}
          <Orb phase={assistant.state} level={level} />
        </motion.div>
      )}
      {visible && assistant.state === "error" && (
        <motion.div
          className="fixed left-1/2 top-[max(1rem,env(safe-area-inset-top))] z-50 -translate-x-1/2"
          initial={{ opacity: 0, y: -20 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: -20 }}
          role="alert"
        >
          <Glass strong className="flex items-center gap-2 rounded-full px-4 py-2.5 text-sm font-medium text-white">
            <AlertCircle className="h-4 w-4 text-[#ff9f0a]" /> {assistant.message || "Something went wrong"}
          </Glass>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

/** Liquid glass orb. Scale/glow follow the real audio level of the current phase. */
export function Orb({ phase, level }: { phase: AssistantPhase; level: number }) {
  const reduced = useReducedMotion();
  const scale = useSpring(1, { stiffness: 300, damping: 18 });
  useEffect(() => {
    scale.set(1 + (reduced ? 0 : Math.min(1, level) * 0.35));
  }, [level, reduced, scale]);

  const palette: Record<string, [string, string, string]> = {
    listening: ["#5ac8fa", "#0a84ff", "#64d2ff"],
    processing: ["#bf5af2", "#5e5ce6", "#64d2ff"],
    speaking: ["#ff375f", "#bf5af2", "#ff9f0a"],
    responded: ["#30d158", "#64d2ff", "#5e5ce6"],
  };
  const [a, b, c] = palette[phase] ?? palette.listening;
  const size = "clamp(5.5rem, 16vmin, 9rem)";
  return (
    <motion.div className="relative" style={{ width: size, height: size, scale }}>
      <motion.div
        className="absolute inset-[-35%] rounded-full blur-2xl"
        style={{ background: `radial-gradient(circle, ${a}88, transparent 65%)` }}
        animate={reduced ? undefined : { opacity: [0.6, 1, 0.6] }}
        transition={{ duration: 2.4, repeat: Infinity }}
      />
      <motion.div
        className="absolute inset-0 rounded-full"
        style={{ background: `conic-gradient(from 0deg, ${a}, ${b}, ${c}, ${a})` }}
        animate={reduced ? undefined : { rotate: 360 }}
        transition={{ duration: phase === "processing" ? 2.2 : 8, repeat: Infinity, ease: "linear" }}
      />
      <div
        className="absolute inset-[6%] rounded-full"
        style={{
          background: "radial-gradient(70% 60% at 35% 28%, rgb(255 255 255 / .85), rgb(255 255 255 / .18) 45%, rgb(255 255 255 / .04) 70%)",
          boxShadow: "inset 0 2px 6px rgb(255 255 255 / .6), inset 0 -10px 24px rgb(0 0 0 / .25), 0 18px 40px -10px rgb(0 0 0 / .5)",
          backdropFilter: "blur(10px) saturate(160%)",
        }}
      />
    </motion.div>
  );
}

/**
 * Tap-to-talk. Uses the device agent's microphone when one is online (echo-cancelled
 * far-field mic), otherwise the browser microphone: the always-open wake word stream when
 * it runs, else a one-off recording (phones, tablets, desktops).
 */
export function TalkButton({ lang, send }: { lang: Lang; send: (msg: unknown) => void }) {
  const device = useDisplay((s) => s.device);
  const media = useDisplay((s) => s.media);
  const micMuted = useDisplay((s) => s.micMuted);
  const phase = useDisplay((s) => s.assistant.state);
  const wake = useDisplay((s) => s.wake);
  const words = useDisplay((s) => s.settings?.voice.wake_words);
  const notify = useDisplay((s) => s.notify);
  const set = useDisplay((s) => s.set);
  const recording = useRef<{ stop: () => void } | null>(null);

  const agentVoice = !!(media?.agent_online && media.capabilities?.voice);
  const busy = phase === "listening" || phase === "processing" || phase === "speaking";
  const wakeLabel = WAKE_LABELS[supportedWakeWords(words ?? [])[0] ?? "hey_jarvis"];

  const setLevel = useCallback((key: "mic" | "assistant", value: number) => {
    set({ levels: { ...useDisplay.getState().levels, [key]: value } });
  }, [set]);

  const start = useCallback(async () => {
    if (!device) return;
    if (activeCommand) return activeCommand.stop();
    if (recording.current) {
      recording.current.stop();
      return;
    }
    if (agentVoice) {
      if (micMuted) return notify(t(lang, "micMuted"));
      try {
        await api.post(`/api/devices/${device.id}/listen`);
      } catch (e) {
        notify((e as Error).message, "error");
      }
      return;
    }
    // The wake word stream owns the microphone: record from it (this tap also unlocks it on iOS).
    voiceListener.unlock();
    if (voiceListener.owned && (await voiceListener.ready())) return runCommand(device.id, send, {});
    if (!navigator.mediaDevices?.getUserMedia) {
      notify("Microphone requires HTTPS on this device", "error");
      return;
    }
    try {
      useDisplay.getState().set({ talk: "listening" });
      const reply = await recordUtterance(device.id, send, (v) => setLevel("mic", v), (r) => (recording.current = r));
      recording.current = null;
      if (reply?.audio_url) {
        useDisplay.getState().set({ talk: "speaking" });
        await playReply(reply.audio_url, send, (v) => setLevel("assistant", v));
      }
      useDisplay.getState().set({ talk: "off" });
      send({ type: "assistant_state", state: "idle" });
    } catch (e) {
      recording.current = null;
      useDisplay.getState().set({ talk: "off" });
      send({ type: "assistant_state", state: "idle" });
      const err = e as Error;
      notify(err.name === "NotAllowedError" ? "Microphone permission denied" : err.message, "error");
    }
  }, [device, agentVoice, micMuted, notify, lang, send, setLevel]);

  const nightNow = useNightNow();
  const asleep = nightNow && useDisplay.getState().settings?.appearance.night_mic_off !== false;
  // A wave of the hand (gestures): start a conversation, as the name would.
  useEffect(() => {
    const go = () => {
      if (useDisplay.getState().talk === "off" && !recording.current) void start();
    };
    window.addEventListener("lumi:talk", go);
    return () => window.removeEventListener("lumi:talk", go);
  }, [start]);

  const listening = !agentVoice && wake === "listening" && !asleep;
  const needsTap = !agentVoice && (wake === "needs-tap" || wake === "denied");
  const es = lang === "es";
  const label =
    micMuted && agentVoice
      ? t(lang, "micMuted")
      : asleep
        ? es
          ? "Micrófono dormido (modo noche): no responde al nombre, toca para hablar"
          : "Microphone asleep (night mode): tap to talk"
        : listening
          ? `${t(lang, "talk")} · ${t(lang, "wakeOn")} “${wakeLabel}”`
          : t(lang, "talk");

  return (
    <div className="relative">
      <GlassButton label={label} size="md" active={busy} onClick={start} className="text-white">
        {micMuted && agentVoice ? <MicOff className="h-6 w-6 text-[#ff453a]" /> : <Mic className="h-6 w-6" />}
      </GlassButton>
      {/* Green, breathing: it answers to its name. Moon: asleep for the night (a tap still talks).
          Orange: the microphone needs a tap (or permission) first. */}
      {listening && (
        <span aria-hidden className="pointer-events-none absolute right-0.5 top-0.5 grid h-3.5 w-3.5 place-items-center">
          <span className="absolute h-full w-full animate-ping rounded-full bg-[#30d158]/60" />
          <span className="h-2.5 w-2.5 rounded-full bg-[#30d158] ring-2 ring-black/30" />
        </span>
      )}
      {asleep && !agentVoice && (
        <span aria-hidden className="pointer-events-none absolute -right-1 -top-1 grid h-6 w-6 place-items-center rounded-full bg-indigo-500 ring-2 ring-black/30">
          <Moon className="h-3.5 w-3.5 fill-white text-white" />
        </span>
      )}
      {needsTap && !asleep && (
        <span aria-hidden className="pointer-events-none absolute right-1 top-1 h-2.5 w-2.5 rounded-full bg-[#ff9f0a] ring-2 ring-black/30" />
      )}
    </div>
  );
}

/**
 * Browser wake word for displays without a device agent: keeps the microphone open while
 * Lumi is on screen and starts a command when "Hey Jarvis" (or another enabled word) is heard.
 * Detection runs on the display itself (openWakeWord in WebAssembly); no audio leaves it
 * until the wake word is heard.
 */
export function WakeWord({ lang, send }: { lang: Lang; send: (msg: unknown) => void }) {
  const device = useDisplay((s) => s.device);
  const voice = useDisplay((s) => s.settings?.voice);
  const chime = useDisplay((s) => s.settings?.audio.activation_sound ?? true);
  const micMuted = useDisplay((s) => s.micMuted);
  const agentVoice = useDisplay((s) => !!(s.media?.agent_online && s.media.capabilities?.voice));
  const set = useDisplay((s) => s.set);
  const notify = useDisplay((s) => s.notify);
  const announced = useRef<string>("");

  const wakeName = (voice?.wake_name ?? "").trim();
  const verify = voice?.wake_verify !== false;
  const wordsKey = supportedWakeWords(voice?.wake_words ?? []).join(",");
  const words = useMemo(() => (wordsKey ? (wordsKey.split(",") as ReturnType<typeof supportedWakeWords>) : []), [wordsKey]);
  // Music or a video in the room drowns part of “Hey Jarvis”: a little more sensitive while it plays.
  const playing = useDisplay((s) => mediaPlaying(s.media));
  const base = 1 - (voice?.wake_sensitivity ?? 0.5);
  const threshold = Math.round((playing ? Math.max(0.2, Math.min(base, base * 0.7)) : base) * 100) / 100;
  // Night mode with "microphone sleeps at night": no wake word until morning (a tap still talks).
  const appearance = useDisplay((s) => s.settings?.appearance);
  const [nightNow, setNightNow] = useState(() => !!appearance && isNight(appearance));
  useEffect(() => {
    if (!appearance) return;
    const check = () => setNightNow(isNight(appearance));
    check();
    const id = window.setInterval(check, 20_000);
    return () => clearInterval(id);
  }, [appearance]);
  const micSleeps = nightNow && appearance?.night_mic_off !== false;
  const enabled = !!device && !!voice && voice.display_wake_word !== false && device.config.mic_enabled !== false && !micMuted && !agentVoice && (words.length > 0 || !!wakeName);
  // At night the stream stays open (a tap still talks through the live conversation), deaf to the name.
  useEffect(() => voiceListener.setAsleep(micSleeps), [micSleeps]);
  const label = [...(wakeName ? [wakeName] : []), ...words.map((w) => WAKE_LABELS[w])].map((w) => `“${w}”`).join(" / ");

  useEffect(() => voiceListener.subscribe((wake) => set({ wake })), [set]);

  useEffect(() => {
    if (enabled) void voiceListener.start({ words, threshold });
    else voiceListener.stop();
  }, [enabled, words, threshold]);
  useEffect(() => () => voiceListener.stop(), []);

  useEffect(() => {
    voiceListener.onReport = (event) => send({ type: "wake", ...event });
    voiceListener.onWake = (word) => {
      const id = useDisplay.getState().device?.id;
      if (!id || checking) return;
      // With music on, the recognizer mostly hears the music and says no: trust the detector then.
      if (!verify || mediaPlaying(useDisplay.getState().media)) return void runCommand(id, send, { wakeWord: word, chime });
      // Confirm with the server's speech recognizer: a click, a key or the TV is not "Alexa".
      const heardAt = performance.now();
      checking = true;
      void wakeCheck(id, voiceListener.recentWav(1800), word)
        .then((r) => {
          if (r?.match) void runCommand(id, send, { wakeWord: word, chime, prerollMs: Math.min(1800, performance.now() - heardAt + 200) });
        })
        .finally(() => (checking = false));
    };
    voiceListener.onPhrase = (wav, phraseMs) => {
      const id = useDisplay.getState().device?.id;
      if (!id || checking || activeCommand || commandRunning) return;
      const endedAt = performance.now();
      checking = true;
      void wakeCheck(id, wav)
        .then((r) => {
          if (!r?.match) return;
          // "Lumi, pon música": Gemini hears the whole phrase (it understands it better than the quick
          // check). "Lumi": a chime, then listen, keeping what was said while the name was checked.
          const rest = !!r.rest?.trim();
          const since = performance.now() - endedAt;
          void runCommand(id, send, { wakeWord: "name", chime: chime && !rest, prerollMs: Math.min(4800, rest ? phraseMs + since : since) });
        })
        .finally(() => (checking = false));
    };
  }, [send, chime, verify]);

  useEffect(() => voiceListener.setPhraseSpotting(enabled && !!wakeName), [enabled, wakeName]);

  // Music on: a voice rising over it lowers the music for a few seconds, so the name (said again,
  // or the rest of it) is heard clearly by the detectors.
  useEffect(() => {
    voiceListener.setMusic(enabled && playing);
    if (!enabled || !playing) return;
    let id = 0;
    voiceListener.onLoud = () => {
      set({ hush: true });
      clearTimeout(id);
      id = window.setTimeout(() => set({ hush: false }), 4000);
    };
    return () => {
      voiceListener.onLoud = null;
      clearTimeout(id);
      set({ hush: false });
    };
  }, [enabled, playing, set]);

  // One hint per state, so you know whether the display is listening.
  const status = useDisplay((s) => s.wake);
  useEffect(() => {
    if (!enabled || announced.current === status) return;
    if (status === "listening") notify(`${t(lang, "wakeOn")} ${label}`);
    else if (status === "needs-tap") notify(`${t(lang, "wakeTap")} ${label}`);
    else if (status === "denied") notify(`${t(lang, "wakeDenied")} ${label}`, "error");
    else return;
    announced.current = status;
  }, [status, enabled, lang, label, notify]);

  return null;
}

let activeCommand: { stop: () => void } | null = null;
let checking = false;

/** Ask the server whether a clip is the wake name (or confirms the built-in `word`). */
async function wakeCheck(deviceId: string, wav: Blob, word?: string): Promise<{ match: boolean; rest?: string } | null> {
  const form = new FormData();
  form.append("file", wav, "wake.wav");
  if (word) form.append("word", word);
  try {
    return await api.post<{ match: boolean; rest?: string }>(`/api/assistant/${deviceId}/wake-check`, form);
  } catch {
    return word ? { match: true } : null; // server unreachable: trust the wake word model, not a name
  }
}
let commandRunning = false;
const MAX_TURNS = 8;

interface Reply {
  reply?: string | null;
  audio_url?: string;
  expects_reply?: boolean;
  /** "Gracias", "para", "eso es todo": the conversation is over after this reply. */
  end?: boolean;
  actions?: { tool: string; args?: Record<string, unknown>; result?: { ok?: boolean } }[];
}

const PLAY_TOOLS = new Set(["play_music", "play_playlist", "play_youtube", "play_radio"]);

/** Music or a video is (about to be) playing: the next words heard are likely to come from it. */
function mediaOn(reply: Reply) {
  const started = reply.actions?.some((a) => a.result?.ok !== false && (PLAY_TOOLS.has(a.tool) || (a.tool === "night_mode" && a.args?.on) || (a.tool === "media_control" && /play|resume/.test(String(a.args?.action)))));
  return !!started || mediaPlaying(useDisplay.getState().media);
}

/**
 * A spoken conversation through the open browser microphone: record, send, play the reply, and
 * keep listening a few seconds for your answer (longer after a question) without the wake word.
 * With music or a video playing it only keeps listening after a question, and the server is told
 * which turns came without the wake word, so it can ignore words that weren't meant for Lumi.
 */
async function runCommand(deviceId: string, send: (msg: unknown) => void, opts: { wakeWord?: string; chime?: boolean; text?: string; prerollMs?: number }) {
  if (activeCommand || commandRunning) return;
  commandRunning = true;
  // No wake word while this display records, thinks or speaks (its own reply must not trigger it).
  // Decided locally: a stale server state (page reloaded mid-reply) must not mute the display.
  voiceListener.setDetecting(false);
  const { set, notify } = useDisplay.getState();
  const setLevel = (key: "mic" | "assistant", value: number) => set({ levels: { ...useDisplay.getState().levels, [key]: value } });
  try {
    // Live conversation (Gemini Live) unless the classic assistant is chosen; falls back to it.
    if (useDisplay.getState().settings?.voice.conversation_mode !== "classic") {
      send({ type: "assistant_state", state: "listening", ...(opts.wakeWord ? { wake_word: opts.wakeWord } : {}) });
      if (opts.chime && opts.wakeWord) voiceListener.chime();
      const live = await runLive({
        prerollMs: opts.prerollMs ?? (opts.wakeWord ? 160 : 0),
        text: opts.text,
        register: (h) => (activeCommand = h),
        onFail: (reason) => send({ type: "wake", event: "live_fallback", reason }),
      });
      activeCommand = null;
      if (live) return;
      opts = { ...opts, chime: false }; // already chimed
    }
    let expects = false;
    for (let turn = 0; turn < MAX_TURNS; turn++) {
      const first = turn === 0;
      set({ talk: "listening" });
      send({ type: "assistant_state", state: "listening", ...(first && opts.wakeWord ? { wake_word: opts.wakeWord } : {}) });
      if (opts.chime && (first ? !!opts.wakeWord : expects)) voiceListener.chime();
      const endSilenceMs = useDisplay.getState().settings?.voice.end_silence_ms ?? 1300;
      const rec = voiceListener.record({
        // After the wake word keep the last 0.16 s (people run straight into the command) and let the
        // chime and the end of "…vis" pass before waiting for the command to start.
        prerollMs: first && opts.wakeWord ? 160 : 0,
        endpoint: first
          ? opts.wakeWord
            ? { ignoreMs: 400, noSpeechMs: 5000, endSilenceMs }
            : { endSilenceMs }
          : { ignoreMs: expects ? 400 : 200, noSpeechMs: expects ? 8000 : 4000, endSilenceMs },
        onLevel: (v) => setLevel("mic", v),
      });
      activeCommand = rec;
      const { wav } = await rec.done;
      activeCommand = null;
      if (!wav) break; // nobody spoke: the conversation is over
      set({ talk: "thinking" });
      const form = new FormData();
      form.append("file", wav, "speech.wav");
      if (!first) form.append("follow_up", "true");
      const reply = await api.post<Reply>(`/api/assistant/${deviceId}/utterance`, form);
      reply?.actions?.forEach((a) => panelGivesWayTo(a.tool));
      if (reply?.audio_url) {
        set({ talk: "speaking" });
        await playReply(reply.audio_url, send, (v) => setLevel("assistant", v), reply.reply ?? "");
      }
      if (reply?.end) break;
      const followUp = useDisplay.getState().settings?.voice.follow_up !== false && voiceListener.live;
      // No reply: noise, or words that weren't for Lumi (a video, people talking). End quietly.
      expects = !!reply?.expects_reply;
      // Off: only its name starts a new request; an answer to its question needs no name.
      if (!reply?.reply || (!followUp && !(expects && voiceListener.live))) break;
      if (!expects && mediaOn(reply)) break;
    }
    send({ type: "assistant_state", state: "idle" });
  } catch (e) {
    activeCommand = null;
    send({ type: "assistant_state", state: "idle" });
    notify((e as Error).message, "error");
  } finally {
    set({ talk: "off" });
    commandRunning = false;
    voiceListener.setDetecting(true);
  }
}

const END_OF_SPEECH_MS = 1300;

async function recordUtterance(
  deviceId: string,
  send: (msg: unknown) => void,
  onLevel: (v: number) => void,
  register: (r: { stop: () => void }) => void,
): Promise<{ audio_url?: string } | null> {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
  const ctx = new AudioContext();
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 1024;
  ctx.createMediaStreamSource(stream).connect(analyser);
  const mime = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4"].find((m) => MediaRecorder.isTypeSupported(m)) ?? "";
  const recorder = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
  const chunks: Blob[] = [];
  recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data);
  send({ type: "assistant_state", state: "listening" });

  const done = new Promise<void>((resolve) => (recorder.onstop = () => resolve()));
  recorder.start(250);
  register({ stop: () => recorder.state !== "inactive" && recorder.stop() });

  // Energy VAD on the real input: stop after a short silence following speech
  // (pauses inside a sentence are 0.3–0.6 s; people thinking mid-sentence pause longer).
  const buf = new Float32Array(analyser.fftSize);
  let floor = -1;
  let speech = false;
  let silentSince = 0;
  const started = performance.now();
  const endMs = useDisplay.getState().settings?.voice.end_silence_ms ?? END_OF_SPEECH_MS;
  const timer = window.setInterval(() => {
    analyser.getFloatTimeDomainData(buf);
    let sum = 0;
    for (const s of buf) sum += s * s;
    const rms = Math.sqrt(sum / buf.length);
    const lvl = Math.max(0, Math.min(1, (20 * Math.log10(rms + 1e-9) + 60) / 60));
    onLevel(lvl);
    if (floor < 0) floor = lvl;
    if (!speech) floor = floor * 0.9 + lvl * 0.1;
    const now = performance.now();
    if (lvl > floor + (speech ? 0.07 : 0.12)) {
      speech = true;
      silentSince = now;
    }
    if ((speech && now - silentSince > endMs) || now - started > 20000 || (!speech && now - started > 4500)) {
      if (recorder.state !== "inactive") recorder.stop();
    }
  }, 70);

  await done;
  clearInterval(timer);
  stream.getTracks().forEach((tr) => tr.stop());
  await ctx.close();
  onLevel(0);
  if (!speech || chunks.length === 0) return null;

  const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" });
  const form = new FormData();
  form.append("file", blob, `speech.${blob.type.includes("mp4") ? "m4a" : blob.type.includes("ogg") ? "ogg" : "webm"}`);
  return api.post<{ audio_url?: string }>(`/api/assistant/${deviceId}/utterance`, form);
}

/** The first part of `text`, in proportion to how much of its audio has played (captions, word lighting). */
export function spokenPart(text: string, fraction: number): string {
  const words = noEmoji(text).split(/\s+/).filter(Boolean);
  return words.slice(0, Math.round(words.length * Math.max(0, Math.min(1, fraction)))).join(" ");
}

async function playReply(path: string, send: (msg: unknown) => void, onLevel: (v: number) => void, text = "") {
  send({ type: "assistant_state", state: "speaking" });
  const { set } = useDisplay.getState();
  const turn = useDisplay.getState().speech.turn + 1;
  const progress = (fraction: number, paused: boolean) =>
    set({ speech: { text: spokenPart(text, fraction), turn, progress: fraction, paused } });
  progress(0, false);
  // Through the always-on microphone's audio context when there is one: it needs no tap.
  try {
    if (await voiceListener.playClip(authedUrl(path), onLevel, progress, (ctl) => set({ speechCtl: ctl }))) return;
  } catch {
    /* fall back to an <audio> element */
  }
  const audio = new Audio(authedUrl(path));
  const ctx = new AudioContext();
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 512;
  const src = ctx.createMediaElementSource(audio);
  src.connect(analyser);
  analyser.connect(ctx.destination);
  const buf = new Float32Array(analyser.fftSize);
  const timer = window.setInterval(() => {
    analyser.getFloatTimeDomainData(buf);
    let sum = 0;
    for (const s of buf) sum += s * s;
    onLevel(Math.max(0, Math.min(1, (20 * Math.log10(Math.sqrt(sum / buf.length) + 1e-9) + 60) / 60)));
    if (audio.duration) progress(audio.currentTime / audio.duration, audio.paused && !audio.ended);
  }, 60);
  set({
    speechCtl: {
      pause: () => audio.pause(),
      resume: () => void audio.play().catch(() => undefined),
      seek: (fraction: number) => {
        if (audio.duration) audio.currentTime = fraction * audio.duration;
      },
      stop: () => {
        audio.pause();
        audio.dispatchEvent(new Event("ended"));
      },
    },
  });
  try {
    await audio.play();
    await new Promise<void>((resolve) => {
      audio.onended = () => resolve();
      audio.onerror = () => resolve();
    });
  } catch (e) {
    // iOS: playback not started by a tap. The reply is still on screen; say how to hear the next ones.
    if ((e as Error).name !== "NotAllowedError") throw e;
    const { notify, settings } = useDisplay.getState();
    notify(t(settings?.general.language, "tapToHear"));
  } finally {
    clearInterval(timer);
    onLevel(0);
    progress(1, false);
    set({ speechCtl: null });
    await ctx.close().catch(() => undefined);
  }
}
