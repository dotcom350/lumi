import { describe, expect, it } from "vitest";

import { GestureInterpreter, type Hand, pose } from "@/display/gestures/hands";

/** A synthetic hand: which fingers are out (index, middle, ring, pinky), the thumb out or tucked, where. */
function hand(fingers: [boolean, boolean, boolean, boolean], opts: { thumb?: "out" | "in" | "pinch"; dx?: number; dy?: number; gesture?: string } = {}): Hand {
  const dx = opts.dx ?? 0;
  const dy = opts.dy ?? 0;
  const pt = (x: number, y: number) => ({ x: 0.5 + x + dx, y: y + dy });
  const lm = [pt(0, 0.8)];
  // thumb 1–4
  lm.push(pt(-0.05, 0.75), pt(-0.09, 0.7), pt(-0.12, 0.66));
  lm.push(opts.thumb === "in" ? pt(-0.04, 0.6) : opts.thumb === "pinch" ? pt(-0.035, 0.51) : pt(-0.16, 0.62));
  [-0.04, 0, 0.04, 0.08].forEach((x, i) => {
    const out = fingers[i];
    lm.push(pt(x, 0.65), pt(x, out ? 0.58 : 0.6), pt(x, out ? 0.54 : 0.66), pt(x, out ? 0.5 : 0.68));
  });
  return { landmarks: lm, gesture: opts.gesture ?? "None", score: 0.9 };
}
const OPEN: [boolean, boolean, boolean, boolean] = [true, true, true, true];
const POINT: [boolean, boolean, boolean, boolean] = [true, false, false, false];
const TWO: [boolean, boolean, boolean, boolean] = [true, true, false, false];

function run(g: GestureInterpreter, frames: (t: number) => Hand[], from: number, to: number, step = 50) {
  const events = [];
  for (let t = from; t <= to; t += step) events.push(...g.frame(frames(t), t));
  return events.map((e) => e.type);
}

describe("hand poses", () => {
  it("reads the fingers", () => {
    expect(pose(hand(OPEN))).toBe("open");
    expect(pose(hand(POINT))).toBe("point");
    expect(pose(hand(TWO))).toBe("two");
    expect(pose(hand([false, false, false, false]))).toBe("fist");
    expect(pose(hand([false, false, false, false], { gesture: "Thumb_Up" }))).toBe("thumb_up");
  });
});

describe("gestures", () => {
  it("an open hand held still plays / pauses, once", () => {
    const g = new GestureInterpreter();
    expect(run(g, () => [hand(OPEN)], 0, 1800)).toEqual([]); // not yet: held 2 seconds by default
    expect(g.hold?.kind).toBe("toggle");
    expect(g.hold!.progress).toBeGreaterThan(0.8);
    expect(run(g, () => [hand(OPEN)], 1850, 6000)).toEqual(["toggle"]);
  });

  it("the play / pause hold time can be changed", () => {
    const g = new GestureInterpreter();
    g.holdMs = 1000;
    expect(run(g, () => [hand(OPEN)], 0, 1400)).toEqual(["toggle"]);
  });

  it("a swipe skips, and isn't also a pause", () => {
    const g = new GestureInterpreter();
    const events = run(g, (t) => [hand(OPEN, { dx: t < 400 ? 0 : -Math.min(0.3, (t - 400) / 1000) })], 0, 1300);
    expect(events).toEqual(["next"]); // the hand moves to the user's right (mirrored)
  });

  it("waving wakes the assistant, and isn't a swipe or a pause", () => {
    const g = new GestureInterpreter();
    const events = run(g, (t) => [hand(OPEN, { dx: 0.08 * Math.sin(t / 110) })], 0, 2000);
    expect(events).toEqual(["wake"]);
  });

  it("pointing moves a cursor; a pinch taps where it began", () => {
    const g = new GestureInterpreter();
    run(g, () => [hand(POINT)], 0, 400);
    expect(g.cursor.visible).toBe(true);
    expect(run(g, () => [hand(POINT, { thumb: "pinch" })], 450, 700)).toEqual([]);
    expect(g.cursor.pressing).toBe(true);
    expect(run(g, () => [hand(POINT)], 750, 900)).toEqual(["click"]);
  });

  it("pinch and move scrolls instead of tapping", () => {
    const g = new GestureInterpreter();
    run(g, () => [hand(POINT)], 0, 400);
    const moving = run(g, (t) => [hand(POINT, { thumb: "pinch", dy: -(t - 450) / 2000 })], 450, 1200);
    expect(moving.filter((e) => e === "scroll").length).toBeGreaterThan(3);
    expect(run(g, () => [hand(POINT, { dy: -0.375 })], 1250, 1400)).not.toContain("click");
  });

  it("resting the fingertip a second taps, once, until it moves on", () => {
    const g = new GestureInterpreter();
    expect(run(g, () => [hand(POINT)], 0, 900)).toEqual([]);
    expect(g.hold?.kind).toBe("press");
    expect(run(g, () => [hand(POINT)], 950, 3000)).toEqual(["click"]);
    // moved somewhere else and resting again: another tap
    expect(run(g, () => [hand(POINT, { dx: 0.1 })], 3050, 4600)).toEqual(["click"]);
  });

  it("resting on something that drags holds on: it follows the finger, and lets go when it rests", () => {
    const g = new GestureInterpreter();
    g.canDrag = () => true;
    run(g, () => [hand(POINT)], 0, 1400);
    expect(g.cursor.pressing).toBe(true);
    const moving = run(g, (t) => [hand(POINT, { dy: -(t - 1450) / 3000 })], 1450, 2050);
    expect(moving.length).toBeGreaterThan(3);
    expect(moving.every((e) => e === "scroll")).toBe(true);
    expect(run(g, () => [hand(POINT, { dy: -0.2 })], 2100, 3000)).not.toContain("click");
    expect(g.cursor.pressing).toBe(false);
  });

  it("letting go of a pinch taps even if the hand stops reading as pointing", () => {
    const g = new GestureInterpreter();
    run(g, () => [hand(POINT)], 0, 300);
    run(g, () => [hand(POINT, { thumb: "pinch" })], 350, 600);
    expect(run(g, () => [hand([false, false, false, false])], 650, 900)).toContain("click");
  });

  it("two fingers scroll", () => {
    const g = new GestureInterpreter();
    const events = run(g, (t) => [hand(TWO, { dy: -t / 4000 })], 0, 800);
    expect(events.filter((e) => e === "scroll").length).toBeGreaterThan(3);
  });

  it("two open hands pause everything", () => {
    const g = new GestureInterpreter();
    expect(run(g, () => [hand(OPEN, { dx: -0.2 }), hand(OPEN, { dx: 0.2 })], 0, 3800)).toEqual(["pause_all"]);
  });

  it("index and little finger held toggle night mode, once", () => {
    const g = new GestureInterpreter();
    expect(run(g, () => [hand([true, false, false, true])], 0, 3000)).toEqual(["night"]);
  });

  it("a thumb up keeps raising the volume", () => {
    const g = new GestureInterpreter();
    const events = run(g, () => [hand([false, false, false, false], { gesture: "Thumb_Up" })], 0, 2000);
    expect(events.filter((e) => e === "volume").length).toBe(3);
  });
});
