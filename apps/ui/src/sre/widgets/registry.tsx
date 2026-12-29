/** Built-in widget types. A placement's `type` is a key here, or `custom:<spec id>` for a MIVA-drafted widget. */
import type { ReactNode } from "react";
import { ConversationsPanel } from "../../chat/ConversationsPanel";
import {
  Activity,
  Approvals,
  Bridges,
  Channels,
  channelSummary,
  Incidents,
  KpiTiles,
  openIncidents,
  Trend,
  trendTitle,
  type WidgetCtx,
} from "./coreWidgets";
import { LiveActivity } from "./liveActivity";
import { PhoneCallsWidget } from "./phoneCalls";
import { PhoneControlsWidget } from "./phoneControls";
import { PhoneEventsWidget } from "./phoneEvents";

export interface WidgetDef {
  /** Name in the widget library. */
  name: string;
  title: (ctx: WidgetCtx) => string;
  subtitle?: (ctx: WidgetCtx) => string | null;
  description: string;
  defaultSpan: number;
  /** Draw without the card chrome (the key-figure tiles are cards themselves). */
  frameless?: boolean;
  render: (ctx: WidgetCtx) => ReactNode;
}

export const WIDGETS: Record<string, WidgetDef> = {
  kpis: {
    name: "Key figures",
    title: () => "Key figures",
    description: "Open incidents, SEV1s, bridges, approvals, time to acknowledge and resolve",
    defaultSpan: 12,
    frameless: true,
    render: (c) => <KpiTiles {...c} />,
  },
  bridges: {
    name: "Live bridges",
    title: () => "Live bridges",
    subtitle: (c) => `${c.snap.bridges.length} active`,
    description: "Open Meet bridges, who is in them, and what MIVA is doing",
    defaultSpan: 7,
    render: (c) => <Bridges {...c} />,
  },
  activity: {
    name: "MIVA activity",
    title: () => "MIVA activity",
    subtitle: (c) => (c.activity ? "live, per incident" : "live"),
    description: "What each agent is doing on each incident, step by step, with the executor's approvals",
    defaultSpan: 5,
    render: (c) => (c.activity ? <LiveActivity {...c.activity} now={c.now} incidents={c.snap.incidents} /> : <Activity {...c} />),
  },
  calls: {
    name: "Phone calls",
    title: () => "Phone calls",
    subtitle: (c) => (c.calls?.calls.some((x) => x.status !== "ended") ? "on a call now" : "MIVA's caller agent"),
    description: "The call MIVA is on, live: who, why, the transcript, messages taken; earlier calls with summaries",
    defaultSpan: 7,
    render: (c) => (c.calls ? <PhoneCallsWidget {...c.calls} /> : <p className="empty small">Phone calls are not available here.</p>),
  },
  phoneControls: {
    name: "Phone controls",
    title: () => "Phone controls",
    subtitle: (c) => {
      const bt = c.controls?.controls?.bluetooth;
      return bt ? (bt.connected ? "phone connected" : "phone not connected") : null;
    },
    description: "The paired phone's Bluetooth link (connect / disconnect) and MIVA's auto-answer for incoming calls",
    defaultSpan: 4,
    render: (c) => (c.controls ? <PhoneControlsWidget {...c.controls} /> : <p className="empty small">Phone controls are not available here.</p>),
  },
  phone: {
    name: "Phone events",
    title: () => "Phone events",
    subtitle: () => "live stream + Kafka",
    description: "The paired phone's calls, link and syncs as the listener hears them on both lanes (temporary)",
    defaultSpan: 5,
    render: (c) => (c.phone ? <PhoneEventsWidget {...c.phone} /> : <p className="empty small">Phone events are not available here.</p>),
  },
  incidents: {
    name: "Open incidents",
    title: () => "Open incidents",
    subtitle: (c) => {
      const n = openIncidents(c.snap).length;
      return `${Math.min(n, 6)} of ${n}, worst first`;
    },
    description: "Open incidents by severity, with owner and age",
    defaultSpan: 7,
    render: (c) => <Incidents {...c} />,
  },
  channels: {
    name: "Channel health",
    title: () => "Channel health",
    subtitle: (c) => channelSummary(c.snap),
    description: "Every channel on air, degraded or down",
    defaultSpan: 5,
    render: (c) => <Channels {...c} />,
  },
  trend: {
    name: "Incidents per hour",
    title: (c) => trendTitle(c.snap),
    description: "Incidents opened per hour (per day for 7 days)",
    defaultSpan: 5,
    render: (c) => <Trend {...c} />,
  },
  approvals: {
    name: "Waiting for approval",
    title: () => "Waiting for approval",
    subtitle: (c) => String(c.snap.approvals.length),
    description: "Actions MIVA proposed that need a person to approve",
    defaultSpan: 4,
    render: (c) => <Approvals {...c} />,
  },
  conversations: {
    name: "Conversations with MIVA",
    title: () => "Conversations with MIVA",
    subtitle: (c) => (c.chats?.items ? `${c.chats.items.length} on this console` : null),
    description: "Your chats with MIVA: what each was about (summarised when closed), open, rename or delete",
    defaultSpan: 12,
    render: (c) => (c.chats ? <ConversationsPanel {...c.chats} heading={false} /> : <p className="empty small">Chat is not available here.</p>),
  },
};

/** Types a stored layout may contain ("add" is the add-a-widget tile). */
export const KNOWN_TYPES: ReadonlySet<string> = new Set([...Object.keys(WIDGETS), "add"]);
