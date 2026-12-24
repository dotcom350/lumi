/**
 * Hand gestures from the camera, turned into display actions.
 *
 * The tracker hands over, per video frame, each hand's 21 landmarks (MediaPipe: 0 wrist, 1–4 thumb,
 * 5–8 index, 9–12 middle, 13–16 ring, 17–20 pinky; x/y 0–1 of the camera image) and the gesture the
 * model recognised. This file has no DOM or camera in it: `GestureInterpreter` is a state machine
 * fed with frames, so it can be tested.
 *
 *   one finger up            a pointer at the index fingertip (or the middle of the hand)
 *   pinch                    thumb and index together: tap; pinch and move up or down: scroll
 *   two fingers up           move the hand up or down to scroll, smoothly
 *   open hand, still         play / pause the music
 *   open hand, swipe         next (to your right) or previous (to your left)
 *   wave (hand side to side) wake the assistant, as if you had said its name
 *   both hands open          pause everything
 *   thumb up / down          volume up / down (keeps going while held)
 *   fist, held               back (never closes a reading or a chart)
 *   index + pinky, held      night mode on / off
 */

export interface Landmark {
  x: number;
  y: number;
  z?: number;
}

export interface Hand {
  landmarks: Landmark[];
  /** The model's gesture: "Open_Palm", "Pointing_Up", "Victory", "Thumb_Up", "Thumb_Down", "Closed_Fist", "ILoveYou", "None". */
  gesture: string;
  score: number;
}

export type Pose = "point" | "two" | "open" | "fist" | "thumb_up" | "thumb_down" | "rock" | "other";

export type GestureEvent =
  | { type: "click"; x: number; y: number }
  | { type: "scroll"; dy: number }
  | { type: "toggle" }
  | { type: "next" }
  | { type: "previous" }
  | { type: "pause_all" }
  | { type: "volume"; step: 1 | -1 }
  | { type: "back" }
  | { type: "night" }
  | { type: "wake" };

/** A hold in progress, for the ring that fills on screen until it acts. */
export interface HoldState {
  kind: "toggle" | "pause_all" | "back" | "night" | "press" | "drag";
  /** 0 … 1 (acts at 1). */
  progress: number;
  /** Where to draw it, 0–1 of the screen. */
  x: number;
  y: number;
}

export interface CursorState {
  /** 0–1 of the screen (already mirrored: move your hand right, the cursor goes right). */
  x: number;
  y: number;
  visible: boolean;
  /** The thumb is tucked in: a tap is happening. */
  pressing: boolean;
  /** Scrolling with two fingers. */
  scrolling: boolean;
  /** 0 thumb and index apart … 1 pinched. */
  pinch?: number;
}

const dist = (a: Landmark, b: Landmark) => Math.hypot(a.x - b.x, a.y - b.y);

/** A finger is out when its tip is clearly farther from the wrist than its middle joint. */
function extended(lm: Landmark[], tip: number, pip: number) {
  return dist(lm[tip], lm[0]) > dist(lm[pip], lm[0]) * 1.12;
}

export function pose(hand: Hand): Pose {
  const g = hand.score >= 0.6 ? hand.gesture : "None";
  if (g === "Thumb_Up") return "thumb_up";
  if (g === "Thumb_Down") return "thumb_down";
  if (g === "ILoveYou") return "rock";
  const lm = hand.landmarks;
  if (lm.length < 21) return "other";
  const index = extended(lm, 8, 6);
  const middle = extended(lm, 12, 10);
  const ring = extended(lm, 16, 14);
  const pinky = extended(lm, 20, 18);
  // Thumb and index tip together (index not curled into the palm): the cursor's pinch.
  // (up to past the pinch's let-go distance, so letting go still reads as pointing and taps)
  if (dist(lm[4], lm[8]) / size(lm) < 0.5 && dist(lm[8], lm[0]) > dist(lm[5], lm[0])) return "point";
  if (index && middle && ring && pinky) return "open";
  if (index && middle && !ring && !pinky) return "two";
  if (index && !middle && !ring && !pinky) return "point";
  if (index && !middle && !ring && pinky) return "rock";
  if (!index && !middle && !ring && !pinky) return g === "Closed_Fist" || g === "None" ? "fist" : "other";
  if (g === "Open_Palm") return "open";
  if (g === "Victory") return "two";
  if (g === "Pointing_Up") return "point";
  return "other";
}

