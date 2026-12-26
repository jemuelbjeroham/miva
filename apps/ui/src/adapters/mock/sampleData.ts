/**
 * Sample data for the SIMULATED broadcast estate (no real channels, people or systems).
 * Times are relative to `now` so durations and countdowns look alive.
 */
import type {
  ActivityItem,
  Bridge,
  ChannelHealth,
  CloseReviewItem,
  IncidentRow,
  PendingApproval,
  SreSnapshot,
  SummaryForReview,
  TimeRange,
  TriageMatch,
  TriageNotice,
} from "../../contracts";

const MIN = 60_000;
const iso = (now: number, minutesAgo: number) => new Date(now - minutesAgo * MIN).toISOString();

export interface MockState {
  incidents: IncidentRow[];
  bridges: Bridge[];
  activity: ActivityItem[];
  approvals: PendingApproval[];
  channels: ChannelHealth[];
  summaries: SummaryForReview[];
  closeReviews: CloseReviewItem[];
  triage: TriageNotice[];
  killSwitchArmed: boolean;
}

export function seedState(now: number = Date.now()): MockState {
  const inc = (
    id: string,
    severity: IncidentRow["severity"],
    channel: string,
    summary: string,
    status: IncidentRow["status"],
    owner: string,
    ageMin: number,
    resolvedMinAgo: number | null = null,
    byMiva = false,
  ): IncidentRow => ({
    id,
    severity,
    channel,
    summary,
    status,
    owner,
    owning_team: "playout_sre",
    created_at: iso(now, ageMin),
    resolved_at: resolvedMinAgo === null ? null : iso(now, resolvedMinAgo),
    resolved_by_miva: byMiva,
  });

  const incidents: IncidentRow[] = [
    inc("INC-2041", "SEV1", "CH-04 Sports", "Lip-sync drift after encoder failover", "executing", "Asha Rao", 38),
    inc("INC-2039", "SEV2", "CH-11 Kids", "Subtitles missing on the 22:00 block", "escalated", "Leo Marsh", 72),
    inc("INC-2038", "SEV2", "CH-02 News 24", "Loudness above target in ad breaks", "mitigated", "MIVA", 125),
    inc("INC-2036", "SEV3", "CH-07 Movies", "Guide shows the wrong next title", "triaged", "Priya Nair", 220),
    inc("INC-2035", "SEV3", "CH-09 Music", "Logo misaligned after graphics update", "mitigated", "Tom Okafor", 302),
    inc("INC-2034", "SEV3", "CH-12 Weather", "Ticker font fallback on lower third", "review", "Dana Kim", 410),
    inc("INC-2033", "SEV4", "CH-05 Sports 2", "Probe flapping on B feed", "triaged", "MIVA", 480),
    // resolved in the window
    inc("INC-2032", "SEV2", "CH-02 News 24", "Loudness spike on promo", "closed", "MIVA", 540, 520, true),
    inc("INC-2031", "SEV2", "CH-11 Kids", "Late subtitle file", "closed", "MIVA", 610, 590, true),
    inc("INC-2030", "SEV2", "CH-02 News 24", "Ad break audio clipped", "closed", "Leo Marsh", 700, 650),
    inc("INC-2029", "SEV2", "CH-07 Movies", "Aspect ratio flag wrong", "closed", "MIVA", 820, 800, true),
    inc("INC-2028", "SEV3", "CH-03 Business", "Stale market ticker", "closed", "MIVA", 900, 880, true),
    inc("INC-2027", "SEV2", "CH-02 News 24", "Loudness drift on live link", "closed", "MIVA", 1000, 970, true),
    inc("INC-2026", "SEV3", "CH-10 Regional", "Regional opt-out late by 2 s", "closed", "MIVA", 1100, 1090, true),
    inc("INC-2025", "SEV2", "CH-11 Kids", "Subtitle drift", "closed", "MIVA", 1200, 1180, true),
    inc("INC-2024", "SEV2", "CH-04 Sports", "Encoder A CPU high", "closed", "MIVA", 1300, 1280, true),
    inc("INC-2023", "SEV3", "CH-09 Music", "EPG gap", "closed", "MIVA", 1380, 1360, true),
  ];

  const bridges: Bridge[] = [
    {
      incident_id: "INC-2041",
      severity: "SEV1",
      title: "Lip-sync drift after encoder failover",
      meet_url: "https://meet.google.com/xqv-mtpr-kwe",
      started_at: iso(now, 38.2),
      participants: [
        { display_name: "Asha Rao", is_miva: false },
        { display_name: "Leo Marsh", is_miva: false },
        { display_name: "Priya Nair", is_miva: false },
        { display_name: "Tom Okafor", is_miva: false },
        { display_name: "MIVA", is_miva: true },
      ],
      miva_state: "speaking",
      last_utterance: { speaker: "Asha Rao", text: "MIVA, what changed on encoder B in the last hour?" },
    },
    {
      incident_id: "INC-2039",
      severity: "SEV2",
      title: "Subtitles missing on the 22:00 block",
      meet_url: "https://meet.google.com/hzn-qwpl-rta",
      started_at: iso(now, 21.8),
      participants: [
        { display_name: "Leo Marsh", is_miva: false },
        { display_name: "Dana Kim", is_miva: false },
        { display_name: "MIVA", is_miva: true },
      ],
      miva_state: "listening",
      last_utterance: {
        speaker: "MIVA",
        text: "The subtitle file for the 22:00 block arrived 3 minutes late. I have posted the delivery log in chat.",
      },
    },
  ];

  const act = (
    id: string,
    minAgo: number,
    agent: string,
    summary: string,
    tool: string | null,
    outcome: ActivityItem["outcome"],
    detail: string | null,
  ): ActivityItem => ({ id, ts: iso(now, minAgo), incident_id: "INC-2041", agent, summary, tool, outcome, detail });

  const activity: ActivityItem[] = [
    act("ACT-7", 3, "Planner", "proposed switching CH-04 to the backup encoder", "switch_encoder", "pending_approval", "high risk"),
    act("ACT-6", 6, "Voice", "posted the failover timeline in Meet chat", "meet_chat_send", "ok", null),
    act("ACT-5", 9, "Executor", "checked asset status on CH-04", "get_asset_status", "ok", "B copy healthy"),
    act("ACT-4", 13, "Research", "searched known lip-sync issues after failover", "web_search", "ok", "5 results"),
    act("ACT-3", 20, "Voice", "joined the INC-2041 bridge", null, "info", "4 people"),
    act("ACT-2", 21, "Orchestrator", "opened a bridge and paged playout on-call", "meeting_create", "ok", "invites sent"),
    act("ACT-1", 22, "Triage", "classified the alert as SEV1", null, "info", "Jev · confidence 0.94"),
  ];

  const approvals: PendingApproval[] = [
    {
      token: "PA-91f2",
      request: { incident_id: "INC-2041", tool: "switch_encoder", args: { channel: "CH-04", to: "backup" }, requested_by: "Planner" },
      readback: "Switch CH-04 to the backup encoder",
      approver_roles: ["playout_lead"],
      risk_tier: "high",
      expires_at: new Date(now + 4.2 * MIN).toISOString(),
    },
    {
      token: "PA-77ac",
      request: { incident_id: "INC-2038", tool: "mute_alert", args: { channel: "CH-02", minutes: 30 }, requested_by: "Executor" },
      readback: "Mute the CH-02 loudness alert for 30 minutes",
      approver_roles: ["sre_oncall"],
      risk_tier: "medium",
      expires_at: new Date(now + 9.5 * MIN).toISOString(),
    },
  ];

  const ch = (id: string, name: string, state: ChannelHealth["state"], reason: string | null = null): ChannelHealth => ({
    id,
    name,
    state,
    reason,
  });
  const channels: ChannelHealth[] = [
    ch("CH-01", "News", "on_air"),
    ch("CH-02", "News 24", "degraded", "Loudness"),
    ch("CH-03", "Business", "on_air"),
    ch("CH-04", "Sports", "down", "Lip-sync fault"),
    ch("CH-05", "Sports 2", "on_air"),
    ch("CH-06", "Lifestyle", "on_air"),
    ch("CH-07", "Movies", "degraded", "Guide data"),
    ch("CH-08", "Docs", "on_air"),
    ch("CH-09", "Music", "on_air"),
    ch("CH-10", "Regional", "on_air"),
    ch("CH-11", "Kids", "degraded", "Subtitles"),
    ch("CH-12", "Weather", "on_air"),
  ];

  const summaries: SummaryForReview[] = [
    {
      incident_id: "INC-2038",
      severity: "SEV2",
      channel: "CH-02",
      issue: "Loudness above target in ad breaks",
      source: "model",
      utterances: 46,
      drafted_at: iso(now, 6),
      draft: {
        headline: "CH-02 News 24 ad breaks ran about 4 LU above target",
        what_happened:
          "The loudness probe flagged CH-02 at -19 LUFS in the 21:30 and 21:45 ad breaks, against a -23 target. " +
          "Programme audio was on target. Priya found the new ad server playlist had loudness normalisation off. " +
          "Leo turned it back on for the 22:00 break, which measured -23.4 LUFS.",
        impact: "Two ad breaks were noticeably loud on CH-02. Programme audio was not affected.",
        root_cause: "Loudness normalisation was switched off on the ad server's new playlist template.",
        resolution: "Normalisation re-enabled on the playlist template; the 22:00 break was on target.",
        what_worked: ["Comparing the probe's ad-break readings with programme audio", "Checking the ad server playlist settings"],
        follow_ups: ["Priya: add the normalisation setting to the playlist template checklist", "Leo: re-measure the 23:00 break"],
      },
    },
  ];

  const closeReviews: CloseReviewItem[] = [
    {
      incident_id: "INC-2035",
      status: "pending",
      severity: "SEV3",
      channel: "CH-09",
      issue: "Logo misaligned after graphics update",
      ticket_id: "T-1039",
      source: "incident",
      fix: [
        "step 1: Check the graphics pod on CH-09 (check_pod_status): done",
        "step 2: Restart the graphics pod on side A (restart_pod): done, approved by Tom Okafor",
      ],
      mitigated_at: iso(now, 3),
      opened_at: iso(now, 2),
      decided_by: null,
      on_bridge: false,
      details: {
        headline: "CH-09 Music: logo misaligned after graphics update",
        what_happened:
          "The output probe saw the station logo 40 px off its safe area on CH-09 after the 20:10 graphics update. " +
          "MIVA localised it to the graphics pod on side A, ran 1 check, and the restart was approved by Tom Okafor. " +
          "CH-09 healthy again.",
        impact: "SEV3 on CH-09 for about 5 min; the backup path stayed healthy.",
        root_cause: "The graphics pod kept the old template after the update.",
        resolution: "Restart the graphics pod on side A",
        what_worked: ["Restart the graphics pod on side A"],
        follow_ups: [],
      },
    },
  ];

  const notice = (n: Partial<TriageNotice> & Pick<TriageNotice, "id" | "kind" | "summary">, minAgo: number): TriageNotice => ({
    status: "open", created_at: iso(now, minAgo), updated_at: iso(now, minAgo), detector: null, channel: null,
    side: null, severity: null, incident_id: null, ticket_id: null, match: null, candidates: [], confidence: null,
    reasons: [], count: 1, actions: ["dismiss"], default_action: null, default_at: null, decision: null,
    decided_by: null, decided_at: null, outcome: null, reverted_by: null, ...n,
  });
  const match = (incident_id: string, summary: string, score: number, source: TriageMatch["source"]): TriageMatch => ({
    incident_id, ticket_id: "T-1042", channel: "CH-04", severity: "SEV1", summary, score, source, reasons: [],
  });
  const triage: TriageNotice[] = [
    notice({
      id: "TRI-0003", kind: "ambiguous", detector: "probe_black", channel: "CH-04", side: "A", severity: "SEV1",
      summary: "CH-04 side A: black detected, audio silent", confidence: 0.55,
      match: match("INC-2041", "CH-04 side A: source feed lost", 0.55, "jev"),
      reasons: ["Jev could not settle it", "Jev: same problem 0.55, new symptom 0.48"], actions: ["same", "new"],
      default_action: "new", default_at: new Date(now + 75_000).toISOString(),
    }, 1),
    notice({
      id: "TRI-0002", kind: "ignored", detector: "playout_black", channel: "CH-04", side: "A", severity: "SEV1",
      summary: "CH-04 side A: playout output black", incident_id: "INC-2041", ticket_id: "T-1042", count: 3,
      confidence: 0.95, match: match("INC-2041", "CH-04 side A: source feed lost", 0.95, "same_component"),
      reasons: ["T1 points both at source-ch04-a"], actions: ["raise_ticket", "dismiss"],
    }, 4),
    notice({
      id: "TRI-0001", kind: "mitigated", channel: "CH-07", severity: "SEV3", incident_id: "INC-2039",
      summary: "CH-07 looks healthy again: INC-2039 mitigated", reasons: ["every check in its scope healthy for 60 s"],
    }, 9),
  ];

  return { incidents, bridges, activity, approvals, channels, summaries, closeReviews, triage, killSwitchArmed: true };
}

