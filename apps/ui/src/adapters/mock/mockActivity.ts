/**
 * Sample-mode MIVA activity: a scripted remediation on two sample incidents, played out item by item so the live
 * view moves like the real feed. Approve / Reject on the executor's action settles it here. Nothing leaves the
 * browser.
 */
import type { ActivityItem, PendingApproval } from "../../contracts";
import type { ActivityStream, LinkStatus, Unsubscribe } from "../ports";

type Draft = Omit<ActivityItem, "id" | "ts">;

const card = (now: number): PendingApproval => ({
  token: "SAMPLE-restart-ch04",
  request: { incident_id: "INC-2041", tool: "restart_pod", args: { channel: "CH-04", system: "playout" }, requested_by: "executor" },
  readback: "Run restart_pod (channel=CH-04, system=playout)?",
  approver_roles: ["playout_sre", "shift_lead"],
  risk_tier: "medium",
  expires_at: new Date(now + 120_000).toISOString(),
});

function script(now: number): Draft[] {
  const a = (incident_id: string, agent: string, summary: string, outcome: ActivityItem["outcome"], more: Partial<Draft> = {}): Draft => ({
    incident_id,
    agent,
    summary,
    outcome,
    tool: null,
    detail: null,
    ...more,
  });
  return [
    a("INC-2041", "miva_system", "opened the incident on CH-04 (source_feed_loss)", "info"),
    a("INC-2041", "miva_system", "rated SEV1 (jev); starting alert_notifier, meeting_manager, troubleshooting_agent", "info", { detail: "on_air_now" }),
    a("INC-2038", "miva_system", "opened the incident on CH-02 (sre_report)", "info"),
    a("INC-2041", "alert_notifier", "alerted the SRE console (critical, with sound)", "ok"),
    a("INC-2041", "troubleshooting_agent", "looking for a plan: runbooks and past incidents", "running"),
    a("INC-2041", "meeting_manager", "bridge created, 3 invited; MIVA joining", "ok"),
    a("INC-2041", "voice_agent", "meeting started: MIVA joined the bridge, listening", "info"),
    a("INC-2038", "miva_system", "rated SEV3 (jev); starting troubleshooting_agent", "info", { detail: "redundancy_lost" }),
    a("INC-2041", "troubleshooting_agent", "created the plan: 3 steps from RB-PLAYOUT-002 (confidence high)", "ok"),
    a("INC-2041", "executor_agent", "running the plan: 3 steps", "running"),
    a("INC-2041", "executor_agent", "step 1: Check the playout pods on CH-04", "running", { tool: "check_pod_status", step: 1, detail: "channel=CH-04" }),
    a("INC-2041", "executor_agent", "step 1: check_pod_status done", "ok", { tool: "check_pod_status", step: 1, detail: "playout A hung, B running" }),
    a("INC-2041", "executor_agent", "step 2: for a person: confirm B is clean on the multiviewer", "info", { step: 2 }),
    a("INC-2038", "troubleshooting_agent", "looking for a plan: runbooks and past incidents", "running"),
    a("INC-2041", "executor_agent", "step 3: Restart the playout pod on side A", "running", { tool: "restart_pod", step: 3, detail: "channel=CH-04, system=playout" }),
    a("INC-2041", "miva_system", "awaiting approval: restart_pod (step 3) on the SRE console", "pending_approval", {
      tool: "restart_pod",
      step: 3,
      detail: "Run restart_pod (channel=CH-04, system=playout)?",
      approval: card(now),
    }),
  ];
}

export class MockActivity implements ActivityStream {
  private readonly items: ActivityItem[] = [];
  private readonly subs = new Set<(i: ActivityItem) => void>();
  private timer: ReturnType<typeof setInterval> | null = null;
  private queue: Draft[];
  private seq = 0;

  /** `stepMs` 0: the whole script at once (tests). */
  constructor(
    private readonly now: () => number = Date.now,
    private readonly stepMs = 1500,
  ) {
    this.queue = script(now());
  }

  private push(d: Draft): ActivityItem {
    this.seq += 1;
    const item: ActivityItem = { id: `ACT-sample-${this.seq}`, ts: new Date(this.now()).toISOString(), ...d };
    this.items.push(item);
    this.subs.forEach((cb) => cb(item));
    return item;
  }

  private tick = () => {
    const next = this.queue.shift();
    if (next) this.push(next);
    else if (this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
  };

  subscribe(onItem: (item: ActivityItem) => void, onStatus?: (s: LinkStatus) => void): Unsubscribe {
    this.items.forEach(onItem);
    this.subs.add(onItem);
    onStatus?.("live");
    if (this.stepMs <= 0) while (this.queue.length) this.tick();
    else if (!this.timer && this.queue.length) this.timer = setInterval(this.tick, this.stepMs);
    return () => {
      this.subs.delete(onItem);
      if (!this.subs.size && this.timer) {
        clearInterval(this.timer);
        this.timer = null;
      }
    };
  }

  async history(incidentId: string): Promise<ActivityItem[]> {
    return this.items.filter((i) => i.incident_id === incidentId);
  }

  async decide(token: string, approved: boolean): Promise<void> {
    const pending = this.items.find((i) => i.approval?.token === token && !this.items.some((j) => j.resolves === i.id));
    if (!pending) throw new Error("no executor action is waiting on that approval");
    this.push({
      incident_id: pending.incident_id,
      agent: "executor_agent",
      summary: `step ${pending.step}: ${pending.tool} ${approved ? "done" : "rejected"}`,
      outcome: approved ? "ok" : "rejected",
      tool: pending.tool,
      detail: approved ? "pod restarted; playout A running" : "rejected on the console",
      step: pending.step,
      resolves: pending.id,
    });
    this.push({
      incident_id: pending.incident_id,
      agent: "executor_agent",
      summary: approved ? "plan run finished" : `stopped: step ${pending.step} (${pending.tool}) was rejected`,
      outcome: approved ? "ok" : "denied",
      tool: null,
      detail: approved ? "2 done, 1 manual" : null,
    });
  }
}