/** Hand size (wrist to middle knuckle): distances are measured in it, so near and far hands agree. */
function size(lm: Landmark[]) {
  return Math.max(0.02, dist(lm[0], lm[9]));
}

/** Camera to screen: mirrored, and the middle of the image fills the screen (no reaching to its edges). */
export function toScreen(p: Landmark): { x: number; y: number } {
  const clamp = (v: number) => Math.max(0, Math.min(1, v));
  return { x: clamp((1 - p.x - 0.18) / 0.64), y: clamp((p.y - 0.12) / 0.6) };
}

/** The 1€ filter: steady when the hand is still, quick when it moves. */
export class OneEuro {
  private x: number | null = null;
  private dx = 0;
  private t = 0;
  constructor(private minCutoff = 1.2, private beta = 6, private dCutoff = 1) {}
  private static alpha(cutoff: number, dt: number) {
    const tau = 1 / (2 * Math.PI * cutoff);
    return 1 / (1 + tau / dt);
  }
  filter(v: number, tMs: number): number {
    if (this.x == null) {
      this.x = v;
      this.t = tMs;
      return v;
    }
    const dt = Math.max(1e-3, (tMs - this.t) / 1000);
    this.t = tMs;
    const d = (v - this.x) / dt;
    this.dx += OneEuro.alpha(this.dCutoff, dt) * (d - this.dx);
    const cutoff = this.minCutoff + this.beta * Math.abs(this.dx);
    this.x += OneEuro.alpha(cutoff, dt) * (v - this.x);
    return this.x;
  }
  reset() {
    this.x = null;
    this.dx = 0;
  }
}

// Play / pause by hand only after it is held there a good while (a ring fills meanwhile): a hand
// passing by, or raised to wave, mustn't stop the music.
const HOLD_DEFAULT_MS = 2000; // (each display can choose: GestureInterpreter.holdMs)
const HOLD_SHOW_MS = 350; // the ring appears once a hold has lasted this long
const HOLD_FIST_MS = 900;
const HOLD_THUMB_MS = 450;
const THUMB_REPEAT_MS = 650;
const SWIPE_WINDOW_MS = 320;
const SWIPE_MIN = 0.2; // of the camera's width
const SWIPE_CONFIRM_MS = 300; // a swipe waits this long: if the hand turns back, it was a wave
const WAVE_LEG = 0.035; // each side-to-side movement of a wave, at least (of the camera's width)
const WAVE_TURNS = 2; // direction changes…
const WAVE_MS = 1600; // …within this long
const STILL_MAX = 0.045; // how much an open hand may drift and still count as held still
const COOLDOWN_MS = 1200;
const POSE_SETTLE_MS = 120; // a pose must last this long before it counts (no flicker between poses)
const PINCH_IN = 0.26; // thumb tip to index tip, in hand sizes: pinched…
const PINCH_OUT = 0.42; // …and let go
const DRAG_START = 0.035; // a pinch that moves this far (of the screen) scrolls instead of tapping
// Rest the fingertip on something for a second: it's pressed, like a finger on glass. On a button
// that's a tap; on a slider or something that scrolls, it holds on and follows the finger until
// the finger rests again.
const DWELL_MS = 1000;
const DWELL_SHOW_MS = 250; // the ring around the fingertip appears after this
const DWELL_RADIUS = 0.022; // of the screen: steadier than this counts as resting
const DWELL_REARM = 0.05; // after a press, the finger moves this far before the next one
const PRESS_MOVE = 0.02; // a press that moves this far is a drag
const PRESS_RELEASE_MS = 700; // a drag ends when the finger rests this long
const PRESS_IDLE_MS = 2000; // a press that never moves lets go after this

