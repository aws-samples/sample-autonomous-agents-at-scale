# Concepts to files

This sample keeps each concept in its own file so the code teaches the pattern
without being diluted by protocol and session plumbing. The plumbing lives under
`agents/orchestrator/_platform/` and is intentionally kept out of the concept files.

## Where each concept lives

| Concept | File |
|---|---|
| Runtime entrypoint (thin, wires everything) | `agents/orchestrator/agent.py` |
| Orchestrator behavior and the discovery flow | `agents/orchestrator/system_prompt.py` |
| Catalog discovery: skills by reference, peers by their cards | `agents/orchestrator/skills.py` |
| Skill execution: run a skill by reference in a short-lived runner | `agents/orchestrator/skill_runner.py` |
| Per-capability model selection (the economy) | `agents/orchestrator/model_policy.py` |
| Tool capability: Gateway semantic search and execution, scoped to a skill | `agents/orchestrator/gateway.py` |
| Agent capability: delegate to a peer over A2A | `agents/orchestrator/delegation.py` |

## Where the plumbing lives (isolated on purpose)

| Plumbing | File |
|---|---|
| Registry client, record schema extraction, provider resolution | `agents/orchestrator/_platform/registry.py` |
| SKILL.md frontmatter parsing | `agents/orchestrator/_platform/frontmatter.py` |
| Gateway MCP session reuse, reconnection and credential handling | `agents/orchestrator/_platform/mcp_session.py` |
| Semantic step events shared by the orchestrator and the runner | `agents/orchestrator/_platform/events.py` |
| Tools bound to one skill's providers, for a runner | `agents/orchestrator/_platform/scoped_tools.py` |
| Per-request state (usage, discovered skills) | `agents/orchestrator/_platform/request.py` |
| Token usage per model call, by role and model | `agents/orchestrator/_platform/usage.py` |

## The two-layer model

- **Intent and governance layer = the Skill.** A skill is the business-specific
  recipe: the objective, the procedure, the response format, the validated model,
  and the providers the flow needs. The skill narrows the choice space, which is
  what keeps the agent's selection bounded. A skill earns its place when there is a
  procedure to govern; it is not a gate that every capability must pass through
  (see ADR 002).
- **Resolution layer = the Registry catalog.** The skill names logical things
  (a scope, tool names, peer names); the catalog resolves them to physical things (a
  Gateway URL, an A2A endpoint). No skill carries an endpoint, so infrastructure
  can move without touching business artifacts.

The catalog is reachable two ways, and both are first-class:

| Need | Path | Why |
|---|---|---|
| Run a governed procedure | find a SKILL, run it by reference in a runner bound to the providers it resolves | the procedure is the thing being governed |
| Hand a task to a specialist | find an AGENT, delegate to it | the peer's agent card is already its capability contract |

---

# ADR 001: Skills reference full tool names, and follow the open Skill spec

Status: accepted

## Context

The orchestrator needs to know which provider serves a skill's steps. We
considered three options for how a skill expresses that.

1. **Skill names the tools directly.** Maximum determinism, tightest coupling.
2. **Skill names a logical gateway.** The agent then searches semantically inside
   that gateway only.
3. **Skill declares abstract capability tags**, and the platform resolves tags to
   tools via catalog metadata.

We initially implemented option 3 with a custom `required_capabilities` field and
a `capability` tag attached to each tool in the MCP record. Two problems surfaced.

The tag was our own invention, not part of any schema. It lived in a hardcoded
table in the deploy script, so it had to be kept in sync with the tools actually
deployed, and it degraded silently to the tool name when absent. Records created
through URL synchronization never carry it, because the Registry populates tool
metadata from the MCP endpoint and knows nothing about our tag.

Option 3 also depended on an unverified assumption: that the Registry's semantic
search indexes both the server description and the synchronized tool descriptions.
The documentation confirms those fields are stored on the record, but does not
state which are indexed for search.

## Decision

Skills reference **full tool names**, as the Gateway exposes them, and we accept
that coupling as part of a published contract.

