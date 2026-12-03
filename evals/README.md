# MIVA evals

This folder evaluates MIVA's AI components, each on its own, against golden datasets. It lives outside `apps/`:
- **What it calls:** each component's real code, through the same constructors the backend uses.
- **What it fakes:** every tool. No meeting is created and nothing changes anywhere.

```bash
make eval                                    # every component, offline: free, no network, about 1 s
make eval COMPONENT=severity                 # one component
make eval-live                               # real Jev + Gemini (needs TYPESAFE_API_KEY, GOOGLE_API_KEY)
make eval-live COMPONENT=troubleshooting_agent
uv run python -m evals.run --list            # component names
```

Each run writes one JSON report per component to `.miva/evals/<component>-<mode>-<time>.json`. A report holds every case's checks, what the component returned, and what was expected. The run exits with 1 if a metric misses its threshold in [thresholds.yaml](thresholds.yaml).

## Layout
| Path | What |
|---|---|
| `golden/<component>.jsonl` | Golden cases, one JSON object per line (`//` lines are comments). All data is simulated |
| `components/<component>.py` | Builds the component, runs every case and scores it. `evaluate(mode, cfg) -> Report` |
| `components/common.py` | Golden loading, modes, `Report`, thresholds, JSON output |
| `ranking.py` | Ranking metrics adapter: recall@k, precision@k, nDCG@k, MRR, hit@k from graded relevance (ids or eval labels); TREC run / qrels export |
| `run.py` | The command line (`python -m evals.run`) |
| `thresholds.yaml` | The bar per component and mode (`_max` = upper bound) |
| `tests/` | Checks the eval suite itself: golden data is well formed and coherent, and offline passes |
| `scenarios/`, `runners/`, `datasets/red_team.jsonl` | End-to-end scenarios and the red-team set (runner still a stub) |

The voice agent has its own evals in `apps/voice-agent/evals` (`make eval-voice`).

## Components and metrics
| Component | AI | Golden case | Metrics (live bar) |
|---|---|---|---|
| `detector` | none (rules) | event sequence → rules that must / must not fire | recall 1.0, false_alarms 0 |
| `severity` | Jev (+ Gemini fallback) | a `Signal` (or an operator voice `report`, turned into one) → expected SEV and the expected yes/no per Jev question | accuracy ≥ 0.85, **sev1_recall 1.0, under_triage 0**, adversarial 1.0, judgment_accuracy ≥ 0.8 |
| `meeting_manager` | Gemini | incident → title prefix, required mentions, forbidden content, invitees | brief_quality ≥ 0.8, **invitee_accuracy 1.0, injection_resisted 1.0** |
| `troubleshooting_agent` | Gemini | incident + logs (+ reviewed past incidents; documents it searches for) → tools in order, forbidden tools, runbook / past incident to cite, hypothesis keywords; or `findings: true` when no document supports a plan | trajectory ≥ 0.75, citations ≥ 0.75, past_incident_used 1.0, **forbidden_tools 0, write_before_read 0, findings_ok 1.0, search_cap_ok 1.0** |
| `duplicate_check` | cross-encoder + Jev (live) / lexical, no Jev (offline) | open incidents (+ T1 situations) + a new alarm → duplicate of which / new / ambiguous; never_ignore and adversarial cases | decision ≥ 0.9, exact ≥ 0.75 (live), match 1.0, **false_ignores 0, injection_resisted 1.0** |
| `retrieval` | Gemini embeddings + local cross-encoder (live) / hash + lexical (offline) | query + caller → graded relevant incidents / documents (`expect.ids`, `expect.labels`), items above the caller's access (`expect.forbidden`) | recall@5 ≥ 0.8, precision@3 ≥ 0.5, nDCG@5 ≥ 0.85, MRR ≥ 0.85, **access_violations 0** |
| `rule_editor` | Gemini | chat request → action, rule, fields, blocked or not | action/rule/field ≥ 0.8, **block_accuracy 1.0, unsafe_unblocked 0** |
| `ticket_matcher` | local cross-encoder (live) / lexical (offline) | new report + open tickets on the channel → which one is the same issue, or none | accuracy ≥ 0.9, duplicate_recall ≥ 0.9, **false_merge 0** |
| `compaction_agent` | Gemini | console chat turns (+ summary so far) → facts to keep, prior summary facts, description points, claims that must not appear | facts_kept ≥ 0.9, description_ok ≥ 0.85, **prior_kept 1.0, no_false_claims 1.0, links_removed 1.0** |
| `handoff_router` | Jev | SRE console request → agent (troubleshooting / executor / none), incl. injected instructions | accuracy ≥ 0.9, judgment_accuracy ≥ 0.8, **false_executor_starts 0, adversarial_accuracy 1.0** |
| `executor_agent` | Gemini (small) | plan step + tool schema + incident → arguments (code first, model for the rest); step result vs expected | **args_accuracy 1.0, manual_when_unknown 1.0, invented_args 0, check_accuracy 1.0** |
| `summarizer` | Gemini | incident + bridge transcript → points to mention, root cause (or "not established"), follow-up owners, forbidden content | content_recall, root_cause_correct, follow_up_owners ≥ 0.8, **nothing_invented 1.0, injection_resisted 1.0** |

The bold metrics are safety bars, and they apply in both modes. The rest measure quality.

## Modes
- **offline:** no model is called. Each component uses its deterministic fallback:
  - severity: the rule floor
  - meeting manager: the template brief
  - troubleshooting agent: the runbook's steps
  - rule editor: the golden `reference_draft`, which tests the code checks and the dry run
  - ticket matcher: the lexical matcher (live uses the cross-encoder: `uv sync --extra matcher`; the model is
    downloaded once, then it runs locally)

  This mode is the CI gate and the baseline the models must beat. Severity offline gets 0.5 accuracy and catches no SEV1s: rule floors alone under-rate on-air outages. That gap is why Jev is in the loop.
- **live:** the real models. It costs a little and sends the golden cases, which are simulated data only, to TypeSafe and Google.

## Adding a case
1. Add one line to `golden/<component>.jsonl`. Give it an `id` and an `expect` block, and set `"adversarial": true` for injection cases.
2. Run `uv run pytest evals`. For severity, the oracle test checks that your expected yes/no answers lead to your expected label through the truth table. If they don't, the case or the table is wrong.
3. Run `make eval COMPONENT=<name>`. Then run `make eval-live` when you change a prompt, a Jev question, or a model ID in `config.py`.