export class GestureInterpreter {
  /** Where the pointer sits: the index fingertip, or the middle of the hand (steadier). */
  anchor: "index" | "palm" = "index";
  /** How long an open hand (or both) is held still to play / pause. */
  holdMs = HOLD_DEFAULT_MS;
  cursor: CursorState = { x: 0.5, y: 0.5, visible: false, pressing: false, scrolling: false };
  /** The hold being made, if any. */
  hold: HoldState | null = null;
  private stillFrom: { t: number; x: number; y: number } | null = null;
  /** Whether a fingertip press at this point (0–1 of the screen) holds on to drag, rather than tap. */
  canDrag: (x: number, y: number) => boolean = () => false;
  private dwell: { t: number; x: number; y: number } | null = null;
  private dwellArmed = true;
  private press: { x: number; y: number; lastY: number; moved: boolean; still: { t: number; x: number; y: number } } | null = null;

  private fx = new OneEuro();
  private fy = new OneEuro();
  private pinch: { x: number; y: number; lastY: number; dragging: boolean } | null = null;
  private trail: { t: number; x: number; y: number }[] = []; // the pointer's last moments
  private palm: { t: number; x: number; y: number }[] = []; // open hand centre (camera, mirrored)
  private poseNow: Pose | "none" = "none";
  private poseSince = 0;
  private candidate: Pose | "none" = "none";
  private candidateSince = 0;
  private fired = new Set<string>(); // holds already acted on, until the pose changes
  private lastAction = -Infinity;
  private lastSwipe = -Infinity;
  private pendingSwipe: { dir: 1 | -1; t: number } | null = null;
  private lastWave = -Infinity;
  private thumbRepeat = 0;
  private scrollY: number | null = null;
  private lastSeen = -Infinity;

