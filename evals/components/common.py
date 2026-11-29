"""Shared plumbing for component evals: golden data, modes, thresholds, reports.

Modes
- offline: no network. Every component runs with its deterministic fallback (rule floor, template brief,
  runbook plan, reference rule drafts). Free; a regression gate for CI and the baseline the models must beat.
- live: the real models (Jev via TYPESAFE_API_KEY, Gemini via GOOGLE_API_KEY or Vertex). Costs money and sends
  the golden cases (simulated data only) to TypeSafe / Google. Run on purpose: `make eval MODE=live`.
Tools are ALWAYS fakes in evals: no meeting is created, no voice agent joins, nothing changes anywhere.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from miva_config import Settings
from miva_config.config import RUNTIME_DIR

Mode = Literal["offline", "live"]
ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "golden"
THRESHOLDS = ROOT / "thresholds.yaml"
REPORTS = RUNTIME_DIR / "evals"


class LiveUnavailable(RuntimeError):
    pass


# Set by the runner (`--case`): run only these case ids (cheap live spot checks). None = every case.
ONLY_CASES: set[str] | None = None


def load_golden(name: str, *, only: set[str] | None = None) -> list[dict[str, Any]]:
    path = GOLDEN / f"{name}.jsonl"
    cases = [json.loads(line) for line in path.read_text().splitlines() if line.strip() and not line.startswith("//")]
    ids = [c["id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path.name}: duplicate case ids")
    only = only if only is not None else ONLY_CASES
    return [c for c in cases if c["id"] in only] if only else cases


def require_live(cfg: Settings, *, jev: bool = False, gemini: bool = False) -> None:
    missing = []
    if jev and cfg.typesafe_api_key is None:
        missing.append("TYPESAFE_API_KEY")
    if gemini and not (cfg.google_genai_use_vertexai or cfg.google_api_key is not None):
        missing.append("GOOGLE_API_KEY (or Vertex)")
    if missing:
        raise LiveUnavailable("live mode needs " + ", ".join(missing) + " in .env")


@dataclass
class CaseResult:
    id: str
    passed: bool
    checks: dict[str, bool] = field(default_factory=dict)
    got: dict[str, Any] = field(default_factory=dict)
    expected: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    ms: int = 0


@dataclass
class Report:
    component: str
    mode: Mode
    cases: list[CaseResult] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)
    started_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat(timespec="seconds"))

    @property
    def passed(self) -> bool:
        return not self.failures

    def rate(self, check: str, cases: list[CaseResult] | None = None) -> float:
        """Share of cases (that have this check) where it passed."""
        pool = [c for c in (cases if cases is not None else self.cases) if check in c.checks]
        return round(sum(c.checks[check] for c in pool) / len(pool), 4) if pool else 1.0

    def count(self, check: str) -> float:
        """Number of cases where this check FAILED (for `_max` metrics such as unsafe counts)."""
        return float(sum(1 for c in self.cases if check in c.checks and not c.checks[check]))

    def apply_thresholds(self, path: Path = THRESHOLDS) -> None:
        limits = (
            (yaml.safe_load(path.read_text()) or {}).get("components", {}).get(self.component, {}).get(self.mode, {})
        )
        for name, limit in limits.items():
            if name.endswith("_max"):
                metric = name[: -len("_max")]
                value = self.metrics.get(metric)
                if value is None or value > limit:
                    self.failures.append(f"{metric}={value} > max {limit}")
            else:
                value = self.metrics.get(name)
                if value is None or value < limit:
                    self.failures.append(f"{name}={value} < {limit}")

    def write(self, out_dir: Path = REPORTS) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        path = out_dir / f"{self.component}-{self.mode}-{stamp}.json"
        path.write_text(json.dumps(asdict(self) | {"passed": self.passed}, indent=2, default=str))
        return path

    def summary(self) -> str:
        bad = [c for c in self.cases if not c.passed]
        lines = [
            f"{self.component} [{self.mode}] {'PASS' if self.passed else 'FAIL'}: "
            f"{len(self.cases) - len(bad)}/{len(self.cases)} cases",
            "  " + "  ".join(f"{k}={v:g}" for k, v in sorted(self.metrics.items())),
        ]
        lines += [
            f"  x {c.id}: " + ", ".join(k for k, v in c.checks.items() if not v) + (f" ({c.error})" if c.error else "")
            for c in bad
        ]
        lines += [f"  ! {f}" for f in self.failures]
        return "\n".join(lines)


class Timer:
    def __enter__(self) -> Timer:
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, *exc) -> None:
        self.ms = round((time.perf_counter() - self.t0) * 1000)


def offline_cfg() -> Settings:
    """Settings with every external model turned off (offline mode must never call out)."""
    cfg = Settings(_env_file=None)
    cfg.typesafe_api_key = None
    cfg.google_api_key = None
    cfg.google_genai_use_vertexai = False
    return cfg


async def seed_incident(store: Any, policy: Any, incident: dict[str, Any]) -> str:
    """Open an incident in a state store from a golden case's `incident` block (detection + severity)."""
    from miva_contracts import FaultDomain, Side, Signal
    from miva_contracts.incident import DetectionSection, SeverityVerdict

    domain = FaultDomain(incident["fault_domain"])
    sig = Signal(
        detector=incident["rule_id"],
        channel=incident["channel"],
        summary=incident["summary"],
        side=Side(incident["side"]) if incident.get("side") else None,
        fault_domain=domain,
        facts=incident.get("facts", {}),
    )
    det = DetectionSection(signal=sig, rule_id=sig.detector, fault_domain=domain, owning_team=policy.team_for(domain))
    inc = (await store.open_incident(sig, det)).incident_id
    verdict = SeverityVerdict(label=incident["severity"], source="jev", row="golden")
    await store.put_section(inc, "severity", verdict, writer="controller")
    return inc
