# Autonomous Agents at Scale

A governed, cost-optimized operating model for autonomous agents at scale with Amazon Bedrock AgentCore.

This sample shows an autonomous agent whose capabilities are not hardcoded. The agent discovers what it can do at runtime from a governed catalog (AgentCore Registry), and the platform, not the language model, decides which model each capability runs on. Capabilities come in two forms: tools exposed through an AgentCore Gateway (MCP), and specialist agents reached over the A2A protocol. Both are first-class, independently discoverable records in the catalog.

## Table of Contents

1. [Overview](#overview)
2. [Architecture](#architecture)
3. [Core concepts](#core-concepts)
4. [Cost](#cost)
5. [Prerequisites](#prerequisites)
6. [Deployment Steps](#deployment-steps)
7. [Deployment Validation](#deployment-validation)
8. [Running the sample](#running-the-sample)
9. [Security](#security)
10. [Responsible AI considerations](#responsible-ai-considerations)
11. [Next Steps](#next-steps)
12. [Cleanup](#cleanup)
13. [FAQ, Known Issues, and Limitations](#faq-known-issues-and-limitations)
14. [Notices](#notices)
15. [Authors](#authors)

## Overview

An autonomous agent that hardcodes its capabilities does not scale. Every new tool
or specialist means editing, testing and redeploying the agent, and every capability
tends to run on whatever model the agent was built around, whether or not that model
is the economical choice for the task. This sample shows a different operating model:
the agent discovers what it can do at runtime from a governed catalog, and the
platform, not the language model, decides which model each capability runs on. New
capabilities are published to the catalog and become usable with no change to the
agent's code.

**Target audience.** Builders and architects designing multi-agent systems on AWS who
need capabilities to grow without redeploying the agent, and who want model cost
controlled per capability rather than fixed for the whole agent.

**What you will learn.**

- Govern an agent's capabilities through a catalog (AgentCore Registry) instead of
  code, exposing tools over an AgentCore Gateway (MCP) and specialists over the A2A
  protocol.
- Let the platform select the model per capability: an economical default for the
  orchestrator, the model each skill declares for the runner that executes it, and a
  model each peer agent owns.
- Keep a skill out of the orchestrator's context by running it in a short-lived
  runner, so a long session does not carry every skill it used.
- Decide when a capability should be a governed **skill** and when a peer **agent**
  card is contract enough on its own.

**AWS services used.** Amazon Bedrock AgentCore (Runtime, Gateway, and the Agent
Registry), Amazon Bedrock (models), AWS Lambda (tool execution), AWS IAM, and Amazon
CloudWatch with AWS X-Ray for logs and tracing.

Two techniques carry the sample:

- **Governed dynamic capabilities.** The orchestrator queries the AgentCore Registry at runtime. It either runs a skill by reference in an isolated runner bound to the providers that skill resolves, or, when no skill describes the objective, finds a peer agent in the catalog and delegates to it directly. New capabilities are published to the catalog, not coded into the agent.
- **Per-capability model selection.** The orchestrator runs on an economical default model. A skill runs in its own runner, which the platform builds on the model that skill declares as validated. Specialist agents each run their own validated model.

> **This is sample code, for non-production usage.** You should work with your security
> and legal teams to meet your organizational security, regulatory, and compliance
> requirements before deployment.

## Architecture

![Architecture diagram: a web front-end streams a request to the orchestrator agent on Amazon Bedrock AgentCore Runtime. The orchestrator queries the AWS Agent Registry catalog, invokes Amazon Bedrock models, connects to AgentCore Gateways that run FinOps and Team Management tools in AWS Lambda, and delegates to a specialist agent over the A2A protocol.](assets/architecture.png)

**Architecture flow:**

1. **User request** – A thin client sends the question to the orchestrator hosted on AgentCore Runtime, which responds over a streaming invocation.
2. **Skill discovery** – The orchestrator queries the AgentCore Registry for the skill that matches the request (records of type SKILL).
3. **Model selection** – The orchestrator calls `run_skill` with the skill's catalog reference. The platform reads the model the skill declares as validated and builds a short-lived runner on it. The orchestrator stays on the economical default.
4. **Provider resolution** – The platform resolves what the skill declares against the catalog. The skill's `allowed-tools` (full tool names) and `compatibility` (its scope) resolve to a Gateway URL, matched against the tool inventory the MCP record synchronized from the endpoint, before connecting. Peers the skill orchestrates (`metadata.agentcore-agents`) resolve to A2A endpoints through their agent cards.
5. **Execution** – The runner follows the skill's instructions with tools already bound to the resolved Gateway and peers: it runs the authorized tools in AWS Lambda, delegates to a peer, or both. It returns a structured outcome, and the orchestrator writes the reply from it.

When no skill matches, the orchestrator skips straight to the catalog's AGENT records, reads the peer's advertised skills and endpoint from its agent card, and delegates. Plain delegation needs no skill, because the card is already the capability contract. See [docs/CONCEPTS.md](docs/CONCEPTS.md), ADR 002, for the reasoning and the sources.

The agent emits semantic events as it goes (`catalog_search`, `agent_discovery`, `skill_run_started`, `skill_run_completed`, `model_selected`, `gateway_search`, `tool_executed`, `delegated`). The client turns those into labels, which keeps presentation out of the agent.

## Core concepts

The code is organized so each concept lives in its own file. See [docs/CONCEPTS.md](docs/CONCEPTS.md) for the concept-to-file map. The rule of thumb: `agents/orchestrator/*.py` teaches the concepts; `agents/orchestrator/_platform/` isolates the protocol and session plumbing.

### Skill or agent?

This is the question that comes up first when building on this pattern, so the catalog demonstrates all three answers:

| Situation | What to publish | Example in the catalog |
|---|---|---|
| A task needs a procedure over tools: an order of steps, business rules, a response format | a **skill** declaring `allowed-tools` | `finops-analysis` |
| A specialist can own the whole task | an **agent** only; its card is the contract | `cost-estimator`, `well-architected-reviewer` |
| An objective needs several providers in a specific order | a **skill** declaring tools and peers | `cost-optimization-review` |

A skill is worth having when there is a procedure to govern. It is not a gate that every capability has to pass through, and requiring one for plain delegation would only duplicate what the agent card already states.

### A skill runs outside the orchestrator

The orchestrator never loads a skill ([docs/CONCEPTS.md](docs/CONCEPTS.md), ADR 003). Discovery gives it each skill's catalog reference and description. It passes the reference, the task and the context the skill needs from the conversation to `run_skill`, which runs the skill in a short-lived runner agent on the skill's model, with tools bound to the skill's providers. The runner starts with no history and returns a structured outcome (`status`, `answer`, `facts`, `caveats`). The orchestrator's history keeps only that call and that outcome: the SKILL.md, the skill's model and its provider addresses never enter it.

The orchestrator stays on the economical default and writes the final reply, so the conversation keeps one voice. The runner's steps still stream to the client, marked as part of the skill run.

This costs a few more calls on the economical model per skill run, and on a single question it can cost more than running the skill inline. Over a session it costs less, because the skill's model no longer receives the whole conversation: measured on the same two-pass circuit, the isolated runner cut the session cost by 48% and kept answer quality. ADR 003 has the numbers and the trade-offs.

### Runtime platform version

The three runtimes run on AgentCore platform **V2**, which starts an instance by restoring a snapshot of the already-initialized process, so cold starts stay low and consistent instead of reloading the code and dependencies every time ([docs/CONCEPTS.md](docs/CONCEPTS.md), ADR 004). `deploy_runtimes.py` sets `platformVersion=V2`, and the deploy-time boto3 is pinned to the first version that models the field. V2 requires the agent to be snapshot-safe: credentials and the catalog are resolved in the request handler (never at import), ids are generated per request, and the A2A peers serve the `GET /ping` health check the runtime contract requires. The first invocation of a new runtime version still pays to take the snapshot; the saving appears from the second invocation onward.

## Cost

You are responsible for the cost of the AWS services used while running this sample.
The dominant cost is Amazon Bedrock model usage, and by design that cost tracks the
model each capability declares: the orchestrator runs on an economical model, and
only a skill's runner uses the model that skill requires. All other services here are serverless and priced
per use, so an idle deployment costs almost nothing.

**Assumptions.** Region **US East (N. Virginia)** (`us-east-1`); a light demo workload
of roughly **500 requests per month**; mock tools returning static data (no Cost
Explorer or other paid data-source calls); no provisioned throughput. Model token
counts vary with conversation length, so the model line is the estimate most
sensitive to your usage.

| AWS Service | Dimension | Est. Monthly Cost (USD) | Pricing |
|---|---|---|---|
| Amazon Bedrock (models) | Input/output tokens of the orchestrator and the skill runners | Variable (dominant) | [Pricing](https://aws.amazon.com/bedrock/pricing/) |
| Amazon Bedrock AgentCore | Runtime hosting (3 agents), Gateway, Registry | Variable, usage-based | [Pricing](https://aws.amazon.com/bedrock/agentcore/pricing/) |
| AWS Lambda | ~1.5K invocations, 128 MB, <1s each | < $0.05 (often free tier) | [Pricing](https://aws.amazon.com/lambda/pricing/) |
| Amazon CloudWatch + AWS X-Ray | Logs and traces for the light workload | < $1.00 | [CloudWatch](https://aws.amazon.com/cloudwatch/pricing/), [X-Ray](https://aws.amazon.com/xray/pricing/) |
| Amazon S3 | Deploy artifact bucket (a few MB) | < $0.10 | [Pricing](https://aws.amazon.com/s3/pricing/) |

> AgentCore pricing dimensions evolve while the service is new; confirm current rates
> on the pricing page before you rely on an estimate. For a tailored figure, build one
> in the [AWS Pricing Calculator](https://calculator.aws/) with your own token volumes.
> Bedrock model rates depend on the specific models you enable in place of the ones the
> catalog declares.

## Prerequisites

- **Python 3.11 or later**, and **AWS CLI v2**.
- An **AWS account** with Amazon Bedrock AgentCore available, and model access enabled
  for the models the sample uses: `global.anthropic.claude-haiku-5-5` (orchestrator default),
  `global.anthropic.claude-sonnet-5-5` (`finops-analysis`),
  `global.anthropic.claude-opus-5-5` (`cost-optimization-review`),
  `global.anthropic.claude-haiku-4-5-20251001-v1:0` (`team-management`) and
  `global.anthropic.claude-sonnet-5` (the cost-estimator peer). Swap them in the
  skills' `metadata.agentcore-model` if you prefer others, and update the runtime
  role's model list in `infrastructure/template.yaml` to match.
- **Region**: developed and validated in `us-east-1`. AgentCore availability varies
  by region, so check before changing it.
- **Permissions**: deploying creates IAM roles, Lambda functions, AgentCore
  Gateways, AgentCore Runtimes, a registry, and an S3 bucket. The deploy was run
  with administrator access; a tightly scoped policy for it has not been derived.

Set up a virtual environment **inside this directory**, so the sample is
self-contained:

```bash
cd autonomous-agents-at-scale
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
```

Every command below assumes that environment is active. Nothing here depends on a
virtual environment outside this directory.

- An AWS account with Amazon Bedrock AgentCore enabled and access to the referenced Bedrock models
- AWS CLI configured
- Python 3.11+
- The AgentCore CLI (for CodeZip deployment of the agents)

## Deployment Steps

With the virtual environment active and credentials configured:

```bash
./deploy.sh
```

That runs four stages in dependency order, and takes several minutes, mostly
packaging the agents' ARM64 dependencies:

1. **CloudFormation** — Lambda tool functions, two AgentCore Gateways with their
   targets, and the IAM roles.
2. **The two A2A specialists** on AgentCore Runtime. They depend on nothing in the
   catalog, so they go first and their ARNs become catalog records.
3. **The governed catalog** — the MCP, AGENT and SKILL records. This prints
   `REGISTRY_ID`.
4. **The orchestrator**, which receives `REGISTRY_ID` so it can reach the catalog.

The script ends by printing the orchestrator ARN and the command to start the demo
client. Override defaults with `STACK_NAME` and `AWS_REGION`.

If `python3` on your PATH is not the interpreter with boto3, point the scripts at
the right one:

```bash
PYTHON_BIN=$(which python) ./deploy.sh
```

## Deployment Validation

The deploy prints `REGISTRY_ID` and the orchestrator ARN. Confirm the three layers:

```bash
# 1. Tool infrastructure: two gateways, two Lambdas, three roles
aws cloudformation describe-stacks --stack-name autonomous-agents-at-scale \
  --query "Stacks[0].StackStatus" --output text     # expect CREATE_COMPLETE or UPDATE_COMPLETE

# 2. Three runtimes READY (orchestrator plus the two A2A specialists)
aws bedrock-agentcore-control list-agent-runtimes \
  --query "agentRuntimes[?contains(['orchestrator','costEstimator','waReviewer'], agentRuntimeName) || starts_with(agentRuntimeName,'orchestrator-') || starts_with(agentRuntimeName,'costEstimator-') || starts_with(agentRuntimeName,'waReviewer-')].[agentRuntimeName,status]" \
  --output table

# 3. Catalog records APPROVED: 2 MCP, 2 AGENT, 3 SKILL
aws agent-registry-control list-registry-records --registry-id "$REGISTRY_ID" \
  --query "registryRecords[].[name,recordType]" --output table
```

The MCP records should list tool names carrying the target prefix, for example
`finops___get_cost_breakdown`. That confirms synchronization pulled the inventory
from the gateway endpoint.

## Running the sample

Invoke the orchestrator directly, or start the demo client:

```bash
source .venv/bin/activate && python frontend/server.py   # http://127.0.0.1:8001
```

That is the whole command. The client finds the deployed orchestrator by listing the
runtimes in the account it is authenticated against, so there is no ARN to pass and
no account id in the source. Set `AGENT_RUNTIME_ARN` to pin a specific runtime, or
`ORCHESTRATOR_RUNTIME_NAME` if you renamed it.

`GET /health` reports which runtime was resolved:

```json
{"status": "ok", "region": "us-east-1", "runtime": "orchestrator-mQDxM3Cj4p"}
```

Starting it again later needs only valid credentials, since the deployed
infrastructure persists. If `/health` reports an error, the credentials have expired
or the sample is not deployed in that region.

The client is a local demo tool with no user authentication, bound to `127.0.0.1`.
It uses the AWS credentials of the process to invoke the runtime, so it rejects
requests that its own page did not make (see [Security](#security)). Put an
authenticating layer in front of it before exposing it on a network.

Each browser gets its own runtime session via a cookie. Two notes that otherwise
look like bugs:

- Asking the same question twice in one conversation may produce no steps, because
  the agent already has the answer in its session context and does not need to
  rediscover the capability. Use "New conversation" to see the full flow again.
- Set `PORT` to override the port. It defaults to 8001 rather than 8000 to avoid
  a browser serving a cached page from another app on the same origin. Open the
  client at `http://127.0.0.1:<PORT>` or `http://localhost:<PORT>`; any other host
  name gets a 403.

Four prompts exercise the whole model:

| Prompt | What it demonstrates |
|---|---|
| "What did we spend last month on AWS?" | discovery, a skill runner on Claude Sonnet 5.5, gateway tools |
| "Who is on the data-engineering team?" | the capability is not published yet, so the agent says so |
| (publish the team skill, then ask again) | a capability switched on with no infrastructure change |
| "Estimate the monthly cost of 3 m5.large plus one db.t3.medium" | direct delegation to a peer found in the catalog, with no skill involved |
| "Give me a cost optimization plan for last month's spend" | a skill orchestrating tools and both peers in one flow |

Publish the team skill live, without redeploying anything:

```bash
python registry/setup_registry.py --publish-team --region us-east-1
```

The agent steps make the platform's decisions visible. A FinOps question runs the
skill in a runner, and the runner's steps are tagged `scope: "skill"`:

```
catalog_search        recordType=SKILL
skill_run_started     finops-analysis
  model_selected      global.anthropic.claude-sonnet-5-5
  tool_executed       finops___get_cost_breakdown
  tool_executed       finops___get_cost_trend
  tool_executed       finops___get_savings_recommendations
skill_run_completed   finops-analysis: completed
```

A team question runs its runner on Claude Haiku 4.5 instead. A plain cost estimate
emits `agent_discovery` and stays on the economical default while the specialist does
the reasoning on its own validated model. That is per-capability model selection in
practice, and it operates at two levels: each skill picks its runner's model, and each
peer runs its own.

Every turn also ends with a `usage` event: model calls and tokens per role
(`orchestrator` or `runner`) and model.

### Measuring a session

`benchmark/run_benchmark.py` replays scripted conversations against the deployed
orchestrator, each in a fresh session, and reports tokens per role and model, model
calls, latency and correctness against the mock tools' known figures:

```bash
AWS_PROFILE=<profile> python benchmark/run_benchmark.py --scenario demo-circuit --repeat 1
```

The scenarios cover a single skill, the same skill twice, a topic switch through a
plain delegation, the composite skill, the demo circuit run twice in one session, and
a longer mixed session. Pass `--prices` with list prices per 1,000 tokens to add cost;
prices are not built in because they change. Results go to `benchmark/results/`,
which is not committed. A session takes minutes, most of it in the composite skill,
so start with one scenario and one repetition.

## Security

**What enforces the agent's permissions.** The agent chooses which capabilities to
use, but it cannot grant itself any. The runtime execution role in
`infrastructure/template.yaml` limits which models it can invoke (the five the
catalog declares), which gateways and peer runtimes it can reach, and which registry
actions it can call (read-only discovery). Gateway and runtime access is scoped to
the deploy account and Region. Each Gateway authorizes callers with IAM and only
exposes the tools of its own targets. A skill runner's tools also refuse tools
outside the skill's `allowed-tools`, but that is a contract check in agent code, not
a security boundary. The system prompt and the skills describe intended behavior;
IAM and the Gateway enforce it.

**Runtime endpoints.** The three runtimes use `networkMode: PUBLIC`, which means
they are reached through the public AgentCore endpoint. Every invocation is
SigV4-signed and authorized by IAM (`bedrock-agentcore:InvokeAgentRuntime`), so the
endpoint is not open to unauthenticated callers. Use VPC network mode if traffic
must stay on private networking.

**Demo client.** `frontend/server.py` invokes the agent with your AWS credentials.
Binding to `127.0.0.1` keeps other machines out, but not other web pages open in
your browser, so the client also:

- accepts only `Host: 127.0.0.1:<PORT>` or `localhost:<PORT>`, which blocks DNS
  rebinding;
- rejects any request whose `Origin` is not the client's own, or whose
  `Sec-Fetch-Site` is not `same-origin` or `none`, which blocks cross-site requests;
- requires its session cookie (`HttpOnly`, `SameSite=Strict`, 256 random bits from
  `secrets`) on `/chat` and `/reset`, so a request another site initiates arrives
  without it and is refused;
- renders model output by building DOM nodes with `textContent`, never `innerHTML`,
  so text the model was steered into writing cannot become markup or a link.

**Optional Amazon Bedrock Guardrail.** The sample deploys without a guardrail so it
runs with no extra setup. To add one, create a guardrail in Amazon Bedrock (enable
the prompt-attack filter and the content filters that fit your use case), publish a
version, and deploy with:

```bash
GUARDRAIL_ID=<guardrail-id> GUARDRAIL_VERSION=<version> ./deploy.sh
```

The guardrail is then applied to every model call the orchestrator, the skill
runners and both peers make, and the runtime role gets `bedrock:ApplyGuardrail` on
that guardrail only. We recommend a guardrail for any production deployment. It
screens content going into and out of the model, including tool and peer results; it
does not replace the IAM scoping above.

## Responsible AI considerations

- **Human oversight.** The agent acts on its own within a turn: it picks a skill or
  peer, calls tools and delegates without asking. In this sample every tool is
  read-only and returns mock data, so no action changes anything. If you connect
  tools that write, spend money or contact people, add a human approval step before
  those calls, and review the agent steps the client shows for each turn.
- **Model limitations and hallucination.** The models can produce wrong figures,
  invented services or recommendations that do not apply to your account, stated
  with confidence. Skills ask the runner to answer from tool data and to report
  caveats, and the benchmark checks answers against the mock tools' known figures,
  but neither guarantees a correct answer. Treat the output as a draft for a person
  to verify, especially cost estimates from the peer agents, which use no live
  pricing data.
- **Prompt injection from tool and peer output.** Tool results, peer replies and
  catalog records all enter the model's context, and text in them can try to
  redirect the agent. The sample limits the impact: the runtime role can only reach
  this account's gateways and runtimes and only read the catalog, the tools are
  read-only, a skill runner's tools refuse tools outside its skill's contract, and
  the client never renders model output as HTML. Only publish catalog records and
  connect tools and peers you trust, and consider the optional guardrail's
  prompt-attack filter.
- **Autonomous selection of models and capabilities.** The orchestrator decides at
  runtime which skill, tools and peers to use, and the platform builds each skill
  runner on the model the skill declares. The prompt does not enforce any of this.
  What the agent can actually do is bounded by IAM (the models, gateways, runtimes
  and registry actions the runtime role allows) and by the Gateway (the tools each
  target exposes). Only approved catalog records are discoverable. The sample's
  registry auto-approves records (`APPROVE_ALL` in `registry/setup_registry.py`) so
  the demo needs no manual step; in production, use manual approval and review a
  skill's `allowed-tools`, its model and the peers it names before approving it.

## Next Steps

- Add an authoring assistant that helps a business expert write and validate a conforming SKILL.md, so skills stay spec-compliant without requiring the author to know the schema.
- Explore resolving providers purely from semantic descriptions, trading determinism for looser coupling, once the Registry's indexed fields are documented.
- Add a container build variant for agents that need system-level dependencies.
- Write up the operating model as long-form guidance (for example, AWS Prescriptive Guidance) to complement this runnable sample.

## Cleanup

```bash
./cleanup.sh
```

## FAQ, Known Issues, and Limitations

**Why does asking the same question twice sometimes show no steps?**
Conversation context persists per session. If the agent already has the answer, it
does not rediscover the capability. Use "New conversation" in the client to see the
full flow again.

**Why is the demo client bound to `127.0.0.1` with no authentication?**
It is a local demonstration tool. It uses the AWS credentials of the process to invoke
the runtime, so it is deliberately not exposed on a network. Put an authenticating
layer in front of it before exposing it anywhere.

**A runtime failed to start with a 30-second initialization timeout. Is it just slow?**
Usually not. A start-up crash on AgentCore Runtime surfaces as a 30s initialization
timeout. Check the runtime's CloudWatch log group for the real error (a missing model
grant and an import error both show up this way).

**A capability is published but the agent says it cannot do it.**
Skill descriptions are the discovery vector. If a description is vague, the agent may
not match it, or may run a near-miss. Descriptions should state what the skill
does *and when to use it*.

### Known issues and limitations

- **Region.** Developed and validated in `us-east-1`. AgentCore availability varies by
  region; confirm before changing it.
- **Model access.** The models the catalog declares must be enabled in your account
  (see Prerequisites), or the orchestrator or a skill runner fails. Swap them in the skills'
  `metadata.agentcore-model` if you prefer others.
- **Reliability.** The tool Lambdas have no dead-letter queue and no retry logic, which
  is acceptable for a sample but not for production.
- **IaC coverage.** Tool infrastructure is CloudFormation; the AgentCore Registry and
  the Runtime agents are provisioned by `registry/setup_registry.py` and the AgentCore
  CLI, because the Registry has no CloudFormation support yet.
- **Permissions.** The deploy was exercised with administrator access; a tightly scoped
  deploy-time policy has not been derived. The runtime and gateway *execution* roles in
  the template are already least-privilege.
- **Demo client read timeout.** The longest turn (the composite skill's runner on
  Claude Opus 5.5, delegating to two peers) can go more than 60s between streamed
  chunks. The client raises the botocore read timeout to 300s so it does not abort a
  run the agent is still working on; a turn longer than that would still time out on
  the client while the agent keeps going.
- **Validation basis.** The end-to-end flow and the deploy were run on a live account.
  The skill runner was measured end to end on the deployed runtime, against the
  deployed catalog, gateways and peers. Unit tests run without AWS
  (`python -m pytest tests/unit -q`); `tests/integration` runs the orchestrator and a
  runner on the real Strands agent loop with scripted models and skips unless the orchestrator's
  requirements are installed. Items noted above as documentation-based have not all
  been exercised on every supported configuration.

## Notices

*Customers are responsible for making their own independent assessment of the information in this document. This document: (a) is for informational purposes only, (b) represents AWS current product offerings and practices, which are subject to change without notice, and (c) does not create any commitments or assurances from AWS and its affiliates, suppliers or licensors. AWS products or services are provided "as is" without warranties, representations, or conditions of any kind, whether express or implied. AWS responsibilities and liabilities to its customers are controlled by AWS agreements, and this document is not part of, nor does it modify, any agreement between AWS and its customers.*

## Authors

- Neuton Assis — Enterprise Solutions Architect, AWS

---

*Last validated: September 2026, in `us-east-1`.*
