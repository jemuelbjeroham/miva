/**
 * Phone controls: the paired phone's Bluetooth link (which phone it is connected to, Connect / Disconnect) and
 * MIVA's auto-answer switch (on: MIVA answers incoming calls; off: they ring for you). Every control acts as the
 * signed-in user. The phone's name is set on the phone: rendered as text, never as markup.
 */
import { useState } from "react";
import type { PhoneBluetooth } from "../../contracts";
import type { PhoneControlsState } from "../../state/hooks";

function hm(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
}

function LinkLine({ bt, error }: { bt: PhoneBluetooth | null; error: string | null }) {
  if (!bt) {
    return (
      <div className="pctl-link">
        <span className="pctl-dot pctl-unknown" aria-hidden="true" />
        <span>
          <strong>Phone link unknown</strong>
          <span className="small muted pctl-sub">{error ? `Can't reach the phone edge: ${error}` : "Checking…"}</span>
        </span>
      </div>
    );
  }
  if (bt.connected) {
    return (
      <div className="pctl-link">
        <span className="pctl-dot pctl-on" aria-hidden="true" />
        <span>
          <strong>
            Connected to <span className="pctl-name">{bt.phone_name || "the paired phone"}</span>
          </strong>
          <span className={`small pctl-sub ${bt.telephony ? "tone-ok" : "tone-warn"}`}>
            {bt.telephony ? "Calls ready" : "Calls not ready yet: the phone's hands-free link is coming up"}
          </span>
        </span>
      </div>
    );
  }
  return (
    <div className="pctl-link">
      <span className="pctl-dot pctl-off" aria-hidden="true" />
      <span>
        <strong>Not connected</strong>
        <span className="small muted pctl-sub">
          {bt.paired
            ? `Paired with ${bt.phone_name || "a phone"}: connect to place and answer calls.`
            : "No phone is paired with the phone edge."}
        </span>
      </span>
    </div>
  );
}

export function PhoneControlsWidget({ controls, error, pending, bluetooth, setAutoAnswer }: PhoneControlsState) {
  const [confirming, setConfirming] = useState(false);
  const bt = controls?.bluetooth ?? null;
  const aa = controls?.auto_answer ?? null;
  const aaError = controls?.auto_answer_error ?? null; // with aa set: the last confirmed switch, not re-confirmed
  const connected = bt?.connected ?? false;
  const busy = pending !== null;

  const disconnect = async () => {
    setConfirming(false);
    await bluetooth("disconnect");
  };

  return (
    <div className="pctl">
      <section className="pctl-section" aria-label="Bluetooth">
        <LinkLine bt={bt} error={controls?.bluetooth_error ?? null} />
        {confirming ? (
          <div className="pctl-confirm" role="group" aria-label="Confirm disconnect">
            <span className="small">Disconnect? No calls can be placed or answered until it is connected again.</span>
            <span className="pctl-actions">
              <button className="btn btn-sm btn-danger" type="button" onClick={() => void disconnect()}>
                Disconnect
              </button>
              <button className="btn btn-sm" type="button" onClick={() => setConfirming(false)}>
                Keep connected
              </button>
            </span>
          </div>
        ) : (
          <div className="pctl-actions">
            <button className="btn btn-primary btn-sm" type="button" disabled={busy || connected || !bt?.paired} onClick={() => void bluetooth("connect")}>
              {pending === "connect" ? "Connecting…" : "Connect Bluetooth"}
            </button>
            <button className="btn btn-sm" type="button" disabled={busy || !connected} onClick={() => setConfirming(true)}>
              {pending === "disconnect" ? "Disconnecting…" : "Disconnect Bluetooth"}
            </button>
          </div>
        )}
      </section>

      <section className="pctl-section pctl-auto" aria-label="Auto-answer">
        <div className="pctl-auto-row">
          <span id="pctl-auto-label">
            <strong>Auto-answer</strong>
            <span className="small muted pctl-sub">
              {aa === null
                ? aaError
                  ? `Can't reach MIVA's call service: ${aaError}`
                  : "Checking…"
                : aaError
                  ? `Last confirmed ${aa.enabled ? "on" : "off"}; can't reach MIVA's call service right now (${aaError}).`
                  : aa.enabled
                    ? "On: MIVA answers incoming calls."
                    : "Off: incoming calls ring for you; MIVA stays off the line."}
            </span>
          </span>
          <button
            className={`pctl-switch ${aa?.enabled ? "pctl-switch-on" : ""}`}
            type="button"
            role="switch"
            aria-checked={aa?.enabled ?? false}
            aria-labelledby="pctl-auto-label"
            disabled={busy || aa === null || aaError !== null}
            onClick={() => aa && void setAutoAnswer(!aa.enabled)}
          >
            <span className="pctl-knob" aria-hidden="true" />
          </button>
        </div>
        {aa?.by && (
          <span className="small muted">
            Turned {aa.enabled ? "on" : "off"} by {aa.by}
            {aa.at ? ` at ${hm(aa.at)}` : ""}
          </span>
        )}
      </section>

      {(error || controls?.detail) && (
        <p className={`small ${error ? "error" : "muted"}`} role={error ? "alert" : "status"}>
          {error ? `Phone controls unavailable: ${error}` : controls?.detail}
        </p>
      )}
    </div>
  );
}
