"""Operator / SRE report -> `Signal`, so a report by voice or chat goes through the same severity classifier (Jev)
and incident controller as a detected anomaly. Pure functions, no I/O.

The operator's answers and console alarms become evidence lines (system "operator" / "console"): Jev reads them as
data, like log lines. Code-known facts (on air, side) are set from the form's typed fields, not from free text.
The floor is SEV4: Jev decides the rest from what the operator saw.
"""

from __future__ import annotations

from datetime import UTC, datetime

from miva_contracts import LogEvent, Severity, Signal
from miva_contracts.incident import IncidentReport
from miva_contracts.operator import OperatorReport

DETECTOR = "operator_report"
SRE_DETECTOR = "sre_report"
SRE_RULE_DESCRIPTION = (
    "An SRE reported this issue from the SRE console (voice or chat). The evidence lines are what they said "
    "(system 'sre'); 'on air' is only set when they said it."
)
RULE_DESCRIPTION = (
    "An operator in the control room reported this fault by voice. The evidence lines are their answers "
    "(system 'operator') and the alarms on their console (system 'console')."
)


def report_to_signal(report: OperatorReport, now: datetime | None = None) -> Signal:
    ts = now or datetime.now(UTC)

    def line(system: str, message: str, level: str = "WARN") -> LogEvent:
        return LogEvent(ts=ts, system=system, channel=report.channel, side=report.side, level=level, message=message)

    evidence = [
        line("operator", f"what they see or hear: {report.symptom}"),
        line("operator", f"started: {report.started}"),
        line("operator", f"affected output on air: {'yes' if report.on_air else 'no'}"),
        line("operator", f"viewer impact: {report.viewer_impact}"),
    ]
    if report.tried:
        evidence.append(line("operator", f"already tried: {report.tried}", "INFO"))
    if report.programme:
        evidence.append(line("operator", f"programme: {report.programme}", "INFO"))
    for a in report.alarms[:8]:
        msg = f"{a.kind} alarm ({a.severity}) on {a.source_id}" + (f": {a.value}" if a.value else "")
        evidence.append(
            LogEvent(
                ts=a.since or ts,
                system="console",
                channel=a.channel or report.channel,
                side=a.side,
                level="ERROR" if a.severity == "critical" else "WARN",
                message=msg,
            )
        )
    side = f" side {report.side.value}" if report.side else ""
    return Signal(
        ts=ts,
        detector=DETECTOR,
        channel=report.channel,
        summary=f"Operator report on {report.channel}{side}: {report.symptom}"[:300],
        evidence=evidence,
        side=report.side,
        min_severity=Severity.SEV4,
        facts={"rule_description": RULE_DESCRIPTION, "on_air": report.on_air, "reported_by": report.reported_by},
    )


def incident_report_to_signal(report: IncidentReport, now: datetime | None = None) -> Signal:
    ts = now or datetime.now(UTC)

    def line(message: str, level: str = "WARN") -> LogEvent:
        return LogEvent(ts=ts, system="sre", channel=report.channel, side=report.side, level=level, message=message)

    evidence = [line(f"issue: {report.issue}")]
    if report.on_air is not None:
        evidence.append(line(f"affected output on air: {'yes' if report.on_air else 'no'}"))
    if report.impact:
        evidence.append(line(f"impact: {report.impact}"))
    facts: dict = {"rule_description": SRE_RULE_DESCRIPTION, "reported_by": report.reported_by}
    if report.on_air is not None:
        facts["on_air"] = report.on_air
    side = f" side {report.side.value}" if report.side else ""
    return Signal(
        ts=ts,
        detector=SRE_DETECTOR,
        channel=report.channel,
        summary=f"SRE report on {report.channel}{side}: {report.issue}"[:300],
        evidence=evidence,
        side=report.side,
        min_severity=Severity.SEV4,
        facts=facts,
    )
