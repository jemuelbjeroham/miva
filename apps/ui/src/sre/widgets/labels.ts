import type { ChannelState, IncidentStatus, RiskTier, Severity } from "../../contracts";

export const SEV_CLASS: Record<Severity, string> = { SEV1: "s1", SEV2: "s2", SEV3: "s3", SEV4: "s4" };
export const SEV_RANK: Record<Severity, number> = { SEV1: 0, SEV2: 1, SEV3: 2, SEV4: 3 };

/** Words an SRE uses for each backend lifecycle state. */
export const STATUS_LABEL: Record<IncidentStatus, string> = {
  detected: "Detected",
  confirming: "Confirming",
  triaged: "Investigating",
  planning: "Planning",
  executing: "Mitigating",
  escalated: "Escalated",
  mitigated: "Monitoring",
  review: "In review",
  closed: "Closed",
};

export const CHANNEL_STATE: Record<ChannelState, { label: string; cls: string }> = {
  on_air: { label: "On air", cls: "ok" },
  degraded: { label: "Degraded", cls: "warn" },
  down: { label: "Down", cls: "bad" },
};

export const RISK_LABEL: Record<RiskTier, { label: string; cls: string }> = {
  read_only: { label: "Read only", cls: "s3" },
  low: { label: "Low risk", cls: "s3" },
  medium: { label: "Medium risk", cls: "s2" },
  high: { label: "High risk", cls: "s1" },
  forbidden: { label: "Forbidden", cls: "s1" },
};

export const ROLE_LABEL: Record<string, string> = {
  playout_lead: "a playout lead",
  sre_oncall: "an on-call SRE",
};