  /** One video frame; returns what happened (the cursor is in `this.cursor`). */
  frame(hands: Hand[], t: number): GestureEvent[] {
    const out: GestureEvent[] = [];
    if (hands.length) this.lastSeen = t;
    this.hold = null;

    // Two open hands: pause everything.
    if (hands.length >= 2 && hands.every((h) => pose(h) === "open")) {
      this.settle("both", t);
      this.showHold("both", "pause_all", t, this.holdMs, toScreen({ x: (hands[0].landmarks[9].x + hands[1].landmarks[9].x) / 2, y: (hands[0].landmarks[9].y + hands[1].landmarks[9].y) / 2 }));
      this.stillFrom = null;
      if (this.held("both", t, this.holdMs)) out.push({ type: "pause_all" });
      this.hideCursor();
      return out;
    }

    const hand = this.main(hands);
    const p = hand ? pose(hand) : "none";
    this.settle(p, t);
    const now = this.poseNow;

    // One finger up: cursor
    if (now === "point" && hand) {
      const lm = hand.landmarks;
      const at = toScreen(this.anchor === "index" ? lm[8] : { x: (lm[5].x + lm[9].x) / 2, y: (lm[5].y + lm[9].y) / 2 });
      const x = this.fx.filter(at.x, t);
      const y = this.fy.filter(at.y, t);
      this.trail.push({ t, x, y });
      while (this.trail.length && t - this.trail[0].t > 600) this.trail.shift();
      const ratio = dist(lm[4], lm[8]) / size(lm);
      const pinched = this.pinch ? ratio < PINCH_OUT : ratio < PINCH_IN;
      if (pinched && !this.pinch) {
        // Pinching pulls the fingertip towards the thumb: the tap goes where it pointed just before.
        const before = this.trail.find((h) => t - h.t <= 220) ?? { x, y };
        this.pinch = { x: before.x, y: before.y, lastY: y, dragging: false };
      }
      if (pinched && this.pinch) {
        // Pinch and move: scroll, like dragging the page with a finger.
        if (!this.pinch.dragging && Math.abs(y - this.pinch.y) > DRAG_START) this.pinch.dragging = true;
        if (this.pinch.dragging && Math.abs(y - this.pinch.lastY) > 0.002) out.push({ type: "scroll", dy: y - this.pinch.lastY });
        this.pinch.lastY = y;
      }
      if (!pinched && this.pinch) {
        // Let go without moving: a tap, where the pinch began.
        if (!this.pinch.dragging) out.push({ type: "click", x: this.pinch.x, y: this.pinch.y });
        this.pinch = null;
      }
      if (pinched) {
        // a pinch is its own press: no resting press on top of it, nor right after
        this.press = null;
        this.dwell = { t, x, y };
        this.dwellArmed = false;
      } else this.rest(x, y, t, out);
      this.cursor = {
        x,
        y,
        visible: true,
        pressing: pinched || !!this.press,
        scrolling: !!this.pinch?.dragging || !!this.press?.moved,
        pinch: Math.max(0, Math.min(1, (PINCH_OUT + 0.15 - ratio) / (PINCH_OUT + 0.15 - PINCH_IN))),
      };
    } else if (now === "two" && hand) {
      // Two fingers: scroll, the hand's vertical movement, in screen heights.
      const mid = toScreen({ x: (hand.landmarks[8].x + hand.landmarks[12].x) / 2, y: (hand.landmarks[8].y + hand.landmarks[12].y) / 2 });
      const y = this.fy.filter(mid.y, t);
      const x = this.fx.filter(mid.x, t);
      if (this.scrollY != null) {
        const dy = y - this.scrollY;
        if (Math.abs(dy) > 0.002) out.push({ type: "scroll", dy });
      }
      this.scrollY = y;
      this.cursor = { x, y, visible: true, pressing: false, scrolling: true };
    } else if (now !== "none" || t - this.lastSeen > 250) {
      this.hideCursor();
    }
    if (now !== "two") this.scrollY = null;
    if (now !== "point") {
      // The pose changed mid-pinch (letting go can look like it for a moment): still a tap.
      if (this.pinch && !this.pinch.dragging) out.push({ type: "click", x: this.pinch.x, y: this.pinch.y });
      this.pinch = null;
      this.press = null;
      this.dwell = null;
      this.dwellArmed = true;
    }

    // Open hand: swipe, or held still to play / pause
    if (now === "open" && hand) {
      const c = hand.landmarks[9];
      this.palm.push({ t, x: 1 - c.x, y: c.y });
      while (this.palm.length && t - this.palm[0].t > WAVE_MS) this.palm.shift();

      // A wave: the hand goes side to side a few times.
      const turns = waveTurns(this.palm);
      if (turns >= WAVE_TURNS && t - this.lastWave > 3000) {
        out.push({ type: "wake" });
        this.lastWave = t;
        this.lastAction = t;
        this.pendingSwipe = null;
        this.fired.add("open");
        this.palm = [];
      }

      // A swipe: one long, quick movement (confirmed a moment later: a wave turns back).
      const recent = this.palm.filter((s) => t - s.t <= SWIPE_WINDOW_MS);
      if (!this.pendingSwipe && recent.length >= 3 && t - this.lastSwipe > COOLDOWN_MS && t - this.lastWave > COOLDOWN_MS) {
        const dx = recent[recent.length - 1].x - recent[0].x;
        const dy = recent[recent.length - 1].y - recent[0].y;
        if (Math.abs(dx) > SWIPE_MIN && Math.abs(dy) < Math.abs(dx) * 0.7) this.pendingSwipe = { dir: dx > 0 ? 1 : -1, t };
      }
      if (this.pendingSwipe && t - this.pendingSwipe.t >= SWIPE_CONFIRM_MS) {
        const after = this.palm.filter((s) => s.t >= this.pendingSwipe!.t);
        const d = this.pendingSwipe.dir;
        const peak = d > 0 ? Math.max(...after.map((s) => s.x)) : Math.min(...after.map((s) => s.x));
        const back = after.length > 1 && (peak - after[after.length - 1].x) * d > WAVE_LEG;
        if (!back) {
          out.push({ type: this.pendingSwipe.dir > 0 ? "next" : "previous" });
          this.lastSwipe = t;
          this.lastAction = t;
          this.fired.add("open");
          this.palm = [];
        }
        this.pendingSwipe = null;
      }
      // Held still: the hold counts from when the hand stopped moving (any movement starts it over).
      const at = this.palm[this.palm.length - 1] ?? { t, x: 1 - c.x, y: c.y }; // (just cleared by a swipe or wave)
      const busy = !!this.pendingSwipe || t - this.lastSwipe <= COOLDOWN_MS || t - this.lastWave <= COOLDOWN_MS || t - this.lastAction < COOLDOWN_MS;
      if (busy || !this.stillFrom || Math.hypot(at.x - this.stillFrom.x, at.y - this.stillFrom.y) > STILL_MAX) this.stillFrom = { t, x: at.x, y: at.y };
      const heldFor = t - this.stillFrom.t;
      if (!this.fired.has("open")) {
        if (heldFor >= this.holdMs) {
          out.push({ type: "toggle" });
          this.fired.add("open");
          this.lastAction = t;
        } else if (heldFor >= HOLD_SHOW_MS) {
          const where = toScreen(c);
          this.hold = { kind: "toggle", progress: heldFor / this.holdMs, x: where.x, y: where.y };
        }
      }
    } else {
      this.palm = [];
      this.pendingSwipe = null;
      this.stillFrom = null;
    }

    // Thumb up / down: volume, repeating while held
    if ((now === "thumb_up" || now === "thumb_down") && t - this.poseSince >= HOLD_THUMB_MS && t - this.thumbRepeat >= THUMB_REPEAT_MS) {
      this.thumbRepeat = t;
      out.push({ type: "volume", step: now === "thumb_up" ? 1 : -1 });
    }

    // Fist held: back
    if (now === "fist" && hand) this.showHold("fist", "back", t, HOLD_FIST_MS, toScreen(hand.landmarks[9]));
    if (now === "rock" && hand) this.showHold("rock", "night", t, HOLD_FIST_MS, toScreen(hand.landmarks[9]));
    if (now === "fist" && this.held("fist", t, HOLD_FIST_MS)) out.push({ type: "back" });

    // Index and little finger held: night mode on / off
    if (now === "rock" && this.held("rock", t, HOLD_FIST_MS)) out.push({ type: "night" });

    return out;
  }