Skills follow the [Agent Skills specification](https://agentskills.io/specification)
exactly. No custom top-level frontmatter fields.

| Need | Field | Why |
|---|---|---|
| Which tools the skill may use | `allowed-tools` | The spec's field for pre-approved tools. Space-separated, full names including the target prefix. |
| Which provider or system hosts them | `compatibility` | The spec's field for environment requirements. Names the logical gateway. |
| Which model is validated for the skill | `metadata` | The spec's escape hatch for properties it does not define. Prefixed keys avoid collisions. |
| Which A2A capability to delegate to | `metadata` | Same reason. |
| Discovery | `description` | The spec specifies it should carry keywords that help agents identify relevant tasks, and it is loaded at startup for every skill. |

MCP records are published with **URL synchronization** rather than a hand-written
tool inventory. The Registry fetches server and tool metadata from the endpoint,
so the catalog carries tool names exactly as the Gateway exposes them.

## Why the coupling is acceptable

Tool names are stable against infrastructure churn. A tool's name is
`${target_name}___${tool_name}` ([Gateway tool naming](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-tool-naming.html)),
built only from names we declare. Recreating a gateway changes its URL, which
lives in the MCP record and nowhere else. No generated identifier enters a tool
name.

This makes the target's `Name` a **public contract**. Renaming a target
propagates to every skill that references its tools, and that is intended:
renaming a target changes the capability contract, so dependents should be
revised. Recreating infrastructure does not.

Determinism also removes a dependency on undocumented behavior. Resolution
matches names exactly, so it does not matter which fields the Registry indexes
for semantic search.

## Consequences

- A skill needs both `compatibility` and `allowed-tools`. The target prefix
  guarantees uniqueness *within* a gateway, not *across* gateways: two gateways
  can each have a target named `finops`. The scope disambiguates.
- Skills are technical artifacts. A business expert should author them with an
  assistant that produces conforming frontmatter and validates it, rather than by
  hand. Authoring tooling is the accessibility answer, not a simplified format.
- `allowed-tools` is marked experimental in the spec. We use it because it is the
  semantically correct field and we are the consumer of the value. The
  alternative, a `metadata` key, is stable but less expressive. We do not do both,
  to avoid two sources of truth.
- Enforcement of *what the agent may call* stays where it belongs: IAM and the
  Gateway's authorization. The skill's tool list is the intent contract, not the
  security boundary. Scale that boundary to the risk of the capability, and do not
  rely on prompt adherence for capabilities with side effects.

## Verified on a live account

These were open questions when the ADR was written and have since been confirmed
by deploying the sample:

- **The tool prefix uses three underscores.** A synchronized MCP record lists
  `team___get_active_projects`, so `${target}___${tool}` is correct. The CDK README
  and one AWS blog show two underscores; the developer guide's three is right.
- **The prefix is the target name, not the gateway name.** The gateway is named
  `autonomous-agents-at-scale-team-tools` while its tools are prefixed `team`,
  confirming that renaming a gateway does not affect any skill. This was exercised
  for real: the gateways had to be renamed to avoid a name collision in the
  account, and no `allowed-tools` value changed.
- **URL synchronization works against an IAM-authorized Gateway,** and populates
  the inventory at `descriptors.mcpServer.additionalData.tools.data`.
- **Synchronization renames the record** to the MCP server's own name, so each
  record is named after its gateway to keep redeploys idempotent.
- **Descriptor names**: `a2aAgentCard` (not `a2a`), with the card as a JSON string
  in `data`. The Registry validates it against the A2A Agent Card schema, so
  `protocolVersion`, `capabilities`, the default input/output modes, and `tags` on
  each skill are all required.
- **Update uses a different shape than create**, wrapping optional fields in
  `{"optionalValue": ...}`.
- **A local module must not share a name with an installed package.** Direct code
  deployment flattens agent files next to dependencies, so `a2a.py` was shadowed by
  the `a2a` package from `strands-agents[a2a]`, and the runtime failed to start.
  The module is now `delegation.py`, and the packaging step fails loudly on any
  future collision.
- **Initialization must finish within 30 seconds.** The agent is therefore built on
  first request, and credentials are resolved on first use rather than at import.
  Note that a start-up crash is reported as an initialization timeout, so check the
  runtime's log group before assuming the cause is slowness.
- **The registry's MCP endpoint needs more than the three documented data-plane
  actions.** Granting only `SearchDiscoverableRegistryRecords`,
  `ListDiscoverableRegistryRecords` and `BatchGetDiscoverableRegistryRecord`
  returns 403 from the endpoint, because the MCP handshake and tool listing are
  authorized by a separate action, `agent-registry:InvokeRegistryMcp`. The
  execution role grants that action plus the data-plane reads, scoped to the
  registry resource, and nothing else in the namespace. An earlier version of the
  sample granted `agent-registry:*` as a workaround before the action was
  identified.
- **Unwrap ExceptionGroup before reporting tool errors.** MCP failures surface as
  "unhandled errors in a TaskGroup", which hid the 403 entirely until
  `_platform/errors.py` started unwrapping the group.

## Validated end to end

All four paths were exercised against a live deployment:

| Path | Result |
|---|---|
| FinOps question | discovered `finops-analysis`, escalated to Claude Sonnet, ran the three `finops___` tools, answered from tool data |
| Unpublished capability | agent reported the capability was not published, and did not use the team gateway that already existed |
| Live publish of the team skill | same question then discovered `team-management`, selected Claude Haiku, and ran the `team___` tools, with no infrastructure change and no agent redeploy |
| A2A delegation | discovered `cost-estimation`, stayed on the economical default model, and delegated to the `cost-estimator` peer runtime |

The model selection is visible per capability: Sonnet for cost analysis, Haiku for
team lookups, and the economical default for coordinating a delegation. That run
used inline skill execution and Nova 2 Lite as the default (see ADR 003). Skills
now run in isolated runners, the default is Claude Haiku 5.5, which chose the
context to hand a runner more reliably at a lower price, and the two FinOps skills
declare Claude Sonnet 5.5 and Claude Opus 5.5.

## Open items to validate on a live account

- The exact number of underscores in the tool prefix. The developer guide
  specifies three (`___`); a CDK example and one AWS blog show two. We use three.
  A mismatch breaks Lambda routing silently.
- Whether URL synchronization works against an IAM-authorized Gateway.
- The schema of the structured skill payload (`agentSkillsDefinition.data`). It is
  undocumented, so we keep the skill in `additionalData.skillMd` only.

## How the Registry stores a skill

The Registry treats SKILL.md as an opaque blob. `agentSkillsDefinition` holds
`data` (a structured definition, undocumented schema), `dataSchemaVersion`, and
`additionalData.skillMd.data` (the markdown, up to 100 KB). It does not parse or
validate frontmatter, so conformance to the open spec is enforced by authoring
tooling, not by the platform.

---

# ADR 002: Peer agents are discovered directly; a skill is for orchestration

Status: accepted (supersedes the delegation part of ADR 001)

## Context

ADR 001 established that a skill declares the providers a task needs. Applying that
uniformly, the first implementation required a SKILL record for every delegation:
the skill named one peer in `metadata.agentcore-delegate-to`, and the orchestrator
could only delegate after activating it.

That produced two skills, `cost-estimation` and `architecture-review`, whose entire
content was "delegate this to that agent". They declared no procedure, no tools, and
no response format. Worse, the model could discover an AGENT record on its own but
never act on it, because the discovery result carried no endpoint. Publishing a
skill became mandatory paperwork for a capability the catalog already described.

## What the standards say

The A2A specification defines **Curated Registries (Catalog-Based Discovery)** as a
first-class discovery strategy for enterprise environments. Servers publish their
agent cards to a registry, clients query it by criteria such as skills, and the
registry returns matching cards. The listed advantage is capability-based discovery
([A2A Agent Discovery](https://a2a-protocol.org/latest/topics/agent-discovery/)).

The AWS Agent Registry documentation is explicit that an agent record "contains an
agent card that describes the agent's capabilities, skills, and communication
interface per the A2A protocol specification"
([registry concepts](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/registry-concepts.html)).
The card already carries the agent's skills. The registry's stated purpose is to let
"both human users and AI agents discover the right tools and agents"
([registry](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/registry.html)),
and the A2A-on-Runtime announcement describes agents discovering peers and
coordinating directly. AWS Labs also publishes a registry dedicated to storing and
searching agent cards
([a2a-agent-registry-on-aws](https://github.com/awslabs/a2a-agent-registry-on-aws)).

Wrapping a peer in a skill therefore duplicates a contract the card already states,
and contradicts the discovery strategy both the protocol and the platform prescribe.

## Decision

Delegation does not require a skill. `find_agents` queries the catalog for AGENT
records and returns each peer's advertised skills together with its endpoint, so the
orchestrator can delegate immediately.

A skill is used when there is a procedure worth governing: an order of steps,
business rules, a response format, and the model validated for the task. Such a
skill may orchestrate tools, peer agents, or both. Peers it orchestrates are listed
in `metadata.agentcore-agents`, space-separated, mirroring the `allowed-tools`
convention.

The catalog now demonstrates all three shapes:

| Skill | Providers | What it shows |
|---|---|---|
| `finops-analysis` | tools | a procedure over gateway tools |
| `cost-optimization-review` | tools plus two peers | a skill orchestrating a mixed flow |
| (none) | a peer, found directly | plain delegation, no skill involved |

## Why governance is not weakened

The concern behind the original design was governance. It is already handled where
it belongs: the Registry gates every record, including AGENT records, through its
approval workflow, and administrators control what appears in search results
([key capabilities](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/registry-key-capabilities.html)).
An unapproved peer is not discoverable, so no skill is needed to gate it. Access
control remains in IAM, as ADR 001 established.

## Consequences

- Publishing a specialist makes it usable immediately, with no companion skill.
- A skill may name several peers, and the skill body decides the order in which
  they are used. That ordering is precisely what a skill adds.
- Per-capability model selection still holds, and now operates at two levels: a
  skill selects the model it runs on, and each peer runs its own validated model. During plain delegation the orchestrator stays on the economical default,
  which is correct, because the specialist carries the cost of its own reasoning.
- The orchestrator emits a new step event, `agent_discovery`, so choosing the direct
  path is visible rather than implicit.

---

# ADR 003: A skill runs in an isolated runner, never in the orchestrator

Status: accepted. Chosen over inline execution after both were built and measured
on the deployed sample.

## Context

The first version ran a skill inline: the orchestrator activated it and ran it
itself. Activation returned the whole SKILL.md as a tool result, so the skill's
instructions stayed in the orchestrator's history for the rest of the session.
Each later model call re-sent them, together with every tool call and result of
that skill. Activating the same skill again added a second copy, and activating
another skill added its instructions on top. When a skill escalated the model, the
more capable model also received the whole conversation so far, discovery included.

The native Strands `AgentSkills` plugin behaves the same way on this point: it
manages the catalog of skill metadata in the system prompt, but an activated skill's
instructions arrive as a tool result and remain in the history.

## Decision

- Discovery returns a skill's catalog reference (its record id) with its name and
  description. The orchestrator chooses from the description and calls `run_skill`
  with the reference, the task and the context. No tool available to it returns a
  skill's instructions, so a skill cannot enter its context. That guarantee comes
  from the tool set, not from the prompt.
- `run_skill` accepts only a reference discovered in the same request, and runs the
  exact record that was read, so the model can neither invent a reference nor drift
  to another revision.
- The platform resolves the skill's providers and model, and builds a runner agent
  for this run only: the skill as its instructions, the skill's model, and tools
  already bound to the skill's Gateway and peers. It starts with no history, and is
  discarded when the run ends.
- The runner's prompt uses the collaborative-mode pattern for hand-offs between
  agents: it states that the agent works inside a larger task, its task and context,
  the expected output and the completion criterion, and confines it to the skill.
  The expected output and the criterion are fixed by the platform; only the task and
  its context come from the orchestrator, and the context reaches the runner exactly
  as written.
- The runner returns a structured outcome (`status`, `answer`, `facts`, `caveats`).
  The orchestrator writes the reply to the user from it, keeping figures as returned.
  This costs one more inference on the economical model, and keeps one voice in the
  conversation.
- The orchestrator stays on the economical default for the whole session. No agent
  switches model mid-conversation, so no history has to stay portable between models.
- The runner's steps stream to the client as they happen, tagged `scope: "skill"`,
  and each turn ends with a `usage` event per role and model.

The runner is internal to the orchestrator: it is not a catalog record and not an
A2A peer. ADR 002 still holds. A peer is an autonomous capability with its own
contract; a skill is a governed procedure; the runner is only where that procedure
executes.

## Evidence

Both modes ran the same circuit twice in one session on the deployed orchestrator:
a plain A2A delegation, the FinOps skill, then the composite skill that orchestrates
tools and both peers (`benchmark/run_benchmark.py`, scenario `demo-circuit`). Costs
are list prices, summed from the AgentCore Observability spans, peers included.

| | Inline | Isolated |
|---|---:|---:|
| Model calls | 37 | 43 |
| Input tokens | 331,012 | 223,742 |
| Output tokens | 40,638 | 36,203 |
| Session cost | $0.8446 | $0.4360 (-48.4%) |
| Skill-model input, second pass vs first | +210% | -19% |
| Answer quality (LLM judge against the tools' known figures) | 89.4% | 92.8% |

Isolated mode makes more calls, all of the extra ones on the economical model. What
it removes is the history the skill's model receives, and that grows with the
session: inline's skill-model input tripled on the second pass, while each runner
started from the task and its context alone.

On a single turn the fixed costs dominate, and isolated costs more: in a one-turn
run of the composite skill it used 38% more input tokens. The saving belongs to
sessions, which is the case this sample is about.

A later inline run with Claude Haiku 5.5 as the default showed a governance flaw as
well. With the skill already in its history, the orchestrator ran the skill's tools
again without activating it, so the platform never selected the skill's model: the
composite plan ran on the economical model instead of the one the skill declares.
A runner cannot do this, because the orchestrator never holds the skill.

## Risks, and how they were handled

- **Hand-off loss.** The orchestrator chooses what context the runner gets, and the
  first measurement lost continuity on follow-ups: Amazon Nova 2 Lite often wrote
  "none" when earlier turns mattered. The orchestrator prompt now says what context
  to carry (conclusions over source data, what the user was last told, the outcome
  of the previous run of the same request), and the default model is now Claude
  Haiku 5.5, which chose the context correctly in validation. A size cut and a
  platform-chosen context were rejected: the right context is a judgement only the
  holder of the history can make.
- **Checking the hand-off.** A native Strands steering rule (`LLMSteeringHandler`,
  limited to `run_skill`) reviewed each context before the call. It caught Nova's
  false "none"; with Haiku 5.5 it gave no guidance in five reviews and added about
  $0.008 per session, so it was removed.
- **Rewriting.** The orchestrator rewrites the outcome on a smaller model. Figures
  are passed separately in `facts` and the prompt forbids recomputing them; the
  benchmark checks that they survive.
- **Routing.** The orchestrator chooses a skill from its description only. A runner
  returns `not_applicable` when the request does not fit.

## Consequences

- One execution path: there is no mode to select, and no `skill_mode` field.
- The runner's scope (Gateway, allowed tools, peers) lives in its own bound tools
  rather than in module state, so two runners never share it.
- Inline execution is not part of this sample. Reproducing the comparison means
  rebuilding it: an `activate_skill` tool that returns the SKILL.md and switches the
  orchestrator to the skill's model.

## Found while validating it

These were found and fixed while building and measuring the runner:

- **Pinned versions could not be deployed.** The requirements pinned
  `mcp-proxy-for-aws==0.1.0`, which does not exist on PyPI, and `strands-agents==1.0.0`,
  which has no `ToolContext`. They now pin the versions found in the archive that was
  validated end to end (`strands-agents` 1.54.0 and its companions).
- **A long scope can resolve no Gateway.** The composite skill's `compatibility`
  names its A2A peers as well, and the Registry's semantic search then returned no
  MCP record at all, so its Gateway never resolved. Resolution now retries with the
  tool names alone; matching is still by exact name.
- **A cached Gateway session does not recover.** After one transport failure the MCP
  client's session closes and every later call on it fails with "Connection to the
  MCP server was closed". The Gateway call now reconnects once on that failure. The
  transport error that closed the session was not captured, so the root cause
  remains open.
- **The economical model's default output limit truncates long replies.** Writing
  the composite skill's plan failed with `MaxTokensReachedException` at about 1,000
  tokens. Every model is now built with an explicit `max_tokens` (`MAX_OUTPUT_TOKENS`).
  4096 later proved too low too: the composite skill's runner had its structured
  outcome truncated. The default is now 16384. It is a ceiling, billed only for what
  is generated, but Bedrock reserves it against the tokens-per-minute quota at the
  start of each call, so it is not set to the models' maximum (32768 for the
  smallest one here).
- **A global inference profile also needs the Region-agnostic model ARN.** With
  only the profile ARN and the deploy region's foundation-model ARN, Claude Haiku 5.5
  failed with `AccessDeniedException` on `arn:aws:bedrock:::foundation-model/...`.
  Bedrock authorizes that ARN for global routing with `aws:RequestedRegion` set to
  `unspecified`. The runtime role grants it only through the account's own global
  profiles (`bedrock:InferenceProfileArn` condition). Local runs with an
  administrator profile never show this.

---

# ADR 004: The runtimes run on AgentCore platform V2 (snapshot starts)

Status: accepted

## Context

Cold starts were high and variable. On platform V1, the service default, every cold
start loads the agent's code and dependencies before it can serve a request. The
orchestrator's deployment zip is ~57 MB and the process is wrapped in
`opentelemetry-instrument`, so the first event of a fresh instance took on the order
of a minute.

Platform V2 starts an instance by restoring a snapshot of the already-initialized
process, so start-up stays low and consistent regardless of zip size or concurrency
([platform versions](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-v2-optimize.html)).
It is opt-in per runtime via `platformVersion`; the default is V1.

## Decision

Create and update all three runtimes with `platformVersion=V2`.

`platformVersion` is accepted on both `CreateAgentRuntime` and `UpdateAgentRuntime`,
so a V1 runtime migrates to V2 in place: the ARN is preserved, and the catalog's
AGENT records keep resolving. The pinned deploy-time boto3 was raised to 1.43.118,
the first in the series whose `bedrock-agentcore-control` model carries the field.

## What V2 required of the code

V2 captures start-up work in a snapshot shared by every restored instance, so the
agent must be snapshot-safe. The audit and the one fix:

- **A2A peers must serve `GET /ping`.** The runtime's A2A contract requires a
  `GET /ping` returning 200 `{"status": "Healthy"}`
  ([A2A contract](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-a2a-protocol-contract.html)).
  Strands' `A2AServer` builds the A2A app but adds no such route, so on V2 the health
  check got 404 and the snapshot was never taken; the update failed with "failed its
  health check". V1 tolerated the absence. Each peer now has an `a2a_runtime.py` that
  appends the route to the A2A Starlette app and serves it. The status is constant,
  with no `time_of_last_update`: a timestamp that advances on every ping would keep
  the idle session from timing out (same contract).
- **No per-request value is produced at start-up.** `uuid4()` is called only inside
  the request path (`delegation.py`), never at import. Verified.
- **The catalog and credentials are resolved in the handler, never at start-up.**
  This is already how the orchestrator works, and here it is also what V2 demands: a
  tool inventory cached at start-up would freeze in the snapshot, which is the exact
  anti-pattern the V2 guide calls out. The sample's whole premise is runtime
  discovery, so this alignment is free.
- **Clients are built lazily and reconnect transparently.** The boto3 session and the
  Gateway MCP clients are created on first use and already recover a dropped session
  (ADR 003), which matches V2's "build clients at start-up, expect a transparent
  reconnect after restore".

## Consequences

- Warm starts dropped from ~78s to ~8-12s to the first event (that interval still
  includes discovery and the first inference, not just start-up).
- The first invocation of a *new* runtime version still pays to take the snapshot;
  the saving appears from the second invocation of that version onward.
- `platformVersion` cannot be set on direct code deployment without a boto3 new
  enough to model it. The deploy pin records why 1.43.118 is the floor.

## Open, not done here

- The orchestrator still builds its `Agent` lazily on the first request rather than
  at import. V2 would let the build be captured in the snapshot, trimming the first
  warm call, but moving it to import needs its own snapshot-safety pass (the model
  and tool wiring must hold no per-request or expiring state). Left as a follow-up so
  this change stays about the platform, not the agent's construction.
