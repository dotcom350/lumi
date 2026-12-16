/** Reconnecting WebSocket with exponential backoff and heartbeat. */
export type SocketStatus = "connecting" | "open" | "closed" | "unauthorized";

export class RealtimeSocket {
  private ws: WebSocket | null = null;
  private retry = 0;
  private timer: number | undefined;
  private heartbeat: number | undefined;
  private stopped = false;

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
    const ws = new WebSocket(this.url());
    this.ws = ws;
    ws.onopen = () => {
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
      clearInterval(this.heartbeat);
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

export function wsUrl(path: string, token: string) {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${location.host}${path}?token=${encodeURIComponent(token)}`;
}
