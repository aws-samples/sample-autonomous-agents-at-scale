"""Create the AgentCore Registry and publish the catalog records (via boto3).

The Registry has no CloudFormation support yet, so it is created here. This script
publishes three kinds of first-class capability records:

- SKILL  - the governed recipe (instructions, validated model, allowed tools)
- MCP    - a Gateway, published with URL synchronization so the Registry pulls the
           server and tool metadata from the endpoint itself. Tool names then match
           exactly what the Gateway exposes (`${target}___${tool}`), which is what
           skills reference in `allowed-tools`.
- AGENT  - an A2A specialist, including its agent card with the A2A endpoint

Default publish (initial deploy):
  - MCP records for the FinOps and Team gateways
  - AGENT records for the cost-estimator and well-architected-reviewer specialists
  - SKILL records: finops-analysis (tools) and cost-optimization-review (tools plus
    both peer agents). There is deliberately no skill for plain delegation: a peer's
    agent card is already its capability contract, so the orchestrator discovers and
    calls specialists straight from the catalog (see docs/CONCEPTS.md, ADR 002).

The team-management SKILL is held back for a live moment (--publish-team). Until a
skill declares the team tools, nothing resolves the Team gateway, so the agent does
not use it. Publishing the skill activates the capability with no infrastructure
and no agent change.

NOTE: the descriptor shapes below follow the documented AgentCore Registry schema.
Validate the exact field names against the live agent-registry-control API for your
account, in particular the synchronization source shape and whether it works
against an IAM-authorized Gateway.

Usage:
  python setup_registry.py --stack-name <cfn-stack> --region us-east-1 \
      --gateway-role-arn <arn> \
      --cost-estimator-endpoint <a2a-url> --wa-reviewer-endpoint <a2a-url>
  python setup_registry.py --publish-team    # live moment: publish the team skill
  python setup_registry.py --delete          # remove the sample registry
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import boto3

REGISTRY_NAME = "autonomous-agents-at-scale-registry"
SKILLS_DIR = Path(__file__).parent / "skills"


# ---- CloudFormation outputs -------------------------------------------------------


def get_stack_outputs(session, stack_name: str) -> dict:
    cfn = session.client("cloudformation")
    resp = cfn.describe_stacks(StackName=stack_name)
    return {o["OutputKey"]: o["OutputValue"] for o in resp["Stacks"][0].get("Outputs", [])}


# ---- registry lifecycle -----------------------------------------------------------


def registry_control_client(session, region: str):
    """Control-plane client in the agent-registry namespace."""
    return session.client(
        "agent-registry-control",
        endpoint_url=f"https://agent-registry-control.{region}.api.aws",
    )


def find_registry(client, name: str) -> str | None:
    for reg in client.list_registries().get("registries", []):
        if reg.get("name") == name:
            return reg.get("registryId")
    return None


def wait_registry_ready(client, registry_id: str, timeout: int = 180) -> None:
    """Registry creation is asynchronous; records require a READY registry."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = client.get_registry(registryId=registry_id).get("status")
        if status == "READY":
            return
        if status and status.endswith("FAILED"):
            raise RuntimeError(f"Registry {registry_id} entered status {status}.")
        time.sleep(3)
    raise TimeoutError(f"Registry {registry_id} did not become READY within {timeout}s.")


def create_registry(client) -> str:
    existing = find_registry(client, REGISTRY_NAME)
    if existing:
        print(f"  Registry already exists: {existing}")
        wait_registry_ready(client, existing)
        return existing
    resp = client.create_registry(
        name=REGISTRY_NAME,
        description="Governed catalog of skills, tools, and agents (sample).",
        discoveryConfiguration={"authorizerType": "AWS_IAM"},
        approvalConfiguration={"autoApprovalRules": ["APPROVE_ALL"]},
    )
    registry_id = resp.get("registryId") or resp["registryArn"].split("/")[-1]
    print(f"  Registry created: {registry_id} (waiting for READY...)")
    wait_registry_ready(client, registry_id)
    return registry_id


# ---- record helpers ---------------------------------------------------------------


def _find_record(client, registry_id: str, name: str) -> dict | None:
    resp = client.list_registry_records(registryId=registry_id)
    for record in resp.get("registryRecords", []):
        if record.get("name") == name:
            return record
    return None


