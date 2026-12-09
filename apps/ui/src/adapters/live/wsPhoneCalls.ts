/** The calls MIVA's caller agent is on: WS /phone/calls/stream (PhoneCallFrame), and the owner's Take / Busy. */
import type { CallDeskResult, PhoneCallFrame } from "../../contracts";
import { toWs } from "../../config";
import { nullLogger, type Logger } from "../../lib/log";
import type { LinkStatus, PhoneCallsPort, Unsubscribe } from "../ports";
import { Http, reconnectingSocket, type SocketFactory } from "./httpAdapters";

const defaultSocket: SocketFactory = (url) => new WebSocket(url);

export class WsPhoneCalls implements PhoneCallsPort {
  private readonly http: Http;

  constructor(
    private readonly baseUrl: string,
    private readonly socketFactory: SocketFactory = defaultSocket,
    private readonly log: Logger = nullLogger,
    http?: Http,
  ) {
    this.http = http ?? new Http(baseUrl, undefined, log);
  }

  subscribe(onFrame: (frame: PhoneCallFrame) => void, onStatus?: (s: LinkStatus) => void): Unsubscribe {
    return reconnectingSocket(
      `${toWs(this.baseUrl)}/phone/calls/stream`,
      (d) => {
        const f = d as PhoneCallFrame;
        if (f && (f.type === "call" || f.type === "line")) onFrame(f);
      },
      onStatus,
      this.socketFactory,
      this.log,
    );
  }

  async reply(sessionId: string, decision: "take" | "busy"): Promise<CallDeskResult> {
    const r = await this.http.post(`/phone/calls/${encodeURIComponent(sessionId)}/owner-reply`, { decision });
    return (await r.json()) as CallDeskResult;
  }
}