  /** With two hands up, the one that is doing something (pointing first), else the bigger (nearer) one. */
  private main(hands: Hand[]): Hand | null {
    if (!hands.length) return null;
    const rank = (h: Hand) => ({ point: 3, two: 2 } as Record<string, number>)[pose(h)] ?? 0;
    return [...hands].sort((a, b) => rank(b) - rank(a) || size(b.landmarks) - size(a.landmarks))[0];
  }

  /** A pose counts once it has lasted POSE_SETTLE_MS (the model flickers between poses for a frame). */
  private settle(p: Pose | "none" | "both", t: number) {
    const q = p as Pose | "none";
    if (q !== this.candidate) {
      this.candidate = q;
      this.candidateSince = t;
    }
    if (q !== this.poseNow && t - this.candidateSince >= POSE_SETTLE_MS) {
      this.poseNow = q;
      this.poseSince = t;
      this.fired.clear();
      if (q !== "point" && q !== "two") {
        this.fx.reset();
        this.fy.reset();
      }
    }
  }

  /** True once, when the current pose has been held `ms` (and not too soon after another action). */
  /** The fingertip resting: a press (tap, or hold on and drag), and letting go of it. */
  private rest(x: number, y: number, t: number, out: GestureEvent[]) {
    const p = this.press;
    if (p) {
      if (Math.hypot(x - p.x, y - p.y) > PRESS_MOVE) p.moved = true;
      if (p.moved && Math.abs(y - p.lastY) > 0.002) out.push({ type: "scroll", dy: y - p.lastY });
      p.lastY = y;
      if (Math.hypot(x - p.still.x, y - p.still.y) > DWELL_RADIUS) p.still = { t, x, y };
      const stillFor = t - p.still.t;
      if ((p.moved && stillFor >= PRESS_RELEASE_MS) || (!p.moved && stillFor >= PRESS_IDLE_MS)) {
        this.press = null;
        this.dwell = { t, x, y };
        this.dwellArmed = false;
      } else this.hold = { kind: "drag", progress: 1, x, y };
      return;
    }
    const d = this.dwell ? Math.hypot(x - this.dwell.x, y - this.dwell.y) : Infinity;
    if (!this.dwellArmed) {
      if (d > DWELL_REARM) {
        this.dwellArmed = true;
        this.dwell = { t, x, y };
      }
      return;
    }
    if (d > DWELL_RADIUS) {
      this.dwell = { t, x, y };
      return;
    }
    const held = t - this.dwell!.t;
    const at = this.dwell!;
    if (held >= DWELL_MS) {
      this.dwellArmed = false;
      if (this.canDrag(at.x, at.y)) this.press = { x, y, lastY: y, moved: false, still: { t, x, y } };
      else out.push({ type: "click", x: at.x, y: at.y });
    } else if (held >= DWELL_SHOW_MS) this.hold = { kind: "press", progress: held / DWELL_MS, x: at.x, y: at.y };
  }

