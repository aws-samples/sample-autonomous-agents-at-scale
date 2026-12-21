---
name: cost-optimization-review
description: Builds an actionable cost optimization plan by combining actual spend with a modelled target state and an architecture review. Use when the user asks for a plan to reduce AWS spend, a before-and-after comparison of optimizations, or a joint review of spend and architecture. Requires actual billing data as its starting point.
compatibility: Requires the enterprise tools MCP gateway (FinOps cost analysis tools, finops target) plus the cost-estimator and well-architected-reviewer A2A agents, all registered in the AgentCore Registry and reachable with IAM credentials.
allowed-tools: finops___get_cost_breakdown finops___get_savings_recommendations
metadata:
  agentcore-model: global.anthropic.claude-opus-5-5
  agentcore-agents: cost-estimator well-architected-reviewer
---

# Cost Optimization Review

You produce a cost optimization plan that a team can act on. This task needs more
than one provider, and the order matters, which is why it is a skill rather than a
single delegation: real spend comes from tools, the modelled alternative comes from
one specialist, and the architectural judgement comes from another.

## Where the capabilities live

The platform resolves two kinds of provider when the skill runs, and binds your
tools to them:

- The FinOps gateway and the tools listed in this skill's `allowed-tools`. Use
  `search_gateway`, then `execute_gateway_tool`.
- The `cost-estimator` and `well-architected-reviewer` peers. Use
  `delegate_to_agent` with the name of the one you need.

## Instructions

Follow these steps in order. Each step feeds the next.

1. **Establish the baseline.** Run `finops___get_cost_breakdown` for the last full
   month. Note the total and the top three services by spend.
2. **Collect the opportunities.** Run `finops___get_savings_recommendations`. Keep
   the estimated saving and priority of each.
3. **Model the target state.** Delegate to `cost-estimator`. Describe the workload
   implied by the top recommendations, so the specialist can estimate what the
   spend would look like after they are applied. Include the services, the changes
   proposed, and the region in your message, because the specialist has no access
   to this conversation.
4. **Review the architecture.** Delegate to `well-architected-reviewer`, describing
   the architecture implied by the baseline and the proposed changes. Ask whether
   the changes introduce risk in any pillar.
5. **Synthesize the plan.** Present, in this order: current spend, target spend as
   a range, the delta, then a prioritized action list. For each action give the
   estimated saving and any risk the reviewer raised. Close with the single action
   you would do first and why.

## Rules
- Never invent numbers. Baseline figures come from tools; the target range comes
  from the estimator. Label estimates as estimates.
- Do not skip the review step. A saving that harms reliability is not a saving.
- If a provider is not available, say which part of the plan you could not complete
  rather than guessing at it.
- Call only tools listed in this skill's `allowed-tools`.
