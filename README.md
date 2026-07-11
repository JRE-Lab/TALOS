# TALOS

**A multi-agent orchestrator that autonomously patches and self-heals a Windows Server fleet, with guardrails and automated rollback.**

TALOS takes a high-level patch directive and drives the entire deploy, verify, monitor, and recover cycle on its own. Agents coordinate through typed, structured messages, and a deterministic gate layer makes the go / no-go calls — the models reason and plan, but they do not sit in the execution decision. If a patch destabilizes a host, TALOS fails safe and rolls back to the last known-good state, and every action is written to a tamper-evident, hash-chained audit ledger.

> **Status:** Demonstrated end to end on a live three-node Windows Server fleet (Hyper-V, WinRM/PSRP). In testing it detected an induced fault in **46.6 seconds** and completed automated recovery in **5.3**. Built solo in a three-week agentic-AI hackathon sprint. Credentials and environment-specific details are omitted; the fleet in `lab/` is a purpose-built, disposable Hyper-V test lab.

---

## Where the models reason

| Agent | Responsibility |
|---|---|
| **Planner** | Turns a directive plus the fleet topology into an ordered, ring-based rollout plan — canary first, then wider rings, with soak windows. |
| **Critic** | Adversarially reviews every plan before anything executes. Blocks unsafe plans (e.g. patching both halves of a high-availability pair at once) with evidence-cited objections until the Planner revises. |
| **Diagnostician** | When health degrades mid-rollout, classifies the fault and recommends the recovery action and rollback target. |
| **Reporter** | Writes the post-deployment report or rollback postmortem from the audited event log. |

Agents communicate through typed structured outputs (Pydantic schemas, not free text), so every handoff is validated.

## Where deterministic code decides

- **Execution** — the orchestrator carries out the *approved* plan through a fixed set of typed, parameter-validated, allowlisted operations over WinRM/PSRP. The agents can never run freeform shell.
- **Health gates** — pass/fail against a pre-deploy baseline is computed in plain Python during each soak window, not judged by a model.
- **Audit** — every decision and action is written to a SHA-256 hash-chained ledger (`talos audit verify` proves the chain), so any tampering is detectable.

The design principle throughout: **models reason and propose; deterministic gates make the final call.**

## How it works

```
directive ─▶ Planner ─▶ [Critic gate] ─▶ Executor ─▶ health gates (deterministic)
                ▲             │                          │              │
                └── revise ◀──┘ blocks unsafe        healthy?      breached?
                                                         │              │
                                                      proceed    Diagnostician
                                                         │              │
                                                         │      roll back to last
                                                         │        known-good
                                                         ▼              ▼
                                            Auditor: SHA-256 hash-chained ledger
```

1. The Planner turns a directive into an ordered, ring-based rollout plan.
2. The Critic reviews the plan against the real fleet topology; unsafe plans are blocked and revised. *Nothing executes unreviewed.*
3. The orchestrator applies each step on the target over WinRM/PSRP, allowlisted operations only.
4. Deterministic health gates verify each host against its pre-deploy baseline during a soak window.
5. On a breach, the Diagnostician classifies the fault and TALOS rolls back to the last known-good version — containing the damage to the canary instead of the fleet.
6. Every step lands in the hash-chained audit ledger, and the Reporter writes the postmortem.

## Tech stack

| Layer | Choice |
|---|---|
| Orchestration | Python 3.12, OpenAI Agents SDK, typed structured outputs (Pydantic) |
| Fleet worker | .NET 8 worker service (`fleetservice/`), versioned demo builds in `fleetservice/dist/` |
| Remote execution | WinRM / PSRP (pypsrp), allowlisted operations only |
| Target fleet | 3× Windows Server on Hyper-V — provisioning scripts in `lab/` |
| Live dashboard | FastAPI + server-sent events incident room (`ui/`) |
| Audit | SHA-256 hash-chained JSONL ledger |

## Quickstart

```
uv sync
cp .env.example .env          # OpenAI API key, model tiers, lab credentials
# provision the Hyper-V lab fleet: see lab/README.md
uv run talos verify-lab       # confirm fleet reachability and baseline
uv run talos run demo/directives/s1.yaml
uv run talos audit verify     # prove the audit chain is intact
```

The test suite runs fully offline — no API calls, no live fleet:

```
uv run pytest
```

## The two things the demo proves

- **The Critic blocks a bad plan.** Under an urgent "patch everything now" directive, the Planner proposes patching both members of an HA pair together. The Critic rejects it, citing the actual fleet topology, and forces sequential steps.
- **A regression is caught and rolled back in seconds.** A patched build looks healthy, then degrades mid-soak. TALOS detects the breach and rolls back to the last-good version automatically, with one host affected instead of the whole fleet.

## Responsible use

TALOS performs active administrative operations (patching, service control, rollback) on Windows hosts over WinRM. Use it only on systems and networks you own or are explicitly authorized to manage. It is built to run against an authorized lab or managed fleet, and every action is audited.

## License

MIT