const RANGE_HOURS: Record<TimeRange, number> = { "1h": 1, "24h": 24, "7d": 24 * 7 };

function median(xs: number[]): number {
  if (!xs.length) return 0;
  const s = [...xs].sort((a, b) => a - b);
  const m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : Math.round((s[m - 1] + s[m]) / 2);
}

/** Derive the snapshot (KPIs, buckets) from raw mock state, the way the backend will. */
export function buildSnapshot(state: MockState, range: TimeRange, now: number = Date.now()): SreSnapshot {
  const hours = RANGE_HOURS[range];
  const since = now - hours * 60 * MIN;
  const open = state.incidents.filter((i) => i.status !== "closed");
  const resolved = state.incidents.filter((i) => i.resolved_at && Date.parse(i.resolved_at) >= since);
  const mttr = median(resolved.map((i) => (Date.parse(i.resolved_at!) - Date.parse(i.created_at)) / 1000));

  const bucketCount = range === "7d" ? 7 : hours; // 7d buckets by day
  const bucketMs = range === "7d" ? 24 * 60 * MIN : 60 * MIN;
  const end = Math.floor(now / bucketMs) * bucketMs; // start of the current bucket
  const opened_per_hour = Array.from({ length: Math.max(bucketCount, 1) }, (_, k) => {
    const start = end - (bucketCount - 1 - k) * bucketMs;
    const n = state.incidents.filter((i) => {
      const t = Date.parse(i.created_at);
      return t >= start && t < start + bucketMs;
    }).length;
    return { start: new Date(start).toISOString(), opened: n };
  });

  return {
    generated_at: new Date(now).toISOString(),
    range,
    kill_switch_armed: state.killSwitchArmed,
    kpis: {
      open_incidents: open.length,
      open_incidents_delta: open.filter((i) => Date.parse(i.created_at) >= now - 6 * 60 * MIN).length,
      sev1_active: open.filter((i) => i.severity === "SEV1").length,
      live_bridges: state.bridges.length,
      pending_approvals: state.approvals.length,
      mtta_seconds: 72,
      mttr_seconds: mttr || 41 * 60,
      mttr_delta_seconds: -9 * 60,
    },
    bridges: state.bridges,
    incidents: state.incidents,
    activity: state.activity,
    approvals: state.approvals,
    channels: state.channels,
    opened_per_hour,
  };
}
