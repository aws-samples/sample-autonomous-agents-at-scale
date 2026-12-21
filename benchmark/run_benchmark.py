"""Measure cost and correctness of the deployed orchestrator.

Replays scripted conversations against the orchestrator on AgentCore Runtime, each
conversation in a fresh runtime session. For every turn it records the `usage`
event the orchestrator emits (tokens per role and model), the steps, the wall-clock
latency and the answer, and checks the answer against ground truth: the FinOps
tools are deterministic mocks, so the expected figures are known.

Peer agents run in their own runtimes and are not metered here.

Usage:
    AWS_PROFILE=<profile> python benchmark/run_benchmark.py [--repeat 5]
        [--scenario NAME ...] [--prices prices.json]

`--prices` takes a JSON object mapping a model id to its list price per 1,000
tokens, for example {"<model id>": {"input": 0.0003, "output": 0.0025}}. Prices are
not built in because they change; take them from the Amazon Bedrock pricing page.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ReadTimeoutError

REGION = os.environ.get("AWS_REGION", "us-east-1")
ORCHESTRATOR_RUNTIME_NAME = os.environ.get("ORCHESTRATOR_RUNTIME_NAME", "orchestrator")
RESULTS_DIR = Path(__file__).resolve().parent / "results"

# Figures returned by the FinOps mocks (tools/finops/handler.py).
TOTAL_SPEND = "47832"
SAVINGS = "9450"

FINOPS_Q = "What did we spend last month on AWS?"
SAVINGS_Q = "Which savings recommendations do we have, and how much would they save in total?"
ESTIMATE_Q = (
    "Estimate the monthly cost of 3 m5.large EC2 instances and one db.t3.medium RDS "
    "in us-east-1."
)
PLAN_Q = "Give me a cost optimization plan based on last month's spend."
TEAM_Q = "Who is on the data-engineering team and what are they working on?"


ANY_SKILL = "*"


def turn(prompt: str, skill: str | None = None, figures: tuple[str, ...] = (),
         delegations: int = 0) -> dict:
    return {"prompt": prompt, "skill": skill, "figures": figures, "delegations": delegations}


SCENARIOS = {
    # One question, one skill: the shortest session.
    "single-skill": [turn(FINOPS_Q, "finops-analysis", (TOTAL_SPEND,))],
    # The same skill twice: the second run must carry the first one's outcome.
    "repeat-skill": [
        turn(FINOPS_Q, "finops-analysis", (TOTAL_SPEND,)),
        turn(SAVINGS_Q, "finops-analysis", (SAVINGS,)),
    ],
    # Skill, plain delegation, then back to the skill.
    "topic-switch": [
        turn(FINOPS_Q, "finops-analysis", (TOTAL_SPEND,)),
        turn(ESTIMATE_Q, None, (), delegations=1),
        turn(SAVINGS_Q, "finops-analysis", (SAVINGS,)),
    ],
    # A skill orchestrating tools and two peers.
    "composite-skill": [
        turn(PLAN_Q, "cost-optimization-review", (TOTAL_SPEND,), delegations=2),
    ],
    # The demo circuit, run twice in one session: a plain A2A delegation, then the
    # FinOps skill, then the composite skill that orchestrates tools and both peers.
    # On the second pass the orchestrator's history has grown while each skill
    # runner still starts empty, so it shows whether runner input stays flat.
    "demo-circuit": [
        turn(ESTIMATE_Q, None, (), delegations=1),
        turn(FINOPS_Q, "finops-analysis", (TOTAL_SPEND,)),
        turn(PLAN_Q, "cost-optimization-review", (TOTAL_SPEND,), delegations=2),
        turn(ESTIMATE_Q, None, (), delegations=1),
        turn(FINOPS_Q, "finops-analysis", (TOTAL_SPEND,)),
        turn(PLAN_Q, "cost-optimization-review", (TOTAL_SPEND,), delegations=2),
    ],
    # A longer conversation mixing all of the above.
    "long-session": [
        turn(FINOPS_Q, "finops-analysis", (TOTAL_SPEND,)),
        turn(ESTIMATE_Q, None, (), delegations=1),
        turn(SAVINGS_Q, "finops-analysis", (SAVINGS,)),
        # team-management may or may not be published; either outcome is correct.
        turn(TEAM_Q, ANY_SKILL),
        turn(PLAN_Q, "cost-optimization-review", (TOTAL_SPEND,), delegations=2),
        turn(FINOPS_Q, "finops-analysis", (TOTAL_SPEND,)),
        turn(ESTIMATE_Q, None, (), delegations=1),
        turn(SAVINGS_Q, "finops-analysis", (SAVINGS,)),
    ],
}


def find_orchestrator_arn() -> str:
    configured = os.environ.get("AGENT_RUNTIME_ARN", "").strip()
    if configured:
        return configured
    control = boto3.client("bedrock-agentcore-control", region_name=REGION)
    for page in control.get_paginator("list_agent_runtimes").paginate():
        for runtime in page.get("agentRuntimes", []):
            name = runtime.get("agentRuntimeName", "")
            prefix = f"{ORCHESTRATOR_RUNTIME_NAME}-"
            if name == ORCHESTRATOR_RUNTIME_NAME or name.startswith(prefix):
                return runtime["agentRuntimeArn"]
    raise SystemExit(f"No AgentCore Runtime named '{ORCHESTRATOR_RUNTIME_NAME}' in {REGION}.")


def new_session_id() -> str:
    # AgentCore requires a session id of at least 33 characters.
    return f"bench-{uuid.uuid4().hex}{uuid.uuid4().hex[:8]}"


def invoke_turn(client, arn: str, session_id: str, prompt: str) -> dict:
    """Run one turn and collect what the orchestrator streamed."""
    started = time.monotonic()
    steps, text, usage, errors = [], [], None, []
    response = client.invoke_agent_runtime(
        agentRuntimeArn=arn,
        runtimeSessionId=session_id,
        payload=json.dumps({"prompt": prompt}).encode("utf-8"),
    )
    try:
        for line in response["response"].iter_lines():
            if not line:
                continue
            raw = line.decode("utf-8") if isinstance(line, bytes) else str(line)
            raw = raw[len("data: "):] if raw.startswith("data: ") else raw
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                continue
            kind = event.get("type")
            if kind == "step":
                steps.append(event)
            elif kind == "text":
                text.append(event.get("data", ""))
            elif kind == "usage":
                usage = event
            elif kind == "error":
                errors.append(event.get("message", ""))
    except ReadTimeoutError as exc:
        # Record it as a failed turn rather than losing the whole run.
        errors.append(f"client read timeout: {exc}")
    return {
        "latency_s": round(time.monotonic() - started, 2),
        "steps": steps,
        "answer": "".join(text),
        "usage": usage,
        "errors": errors,
    }


def check(expected: dict, result: dict) -> dict:
    """Score a turn against ground truth."""
    steps = result["steps"]
    skills_run = {
        s.get("skill") for s in steps if s.get("event") == "skill_run_started"
    }
    digits = re.sub(r"[,\s]", "", result["answer"])
    delegations = sum(1 for s in steps if s.get("event") == "delegated")
    checks = {
        "no_error": not result["errors"],
        "right_skill": (
            True if expected["skill"] == ANY_SKILL
            else expected["skill"] in skills_run if expected["skill"]
            else not skills_run
        ),
        "figures_exact": all(f in digits for f in expected["figures"]),
        "delegations": delegations >= expected["delegations"],
    }
    checks["passed"] = all(checks.values())
    return checks


def cost(usage: dict | None, prices: dict) -> float | None:
    if not usage or not prices:
        return None
    total = 0.0
    for row in usage.get("byModel", []):
        price = prices.get(row["model"])
        if price is None:
            return None
        total += row["inputTokens"] / 1000 * price["input"]
        total += row["outputTokens"] / 1000 * price["output"]
    return total


def run(scenarios: list[str], repeat: int, prices: dict) -> list[dict]:
    # A skill runner can stream nothing for over a minute while a capable model
    # works, so the botocore default read timeout (60s) is too short.
    client = boto3.client(
        "bedrock-agentcore", region_name=REGION, config=Config(read_timeout=300)
    )
    arn = find_orchestrator_arn()
    runs = []
    for name in scenarios:
        for rep in range(repeat):
            session_id = new_session_id()
            print(f"  -- {name} rep {rep + 1} session={session_id}")
            turns = []
            for index, expected in enumerate(SCENARIOS[name]):
                result = invoke_turn(client, arn, session_id, expected["prompt"])
                result["checks"] = check(expected, result)
                result["cost"] = cost(result["usage"], prices)
                result["turn"] = index + 1
                turns.append(result)
                totals = (result["usage"] or {}).get("totals", {})
                print(
                    f"  {name:<16} rep {rep + 1} turn {index + 1}: "
                    f"in={totals.get('inputTokens', '?')} "
                    f"out={totals.get('outputTokens', '?')} "
                    f"calls={totals.get('calls', '?')} {result['latency_s']}s "
                    f"{'PASS' if result['checks']['passed'] else 'FAIL'}"
                    + "".join(
                        f" !{k}" for k, ok in result["checks"].items()
                        if not ok and k != "passed"
                    )
                )
            runs.append({
                "scenario": name, "repetition": rep + 1,
                "session_id": session_id, "turns": turns,
            })
    return runs


def _session_total(run: dict, field: str) -> float:
    return sum(((t["usage"] or {}).get("totals", {}).get(field, 0)) for t in run["turns"])


def _role_input(run: dict, role: str) -> int:
    return sum(
        row["inputTokens"]
        for t in run["turns"]
        for row in (t["usage"] or {}).get("byModel", [])
        if row["role"] == role
    )


def _mean(values: list[float]) -> str:
    if not values:
        return "-"
    mean = statistics.mean(values)
    spread = f" ±{statistics.stdev(values):.0f}" if len(values) > 1 else ""
    return f"{mean:,.0f}{spread}"


def summarize(runs: list[dict]) -> str:
    lines = [
        # One header row, split for line length. The + is explicit so the two halves
        # are not mistaken for two list items with a missing comma.
        "| Scenario | Input tokens | Output tokens | Model calls | Runner input | "
        + "Latency (s) | Cost (USD) | Passed |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name in dict.fromkeys(r["scenario"] for r in runs):
        group = [r for r in runs if r["scenario"] == name]
        passed = sum(t["checks"]["passed"] for r in group for t in r["turns"])
        total_turns = sum(len(r["turns"]) for r in group)
        lines.append(
            f"| {name} | {_mean([_session_total(r, 'inputTokens') for r in group])} | "
            f"{_mean([_session_total(r, 'outputTokens') for r in group])} | "
            f"{_mean([_session_total(r, 'calls') for r in group])} | "
            # The tokens the skill's (typically more capable) model receives.
            f"{_mean([_role_input(r, 'runner') for r in group])} | "
            f"{statistics.mean(t['latency_s'] for r in group for t in r['turns']):.1f} | "
            f"{_mean_cost(group)} | {passed}/{total_turns} |"
        )
    return "\n".join(lines)


def _mean_cost(group: list[dict]) -> str:
    """Mean session cost, or '-' when any model in the group has no price."""
    costs = []
    for run in group:
        turn_costs = [t["cost"] for t in run["turns"]]
        if any(c is None for c in turn_costs):
            return "-"
        costs.append(sum(turn_costs))
    return f"{statistics.mean(costs):.4f}" if costs else "-"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--scenario", nargs="*", default=list(SCENARIOS), choices=list(SCENARIOS))
    parser.add_argument("--prices", type=Path, help="JSON of list prices per 1,000 tokens")
    args = parser.parse_args()

    prices = json.loads(args.prices.read_text()) if args.prices else {}
    runs = run(args.scenario, args.repeat, prices)

    RESULTS_DIR.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = RESULTS_DIR / f"benchmark-{stamp}.json"
    out.write_text(json.dumps(runs, indent=2, ensure_ascii=False))
    table = summarize(runs)
    (RESULTS_DIR / f"benchmark-{stamp}.md").write_text(table + "\n")
    print("\n" + table)
    print(f"\nRaw results: {out}")


if __name__ == "__main__":
    main()