def _wait_until_draft(client, registry_id: str, record_id: str, timeout: int = 120) -> str:
    """Records process asynchronously; approval is only valid from DRAFT onward."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = client.get_registry_record(
            registryId=registry_id, recordId=record_id
        ).get("status")
        if status in ("DRAFT", "PENDING_APPROVAL", "APPROVED"):
            return status
        if status and (status.endswith("FAILED") or status == "REJECTED"):
            raise RuntimeError(f"Record {record_id} entered status {status}.")
        time.sleep(3)
    raise TimeoutError(f"Record {record_id} did not become DRAFT within {timeout}s.")


def _submit(client, registry_id: str, record_id: str) -> None:
    if _wait_until_draft(client, registry_id, record_id) == "DRAFT":
        client.submit_registry_record_for_approval(registryId=registry_id, recordId=record_id)


def _wrap_for_update(value: object, shape) -> object:
    """Convert a descriptor tree into the shape UpdateRegistryRecord expects.

    Update wraps optional fields as `{"optionalValue": ...}`, which Create does not,
    and it does so at some levels but not all: `agentSkillsDefinition.data` is
    wrapped, while `source.fromUrl.url` is not. Rather than hardcode which is which,
    this walks the API shape and wraps exactly where the model says to. That keeps
    the script correct if the shape changes, and matters because updates are
    best-effort here, so a malformed payload would fail quietly.
    """
    members = getattr(shape, "members", None)
    if members is not None and set(members) == {"optionalValue"}:
        return {"optionalValue": _wrap_for_update(value, members["optionalValue"])}

    if isinstance(value, dict) and members:
        return {k: _wrap_for_update(v, members[k]) for k, v in value.items() if k in members}

    if isinstance(value, list) and getattr(shape, "member", None) is not None:
        return [_wrap_for_update(item, shape.member) for item in value]

    return value


def upsert_record(client, registry_id: str, descriptors: dict, **kwargs) -> str:
    """Create a record, or update it in place when it already exists.

    Updating rather than skipping matters for redeploys: recreating a Gateway
    changes its URL, and a record that is silently left alone would keep pointing at
    a dead endpoint. Updating creates a new revision, preserving record identity
    and history.
    """
    name = kwargs["name"]
    existing = _find_record(client, registry_id, name)

    if existing:
        record_id = existing["recordId"]
        try:
            update_shape = client.meta.service_model.operation_model(
                "UpdateRegistryRecord"
            ).input_shape
            params = {
                "registryId": registry_id,
                "recordId": record_id,
                "descriptors": _wrap_for_update(
                    descriptors, update_shape.members["descriptors"]
                ),
            }
            if kwargs.get("displayName"):
                params["displayName"] = {"optionalValue": kwargs["displayName"]}
            if kwargs.get("description"):
                params["description"] = {"optionalValue": kwargs["description"]}
            if kwargs.get("recordVersion"):
                params["recordVersion"] = kwargs["recordVersion"]
            # Re-pull server and tool metadata for URL-synchronized records.
            if "mcpServer" in descriptors and descriptors["mcpServer"].get("source"):
                params["triggerSynchronization"] = True
            client.update_registry_record(**params)
            print(f"  Record updated (new revision): {name} ({record_id})")
            _submit(client, registry_id, record_id)
        except Exception as exc:
            print(f"  Warning: could not update {name} ({record_id}): {exc}")
        return record_id

    resp = client.create_registry_record(
        registryId=registry_id, descriptors=descriptors, **kwargs
    )
    record_id = resp["recordArn"].split("/")[-1]
    _submit(client, registry_id, record_id)
    return record_id


# ---- record publishers ------------------------------------------------------------


def publish_mcp_gateway_record(
    client,
    registry_id: str,
    logical_name: str,
    gateway_url: str,
    description: str,
    gateway_role_arn: str,
    region: str,
) -> None:
    """Publish an MCP record that synchronizes from the Gateway endpoint.

    The Registry connects to the endpoint and populates the server and tool
    metadata itself, so the tool inventory in the catalog always matches what the
    Gateway actually exposes, including the target prefix on each tool name.
    """
    source = {
        "fromUrl": {
            "url": gateway_url,
            "credentialProviderConfigurations": [
                {
                    "credentialProviderType": "IAM",
                    "credentialProvider": {
                        "iamCredentialProvider": {
                            "roleArn": gateway_role_arn,
                            "service": "bedrock-agentcore",
                            "region": region,
                        }
                    },
                }
            ],
        }
    }
    record_id = upsert_record(
        client,
        registry_id,
        descriptors={"mcpServer": {"source": source}},
        name=logical_name,
        displayName=logical_name,
        description=description,
        recordType="MCP",
        recordVersion="1.0",
    )
    print(f"  MCP record published (synchronized from endpoint): {logical_name} ({record_id})")


def _clean_endpoint(raw: str, agent_name: str) -> str:
    """Validate and normalize a peer endpoint before it reaches the catalog.

    A malformed endpoint here is expensive to debug later: the record publishes
    fine, and the failure only shows up as a delegation error at runtime. Shell
    pipelines that resolve ARNs can easily emit extra lines or the string "None",
    so reject anything that is not a single clean runtime ARN.
    """
    value = (raw or "").strip()
    if not value or value == "None":
        raise ValueError(f"{agent_name}: no endpoint provided.")

    # Strict on purpose: the value must be exactly one ARN and nothing else. Being
    # lenient here is what let "None\narn:..." reach a published agent card.
    tokens = value.split()
    if len(tokens) != 1:
        raise ValueError(
            f"{agent_name}: expected exactly one runtime ARN, got {value!r}. "
            "Check how the endpoint was resolved; extra lines or words are a bug."
        )

    arn = tokens[0]
    if not arn.startswith("arn:") or ":runtime/" not in arn:
        raise ValueError(f"{agent_name}: {arn!r} is not an AgentCore Runtime ARN.")
    return arn


def publish_agent_record(
    client, registry_id: str, agent_name: str, endpoint: str, capability: str, description: str
) -> None:
    """Publish an A2A record carrying the agent card with its endpoint."""
    endpoint = _clean_endpoint(endpoint, agent_name)
    # The Registry validates the card against the A2A Agent Card schema, so the
    # required fields must all be present: protocolVersion, capabilities, the
    # default input/output modes, and tags on each skill. A partial card is
    # rejected with "does not match any supported version".
    agent_card = {
        "protocolVersion": "0.3.0",
        "name": agent_name,
        "description": description,
        # For an agent hosted on AgentCore Runtime the addressable target is its
        # runtime ARN, which is what InvokeAgentRuntime takes.
        "url": endpoint,
        "version": "1.0.0",
        "capabilities": {"streaming": True},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [
            {
                "id": capability,
                "name": capability,
                "description": description,
                "tags": capability.split("-"),
            }
        ],
    }
    record_id = upsert_record(
        client,
        registry_id,
        # The descriptor is `a2aAgentCard`, and the card travels as a JSON string
        # in `data` (verified against the live agent-registry-control API).
        descriptors={"a2aAgentCard": {"data": json.dumps(agent_card)}},
        name=agent_name,
        displayName=agent_name,
        description=description,
        recordType="AGENT",
        recordVersion="1.0",
    )
    print(f"  AGENT record published: {agent_name} ({record_id})")


def publish_skill_record(client, registry_id: str, skill_name: str) -> None:
    """Publish a SKILL record from the local SKILL.md.

    The markdown follows the Agent Skills specification. The Registry stores it as
    an opaque blob, so conformance is our responsibility, not the platform's.
    """
    skill_md = (SKILLS_DIR / skill_name / "SKILL.md").read_text()
    description = skill_name
    for line in skill_md.splitlines():
        if line.strip().startswith("description:"):
            description = line.split(":", 1)[1].strip()
            break
    record_id = upsert_record(
        client,
        registry_id,
        descriptors={
            "agentSkillsDefinition": {"additionalData": {"skillMd": {"data": skill_md}}}
        },
        name=skill_name,
        displayName=skill_name,
        description=description[:250],
        recordType="SKILL",
        recordVersion="1.0",
    )
    print(f"  SKILL record published: {skill_name} ({record_id})")


def delete_registry(client) -> None:
    registry_id = find_registry(client, REGISTRY_NAME)
    if not registry_id:
        print("  No registry to remove.")
        return
    try:
        records = client.list_registry_records(registryId=registry_id).get("registryRecords", [])
        for record in records:
            client.delete_registry_record(registryId=registry_id, recordId=record["recordId"])
            print(f"  Record removed: {record['name']}")
    except Exception as exc:
        print(f"  Warning while removing records: {exc}")
    client.delete_registry(registryId=registry_id)
    print(f"  Registry removed: {registry_id}")


# ---- main -------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description="Set up the AgentCore Registry for the sample.")
    parser.add_argument("--stack-name", default="autonomous-agents-at-scale")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--gateway-role-arn", default="")
    parser.add_argument("--cost-estimator-endpoint", default="")
    parser.add_argument("--wa-reviewer-endpoint", default="")
    parser.add_argument("--delete", action="store_true", help="Remove the sample registry")
    parser.add_argument(
        "--publish-team", action="store_true", help="Live moment: publish the team skill"
    )
    args = parser.parse_args()

    session = boto3.Session(region_name=args.region)
    client = registry_control_client(session, args.region)

    if args.delete:
        print("Removing the sample registry...")
        delete_registry(client)
        return

    if args.publish_team:
        registry_id = find_registry(client, REGISTRY_NAME)
        if not registry_id:
            print("ERROR: registry not created yet. Run the default setup first.", file=sys.stderr)
            sys.exit(1)
        wait_registry_ready(client, registry_id)
        print("\nPublishing the team-management skill (gateway already registered)...")
        publish_skill_record(client, registry_id, "team-management")
        print("  Done. Ask the agent about teams, projects, or allocation.")
        return

    print("Reading CloudFormation stack outputs...")
    outputs = get_stack_outputs(session, args.stack_name)
    finops_url = outputs.get("GatewayUrl")
    team_url = outputs.get("TeamGatewayUrl")
    gateway_role_arn = args.gateway_role_arn or outputs.get("GatewayRoleArn", "")
    # Name each record after its gateway: URL synchronization overwrites the record
    # name with the MCP server's own name, so matching them keeps redeploys idempotent.
    finops_name = outputs.get("FinOpsGatewayNameOut", "enterprise-tools")
    team_name = outputs.get("TeamGatewayNameOut", "team-tools")
    if not finops_url or not team_url:
        print("ERROR: GatewayUrl/TeamGatewayUrl not found in stack outputs.", file=sys.stderr)
        sys.exit(1)
    if not gateway_role_arn:
        print(
            "ERROR: no gateway role ARN. Pass --gateway-role-arn or add the "
            "GatewayRoleArn stack output.",
            file=sys.stderr,
        )
        sys.exit(1)

    print("\nCreating the Registry...")
    registry_id = create_registry(client)

    print("\nPublishing MCP gateway records (synchronized from each endpoint)...")
    publish_mcp_gateway_record(
        client,
        registry_id,
        finops_name,
        finops_url,
        "AgentCore Gateway with FinOps tools (cost analysis). Semantic search enabled.",
        gateway_role_arn,
        args.region,
    )
    publish_mcp_gateway_record(
        client,
        registry_id,
        team_name,
        team_url,
        "AgentCore Gateway with Team Management tools (teams, projects, allocation).",
        gateway_role_arn,
        args.region,
    )

    print("\nPublishing A2A agent records...")
    if args.cost_estimator_endpoint:
        publish_agent_record(
            client,
            registry_id,
            "cost-estimator",
            args.cost_estimator_endpoint,
            "cost-estimation",
            "Estimates monthly AWS cost ranges for a described workload.",
        )
    else:
        print("  Skipped cost-estimator (no endpoint provided).")
    if args.wa_reviewer_endpoint:
        publish_agent_record(
            client,
            registry_id,
            "well-architected-reviewer",
            args.wa_reviewer_endpoint,
            "architecture-review",
            "Reviews an AWS architecture against the Well-Architected pillars.",
        )
    else:
        print("  Skipped well-architected-reviewer (no endpoint provided).")

    print("\nPublishing SKILL records (team-management held for the live moment)...")
    publish_skill_record(client, registry_id, "finops-analysis")
    publish_skill_record(client, registry_id, "cost-optimization-review")

    print("\n" + "=" * 60)
    print("  SETUP COMPLETE")
    print(f"  REGISTRY_ID = {registry_id}")
    print("  Publish the team skill live with: --publish-team")
    print("=" * 60)


if __name__ == "__main__":
    main()
