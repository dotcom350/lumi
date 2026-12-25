/** Reconnecting WebSocket with exponential backoff and heartbeat. */
export type SocketStatus = "connecting" | "open" | "closed" | "unauthorized";

export class RealtimeSocket {
  private ws: WebSocket | null = null;
  private retry = 0;
  private timer: number | undefined;
  private heartbeat: number | undefined;
  private stopped = false;
  private opening: number | undefined;
  private attempts = 0;
  private reported = 0;

  constructor(
    private url: () => string,
    private onMessage: (msg: any) => void,
    private onStatus: (s: SocketStatus) => void,
  ) {}

  start() {
    this.stopped = false;
    this.connect();
    window.addEventListener("online", this.kick);
    document.addEventListener("visibilitychange", this.kick);
  }

  stop() {
    this.stopped = true;
    window.removeEventListener("online", this.kick);
    document.removeEventListener("visibilitychange", this.kick);
    clearTimeout(this.timer);
    clearTimeout(this.opening);
    clearInterval(this.heartbeat);
    this.ws?.close();
  }

  send(msg: unknown) {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(msg));
  }

  private kick = () => {
    if (document.visibilityState === "visible" && (!this.ws || this.ws.readyState === WebSocket.CLOSED)) {
      clearTimeout(this.timer);
      this.retry = 0;
      this.connect();
    }
  };

  private connect() {
    if (this.stopped) return;
    this.onStatus("connecting");
    this.attempts++;
    let ws: WebSocket;
    try {
      ws = new WebSocket(this.url());
    } catch (e) {
      report("ws-throw", { attempts: this.attempts, error: String(e) });
      this.timer = window.setTimeout(() => this.connect(), 5_000);
      return;
    }
    this.ws = ws;
    // A connection attempt that never opens nor fails would leave the display waiting forever.
    clearTimeout(this.opening);
    this.opening = window.setTimeout(() => {
      if (this.ws !== ws || ws.readyState !== WebSocket.CONNECTING) return;
      if (this.reported < 5) {
        this.reported++;
        report("ws-stuck", { attempts: this.attempts, state: ws.readyState });
      }
      ws.onclose = null;
      ws.close();
      this.ws = null;
      this.timer = window.setTimeout(() => this.connect(), 1_000);
    }, OPEN_TIMEOUT_MS);
    ws.onopen = () => {
      clearTimeout(this.opening);
      if (this.attempts > 1) report("ws-open", { attempts: this.attempts });
      this.attempts = 0;
      this.retry = 0;
      this.onStatus("open");
      clearInterval(this.heartbeat);
      this.heartbeat = window.setInterval(() => this.send({ type: "ping" }), 25_000);
    };
    ws.onmessage = (ev) => {
      try {
        this.onMessage(JSON.parse(ev.data));
      } catch {
        /* ignore malformed */
      }
    };
    ws.onclose = (ev) => {
      clearTimeout(this.opening);
      clearInterval(this.heartbeat);
      if (this.attempts >= 3 && this.reported < 5) {
        this.reported++;
        report("ws-closed", { attempts: this.attempts, code: ev.code });
      }
      if (this.stopped) return;
      if (ev.code === 4401) {
        this.onStatus("unauthorized");
        return;
      }
      this.onStatus("closed");
      const delay = Math.min(30_000, 500 * 2 ** this.retry++) * (0.75 + Math.random() * 0.5);
      this.timer = window.setTimeout(() => this.connect(), delay);
    };
  }
}

const OPEN_TIMEOUT_MS = 10_000;

/**
 * Tell the server that the live connection fails, by the one path that still works then: a plain
 * page request, which the web server logs (GET /?lumi-diag=...). Never throws.
 */
export function report(event: string, data: Record<string, unknown> = {}): void {
  try {
    const nav = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming | undefined;
    const q = new URLSearchParams({
      "lumi-diag": event,
      ...Object.fromEntries(Object.entries(data).map(([k, v]) => [k, String(v)])),
      proto: nav?.nextHopProtocol ?? "",
      online: String(navigator.onLine),
      visible: document.visibilityState,
    });
    void fetch(`/?${q}`, { cache: "no-store" }).catch(() => {});
  } catch {
    /* diagnostics only */
  }
}

export function wsUrl(path: string, token: string) {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${location.host}${path}?token=${encodeURIComponent(token)}`;
}
