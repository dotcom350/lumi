/**
 * Live spoken conversation (Gemini Live), like a voice call: the microphone streams to the
 * server the whole time, Gemini decides when you finished, its voice streams back as it is
 * generated, and talking over it interrupts it. Tools (music, timers, volume…) run on the server.
 *
 * The conversation ends after a while with nobody talking (never while you are talking or
 * pausing mid-sentence), when the mic button is tapped, or right after a reply that started
 * music or a video (its sound would be heard as speech).
 */
import { tokens } from "@/lib/api";
import { wsUrl } from "@/lib/socket";
import { mediaPlaying, panelGivesWayTo, useDisplay } from "@/lib/store";

import { voiceListener } from "./wake/listener";
import { noiseFloor } from "./wake/pcm";
import { PcmPlayer } from "./wake/player";

const IDLE_MS = 10000; // nobody speaks after a reply: the conversation is over
const QUESTION_IDLE_MS = 15000; // …longer when the reply asked something
const THINKING_AFTER_MS = 450; // you stopped talking this long ago and no answer yet: it's thinking
const NO_ANSWER_MS = 6000; // Gemini took the sound for noise, not a request: back to listening
const CONNECT_MS = 6000;
// Continuous conversation, but not forever: once this long has passed since Lumi last answered, voices in
// the room (you reading aloud, talking to someone) no longer keep it open, and its name is needed again.
const FOLLOW_MAX_MS = 30000;
const ECHO_TAIL_MS = 350; // the room still rings with Lumi's voice a moment after it stops
const BARGE_IN_MARGIN = 0.15; // ~9 dB over the echo: someone is talking over Lumi
const PLAY_TOOLS = new Set(["play_music", "play_playlist", "play_youtube", "play_radio", "media_control"]);

type ServerMsg =
  | { type: "ready"; model: string; rate: number }
  | { type: "heard" | "said"; text: string }
  | { type: "interrupted" | "end_conversation" }
  | { type: "turn_complete"; final?: boolean }
  | { type: "action"; tool: string; ok?: boolean }
  | { type: "error"; message: string };

export interface LiveHandle {
  stop: () => void;
}

/**
 * Runs one live conversation. Resolves `false` if it could not start (no key, no network),
 * so the caller can fall back to the classic assistant; `true` once it has ended.
 * `text`: a request already understood (said together with the wake name), asked at once.
 */
