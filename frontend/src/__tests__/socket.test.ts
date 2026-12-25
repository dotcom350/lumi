import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { RealtimeSocket } from "@/lib/socket";

class FakeWs {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static all: FakeWs[] = [];
  readyState = 0;
  onopen: (() => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  constructor(public url: string) {
    FakeWs.all.push(this);
  }
  send() {}
  close() {
    this.readyState = 3;
  }
  open() {
    this.readyState = 1;
    this.onopen?.();
  }
}

describe("RealtimeSocket", () => {
  const fetchMock = vi.fn((_url: string, _init?: RequestInit) => Promise.resolve(new Response("")));
  beforeEach(() => {
    vi.useFakeTimers();
    FakeWs.all = [];
    vi.stubGlobal("WebSocket", FakeWs);
    vi.stubGlobal("fetch", fetchMock);
    fetchMock.mockClear();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("gives up on an attempt that never opens, retries and reports it", () => {
    const status: string[] = [];
    const s = new RealtimeSocket(() => "wss://x/ws", () => {}, (st) => status.push(st));
    s.start();
    expect(FakeWs.all).toHaveLength(1);
    vi.advanceTimersByTime(9_000);
    expect(FakeWs.all).toHaveLength(1);
    vi.advanceTimersByTime(2_500);
    expect(FakeWs.all).toHaveLength(2);
    expect(FakeWs.all[0].readyState).toBe(3);
    expect(String(fetchMock.mock.calls[0][0])).toContain("lumi-diag=ws-stuck");
    FakeWs.all[1].open();
    expect(status.at(-1)).toBe("open");
    expect(String(fetchMock.mock.calls.at(-1)![0])).toContain("lumi-diag=ws-open");
    vi.advanceTimersByTime(60_000);
    expect(FakeWs.all).toHaveLength(2);
    s.stop();
  });

  it("does not report a connection that opens at once", () => {
    const s = new RealtimeSocket(() => "wss://x/ws", () => {}, () => {});
    s.start();
    FakeWs.all[0].open();
    vi.advanceTimersByTime(30_000);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(FakeWs.all).toHaveLength(1);
    s.stop();
  });
});
