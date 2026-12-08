/** The paired phone's events from the backend: WS /phone/events/stream (PhoneEventFrame), reconnecting. */
import type { PhoneEventFrame } from "../../contracts";
import { toWs } from "../../config";
import { nullLogger, type Logger } from "../../lib/log";
import type { LinkStatus, PhoneEventsStream, Unsubscribe } from "../ports";
import { reconnectingSocket, type SocketFactory } from "./httpAdapters";

const defaultSocket: SocketFactory = (url) => new WebSocket(url);

const FRAME_TYPES: ReadonlySet<string> = new Set(["event", "lane", "stats"]);

export class WsPhoneEvents implements PhoneEventsStream {
  constructor(
    private readonly baseUrl: string,
    private readonly socketFactory: SocketFactory = defaultSocket,
    private readonly log: Logger = nullLogger,
  ) {}

  subscribe(onFrame: (frame: PhoneEventFrame) => void, onStatus?: (s: LinkStatus) => void): Unsubscribe {
    return reconnectingSocket(
      `${toWs(this.baseUrl)}/phone/events/stream`,
      (d) => {
        const f = d as PhoneEventFrame;
        if (f && typeof f.type === "string" && FRAME_TYPES.has(f.type)) onFrame(f);
      },
      onStatus,
      this.socketFactory,
      this.log,
    );
  }
}
