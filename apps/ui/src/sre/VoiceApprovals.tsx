import { useState } from "react";
import type { VoiceApprovalCard } from "../state/hooks";
import { countdown } from "../lib/format";
import { RISK_LABEL } from "./widgets/labels";

const RESULT: Record<string, { label: string; cls: string }> = {
  done: { label: "Approved and done", cls: "tone-ok" },
  failed: { label: "Approved, but it failed", cls: "tone-bad" },
  rejected: { label: "Rejected: nothing was done", cls: "pill-quiet" },
  expired: { label: "Expired: nothing was done", cls: "pill-quiet" },
};

const role = (r: string) => r.replace(/_/g, " ");

function Card({ card, now, onDecide }: { card: VoiceApprovalCard; now: number; onDecide: (t: string, ok: boolean) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const p = card.pending;
  const left = countdown(p.expires_at, now);
  const risk = p.risk_tier ? RISK_LABEL[p.risk_tier] : null;
  const result = card.result ? RESULT[card.result.status] : null;
  const act = async (approved: boolean) => {
    setBusy(true);
    setError(null);
    try {
      await onDecide(p.token, approved);
    } catch (e) {
      setError((e as Error).message || "The decision did not go through.");
      setBusy(false);
    }
  };
  return (
    <section className="panel approval-panel va-card" aria-label={`Approve ${p.request.tool}`}>
      <div className="panel-title">
        <h2 className="widget-title">MIVA needs your approval</h2>
        <span className={`mono small push ${left ? "tone-warn" : "faint"}`}>{result ? "" : (left ?? "expired")}</span>
      </div>
      <span className="approval-title big">{p.readback}</span>
      <span className="muted small">
        Asked of MIVA (voice or chat) · {p.request.tool} · approvers: {p.approver_roles.map(role).join(" or ")}
      </span>
      {risk && <span className={`pill ${risk.cls}`} style={{ alignSelf: "flex-start" }}>{risk.label}</span>}
      {result ? (
        <p className={`pill ${result.cls}`} role="status" style={{ alignSelf: "flex-start" }}>
          {result.label}
          {card.result?.status === "failed" && card.result.detail ? `: ${card.result.detail}` : ""}
        </p>
      ) : (
        <div className="actions">
          <button className="btn btn-primary" type="button" disabled={busy || !left} onClick={() => act(true)}>
            Approve
          </button>
          <button className="btn" type="button" disabled={busy || !left} onClick={() => act(false)}>
            Reject
          </button>
        </div>
      )}
      {error && (
        <p className="error small" role="alert">
          {error}
        </p>
      )}
      {!result && <span className="faint small">Saying “approve” does not approve it: only this button does.</span>}
    </section>
  );
}

/** Approval cards for actions MIVA asked for over voice (human in the loop). Shown only while there are some. */
export function VoiceApprovals(p: { cards: VoiceApprovalCard[]; now: number; onDecide: (token: string, approved: boolean) => Promise<void> }) {
  if (!p.cards.length) return null;
  return (
    <div className="va-list" aria-label="Waiting for your approval">
      {p.cards.map((c) => (
        <Card key={c.pending.token} card={c} now={p.now} onDecide={p.onDecide} />
      ))}
    </div>
  );
}
