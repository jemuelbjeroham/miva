/**
 * Critical alerts in the SRE console. The backend sends an `AlertEvent` on WS /events when a SEV1/SEV2 opens:
 *   critical: the page corners glow red and a chime repeats until someone acknowledges
 *   warning:  amber glow, no sound
 * Acknowledge stops it here and tells the backend (who acknowledged comes from the session).
 * The alert summary is UNTRUSTED text: rendered as text only.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { AlertEvent } from "../contracts";
import { AlertSound } from "../lib/alertSound";
import { errorMessage } from "../lib/log";
import { useAdapters, useLog } from "../state/adapters";

const SOUND_KEY = "miva.alertSound";

function soundWanted(): boolean {
  try {
    return sessionStorage.getItem(SOUND_KEY) === "on";
  } catch {
    return false;
  }
}

export function useAlerts(sound?: AlertSound) {
  const { sre } = useAdapters();
  const log = useLog();
  const player = useMemo(() => sound ?? new AlertSound(), [sound]);
  const [alerts, setAlerts] = useState<AlertEvent[]>([]); // not yet acknowledged, newest first
  const [soundOn, setSoundOn] = useState(false);
  const wanted = useRef(soundWanted());

  useEffect(
    () =>
      sre.subscribe((e) => {
        if (e.type !== "alert") return;
        log.warn("alert.received", { incident_id: e.incident_id, level: e.level, severity: e.severity });
        setAlerts((prev) => [e, ...prev.filter((a) => a.incident_id !== e.incident_id)]);
      }),
    [sre, log],
  );

  const critical = alerts.some((a) => a.level === "critical" && a.sound);
  useEffect(() => {
    if (critical && soundOn) player.start();
    else player.stop();
  }, [critical, soundOn, player]);
  useEffect(() => () => player.stop(), [player]);

  const enableSound = useCallback(async () => {
    const ok = await player.unlock();
    setSoundOn(ok);
    log.info(ok ? "alert.sound_enabled" : "alert.sound_unavailable");
    try {
      sessionStorage.setItem(SOUND_KEY, ok ? "on" : "off");
    } catch {
      /* private mode: ask again next time */
    }
    return ok;
  }, [player, log]);

  const disableSound = useCallback(() => {
    setSoundOn(false);
    log.info("alert.sound_disabled");
    try {
      sessionStorage.setItem(SOUND_KEY, "off");
    } catch {
      /* ignore */
    }
  }, [log]);

  // A previous click this session enabled sound: re-unlock on the next click anywhere (browsers need a gesture).
  useEffect(() => {
    if (!wanted.current) return;
    const once = () => {
      wanted.current = false;
      void enableSound();
    };
    window.addEventListener("pointerdown", once, { once: true });
    return () => window.removeEventListener("pointerdown", once);
  }, [enableSound]);

  const acknowledge = useCallback(
    async (incidentId: string) => {
      setAlerts((prev) => prev.filter((a) => a.incident_id !== incidentId));
      log.info("alert.acknowledged", { incident_id: incidentId });
      try {
        await sre.acknowledgeAlert(incidentId);
      } catch (e) {
        log.error("alert.ack_failed", { incident_id: incidentId, error: errorMessage(e) });
      }
    },
    [sre, log],
  );

  return { alerts, acknowledge, soundOn, enableSound, disableSound };
}

type Alerts = ReturnType<typeof useAlerts>;

export function AlertLayer({ alerts, acknowledge, soundOn, enableSound }: Alerts) {
  if (!alerts.length) return null;
  const top = alerts[0];
  const level = alerts.some((a) => a.level === "critical") ? "critical" : "warning";
  const needsSound = alerts.some((a) => a.sound) && !soundOn;
  return (
    <>
      <div className={`alert-glow alert-glow-${level}`} data-testid="alert-glow" aria-hidden />
      <section className={`alert-banner alert-banner-${top.level}`} role="alert" aria-label="Incident alert">
        <div className="alert-banner-inner">
          <span className="alert-sev mono">{top.severity}</span>
          <div className="alert-text">
            <strong>{top.channel ?? "Estate-wide"}</strong>
            <span>{top.summary}</span>
            {alerts.length > 1 && <span className="alert-more">+{alerts.length - 1} more</span>}
          </div>
          <div className="alert-actions">
            {needsSound && (
              <button className="btn" type="button" onClick={() => void enableSound()}>
                Enable alert sound
              </button>
            )}
            <button className="btn btn-primary" type="button" onClick={() => void acknowledge(top.incident_id)}>
              Acknowledge
            </button>
          </div>
        </div>
      </section>
    </>
  );
}

export function SoundToggle({ soundOn, enableSound, disableSound }: Alerts) {
  return (
    <button
      className="btn btn-quiet hide-sm"
      type="button"
      aria-pressed={soundOn}
      title="Play a sound for critical alerts"
      onClick={() => (soundOn ? disableSound() : void enableSound())}
    >
      Alert sound {soundOn ? "on" : "off"}
    </button>
  );
}