export async function runLive(opts: {
  prerollMs?: number;
  text?: string;
  register: (h: LiveHandle | null) => void;
  /** Why it couldn't start (sent to the server log). */
  onFail?: (reason: string) => void;
}): Promise<boolean> {
  const ctx = await voiceListener.resume();
  const token = tokens.display();
  if (!ctx || !token) {
    opts.onFail?.(!token ? "no token" : `audio ${voiceListener.audioState}`);
    return false;
  }
  const { set } = useDisplay.getState();
  const setLevel = (key: "mic" | "assistant", value: number) => set({ levels: { ...useDisplay.getState().levels, [key]: value } });

  let sock: WebSocket | null = null;
  let ready = false;
  let player: PcmPlayer | null = null;
  const queued: ArrayBuffer[] = [];

  // Local voice activity, so the conversation never times out while you are talking or
  // pausing mid-sentence, and the orb shows "thinking" once you stop.
  let micLevel = 0;
  const quiet: number[] = [];
  let talking = false;
  let lastVoice = 0;
  let onVoiceStart = () => {};
  let echoUntil = 0;
  let echoLevel = -1;
  let loudRun = 0;
  let bargeIn = false;

  // Microphone first: what you say while the session opens is buffered, then sent.
  const stopMic = voiceListener.tap((pcm, lvl) => {
    micLevel = lvl;
    const playing = !!player?.playing && !player.isPaused; // paused: you can talk freely
    const floor = quiet.length > 5 ? noiseFloor(quiet) : 0.25;
    if (!playing && lvl > floor + (talking ? 0.07 : 0.12)) {
      lastVoice = performance.now();
      if (!talking) {
        talking = true;
        onVoiceStart();
      }
    } else if (!playing) {
      quiet.push(lvl);
      if (quiet.length > 40) quiet.shift();
    }
    // Echo guard: while (and just after) Lumi speaks, the microphone also hears Lumi. Its own
    // words must not reach Gemini as if you had said them; you talking over it (clearly louder
    // than the echo) still does, so it can be interrupted.
    const now = performance.now();
    if (playing) echoUntil = now + ECHO_TAIL_MS;
    let pass = true;
    if (now < echoUntil && !bargeIn) {
      echoLevel = echoLevel < 0 ? lvl : echoLevel * 0.9 + lvl * 0.1;
      loudRun = lvl > echoLevel + BARGE_IN_MARGIN ? loudRun + 1 : 0;
      if (loudRun >= 3) bargeIn = true; // ~0.25 s well above the echo: it's you
      else pass = false;
    }
    if (!playing && now >= echoUntil) {
      bargeIn = false;
      echoLevel = -1;
      loudRun = 0;
    }
    const bytes = pass
      ? (pcm.buffer.slice(pcm.byteOffset, pcm.byteOffset + pcm.byteLength) as ArrayBuffer)
      : new ArrayBuffer(pcm.byteLength); // silence keeps the stream's timing
    if (ready && sock?.readyState === WebSocket.OPEN) sock.send(bytes);
    else if (!ready) queued.push(bytes);
  }, opts.prerollMs ?? 0);

  let rate = 24000;
  let why = "";
  // One retry: a socket that fails at once (a network blip, a stale connection) usually works next time.
  const connect = (): Promise<WebSocket | null> => {
    const started = performance.now();
    const w = new WebSocket(wsUrl("/ws/assistant/live", token));
    w.binaryType = "arraybuffer";
    return new Promise((resolve) => {
      const done = (ok: boolean, reason: string) => {
        clearTimeout(timer);
        if (!ok) why = `${reason} after ${Math.round(performance.now() - started)} ms (state ${w.readyState}, ctx ${ctx.sampleRate} Hz)`;
        resolve(ok ? w : null);
      };
      const timer = window.setTimeout(() => done(false, w.readyState === WebSocket.OPEN ? "no ready" : "connect timeout"), CONNECT_MS);
      w.onmessage = (e) => {
        if (typeof e.data !== "string") return;
        const msg = JSON.parse(e.data) as ServerMsg;
        if (msg.type === "ready") rate = msg.rate || rate;
        done(msg.type === "ready", `server said ${msg.type}${"message" in msg ? `: ${String((msg as { message?: string }).message)}` : ""}`);
      };
      w.onerror = () => done(false, "socket error");
      w.onclose = (e) => done(false, `closed ${e.code}${e.reason ? ` ${e.reason}` : ""}`);
    });
  };
  let conn = await connect();
  if (!conn) {
    const first = why;
    conn = await connect();
    if (!conn) why = `${first}; retry: ${why}`;
  }
  sock = conn;
  if (!conn) {
    opts.onFail?.(why);
    stopMic();
    return false;
  }
  const ws = conn;
  // Said together with the name ("Lumi, pon música"): already understood, ask it right away.
  if (opts.text) ws.send(JSON.stringify({ type: "text", text: opts.text }));
  else queued.forEach((b) => ws.send(b));
  queued.length = 0;
  ready = true;

  const out = new PcmPlayer(ctx, rate);
  player = out;
  let ended = false;
  let replyText = "";
  let answering = !!opts.text; // a request is pending: wait for the answer, don't time out
  let answeringSince = performance.now();
  let startedMedia = false;
  let closing = false; // the user said they're done: end once the goodbye has been said
  let idleFor = IDLE_MS;
  let idleSince = performance.now();
  let lastReply = performance.now(); // when its last answer finished playing (or the conversation began)
  let finish!: () => void;
  const over = new Promise<void>((r) => (finish = r));

  // Captions and word lighting follow the voice, not the (faster) arrival of its text: each piece of
  // text is pinned to how much audio had arrived with it, and shown once that much has been heard.
  let marks: { at: number; text: string }[] = [];
  let shown = "";
  const speak = (text: string, newTurn = false) => {
    const sp = useDisplay.getState().speech;
    if (!newTurn && text === sp.text && sp.paused === out.isPaused) return;
    set({ speech: { text, turn: sp.turn + (newTurn ? 1 : 0), progress: null, paused: out.isPaused } });
  };
  set({
    speechCtl: {
      pause: () => {
        out.pause();
        speak(shown);
      },
      resume: () => {
        out.resume();
        speak(shown);
      },
      stop: () => {
        out.flush();
        echoUntil = 0;
        speak(shown);
      },
    },
  });

  const end = () => {
    if (ended) return;
    ended = true;
    set({ speechCtl: null, speech: { ...useDisplay.getState().speech, paused: false } });
    clearInterval(tick);
    stopMic();
    out.close();
    setLevel("mic", 0);
    setLevel("assistant", 0);
    if (ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "end" }));
      ws.close();
    }
    opts.register(null);
    finish();
  };
  opts.register({ stop: end });

  const waitFor = (ms: number) => {
    idleFor = ms;
    idleSince = performance.now();
  };
  const expectAnswer = () => {
    answering = true;
    answeringSince = performance.now();
  };
  onVoiceStart = () => {
    if (!out.playing) set({ talk: "listening" });
  };

  // One clock for the meters, "thinking" and the end of the conversation.
  const tick = window.setInterval(() => {
    const now = performance.now();
    if (marks.length) {
      const heardUpTo = out.playedSeconds + 0.12;
      let text = shown;
      for (const m of marks) if (m.at <= heardUpTo) text = m.text;
      if (!out.playing) text = marks[marks.length - 1].text;
      if (text !== shown) {
        shown = text;
        speak(text);
      }
    }
    setLevel("mic", out.playing ? 0 : micLevel);
    setLevel("assistant", out.level());
    if (talking && now - lastVoice > THINKING_AFTER_MS) {
      talking = false;
      if (!out.playing) {
        expectAnswer();
        set({ talk: "thinking" });
      }
    }
    if (answering && !out.playing && !talking && now - answeringSince > NO_ANSWER_MS) {
      answering = false; // it took the sound for noise: no answer is coming
      set({ talk: "listening" });
    }
    // Never end while its voice plays, nor (for a while after its last answer) while you talk or it is
    // about to answer; past FOLLOW_MAX_MS only a real answer keeps the conversation going.
    if (out.playing) idleSince = now;
    else if ((talking || answering) && now - lastReply < FOLLOW_MAX_MS) idleSince = now;
    else if (now - idleSince > idleFor || now - lastReply > FOLLOW_MAX_MS + idleFor) end();
  }, 70);

  set({ talk: opts.text ? "thinking" : "listening" });

  ws.onmessage = (e) => {
    if (e.data instanceof ArrayBuffer) {
      out.push(e.data);
      set({ talk: "speaking" });
      return;
    }
    const msg = JSON.parse(e.data) as ServerMsg;
    switch (msg.type) {
      case "heard":
        replyText = "";
        if (marks.length) {
          marks = []; // a new exchange: its reply starts from the first word
          shown = "";
        }
        expectAnswer();
        break;
      case "said":
        replyText = msg.text;
        if (!marks.length) speak("", true);
        marks.push({ at: out.pushedSeconds, text: msg.text });
        answeringSince = performance.now();
        break;
      case "interrupted":
        out.flush(); // you talked over the reply: stop it and listen
        echoUntil = 0; // no more echo: everything you say goes through
        set({ talk: "listening" });
        break;
      case "action":
        panelGivesWayTo(msg.tool);
        answeringSince = performance.now();
        if (msg.ok !== false && PLAY_TOOLS.has(msg.tool)) startedMedia = true;
        break;
      case "end_conversation":
        closing = true;
        // The goodbye ("¡De nada!") may come before or after this: end once it has played, or if none comes.
        window.setTimeout(() => void out.idle().then(end), replyText ? 2500 : 3500);
        break;
      case "turn_complete":
        if (closing && replyText && msg.final !== false) return void out.idle().then(end);
        // A turn that only called a tool, or a filler before one, isn't the answer: it follows.
        if (!replyText || msg.final === false) {
          answeringSince = performance.now();
          if (msg.final === false) replyText = "";
          break;
        }
        void out.idle().then(() => {
          if (ended) return;
          lastReply = performance.now();
          answering = false;
          set({ talk: "listening" });
          const asked = /[?¿]\s*$/.test(replyText.trim());
          replyText = "";
          // Music or a video it just started would be heard as speech: end, unless it asked something.
          if (startedMedia && !asked) return end();
          // "Keep listening after replies" off: only its name starts a new request, unless it asked something.
          if (!asked && useDisplay.getState().settings?.voice.follow_up === false) return end();
          startedMedia = false;
          waitFor(asked ? QUESTION_IDLE_MS : mediaPlaying(useDisplay.getState().media) ? IDLE_MS / 2 : IDLE_MS);
        });
        break;
      case "error":
        useDisplay.getState().notify(msg.message, "error");
        end();
        break;
    }
  };
  ws.onclose = () => void out.idle().then(end);

  await over;
  set({ talk: "off" });
  return true;
}
