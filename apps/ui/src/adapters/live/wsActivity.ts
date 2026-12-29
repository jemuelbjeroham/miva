/**
 * MIVA's live activity from the backend: WS /activity/stream (backlog oldest first, then each new ActivityItem),
 * reconnecting. Approve / Reject on an executor action: POST /sre/executor/approvals/{token}.
 */
import type { ActivityItem } from "../../contracts";
import { toWs } from "../../config";
import { nullLogger, type Logger } from "../../lib/log";
import type { ActivityStream, LinkStatus, Unsubscribe } from "../ports";
import { Http, reconnectingSocket, type SocketFactory } from "./httpAdapters";

const defaultSocket: SocketFactory = (url) => new WebSocket(url);

export class WsActivity implements ActivityStream {
  private readonly http: Http;

  constructor(
    private readonly baseUrl: string,
    fetcher?: typeof fetch,
    private readonly socketFactory: SocketFactory = defaultSocket,
    private readonly log: Logger = nullLogger,
  ) {
    this.http = new Http(baseUrl, fetcher, log);
  }

  subscribe(onItem: (item: ActivityItem) => void, onStatus?: (s: LinkStatus) => void): Unsubscribe {
    return reconnectingSocket(
      `${toWs(this.baseUrl)}/activity/stream`,
      (d) => {
        const item = d as ActivityItem;
        if (item && typeof item.id === "string" && typeof item.agent === "string") onItem(item);
      },
      onStatus,
      this.socketFactory,
      this.log,
    );
  }

  async history(incidentId: string): Promise<ActivityItem[]> {
    const newest = await this.http.get<ActivityItem[]>(`/activity?incident_id=${encodeURIComponent(incidentId)}&limit=300`);
    return [...newest].reverse();
  }

  async decide(token: string, approved: boolean): Promise<void> {
    await this.http.post(`/sre/executor/approvals/${encodeURIComponent(token)}`, { approved });
  }
}