  private showHold(name: string, kind: HoldState["kind"], t: number, ms: number, at: { x: number; y: number }) {
    if (this.fired.has(name) || t - this.lastAction < COOLDOWN_MS) return;
    const since = t - this.poseSince;
    if (since >= HOLD_SHOW_MS * Math.min(1, ms / this.holdMs) && since < ms) this.hold = { kind, progress: since / ms, x: at.x, y: at.y };
  }

  private held(name: string, t: number, ms: number) {
    if ((this.poseNow as string) !== name || this.fired.has(name)) return false;
    if (t - this.poseSince < ms || t - this.lastAction < COOLDOWN_MS) return false;
    this.fired.add(name);
    this.lastAction = t;
    return true;
  }

  private hideCursor() {
    if (this.cursor.visible) this.cursor = { ...this.cursor, visible: false, pressing: false, scrolling: false };
  }
}

/** How many times the hand changed direction side to side, counting movements of at least WAVE_LEG. */
export function waveTurns(samples: { x: number }[]): number {
  if (!samples.length) return 0;
  let turns = 0;
  let dir = 0;
  let lo = samples[0].x;
  let hi = samples[0].x;
  let extreme = samples[0].x;
  for (const { x } of samples) {
    if (dir === 0) {
      lo = Math.min(lo, x);
      hi = Math.max(hi, x);
      if (x - lo > WAVE_LEG) [dir, extreme] = [1, x];
      else if (hi - x > WAVE_LEG) [dir, extreme] = [-1, x];
    } else if (dir > 0) {
      if (x > extreme) extreme = x;
      else if (extreme - x > WAVE_LEG) [dir, extreme, turns] = [-1, x, turns + 1];
    } else {
      if (x < extreme) extreme = x;
      else if (x - extreme > WAVE_LEG) [dir, extreme, turns] = [1, x, turns + 1];
    }
  }
  return turns;
}

/** 0 thumb and index apart … 1 touching (for drawing). */
export function pinchAmount(hand: Hand): number {
  const lm = hand.landmarks;
  if (lm.length < 21) return 0;
  const ratio = dist(lm[4], lm[8]) / size(lm);
  return Math.max(0, Math.min(1, (0.57 - ratio) / 0.31));
}
