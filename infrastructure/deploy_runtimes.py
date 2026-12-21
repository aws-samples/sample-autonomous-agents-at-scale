"""Deploy the agents to AgentCore Runtime using direct code deployment (CodeZip).

Direct code deployment packages the agent's code and dependencies into a zip,
uploads it to S3, and points a runtime at it. No Dockerfile and no ECR, which
keeps the sample's prerequisites small.

Two details matter and are easy to get wrong:

- AgentCore Runtime runs on ARM64 (Graviton). The zip must therefore carry
  dependencies built for Linux aarch64, not for the machine running this script.
  We install them with pip's platform targeting and refuse to fall back to
  source builds, so a wheel-less dependency fails loudly rather than shipping a
  broken archive.
- The specialists are A2A servers and the orchestrator speaks the default HTTP
  contract, so each runtime declares its own `serverProtocol`.

Usage:
    python deploy_runtimes.py --bucket <s3-bucket> --role-arn <execution-role-arn> \
        --region us-east-1 [--registry-id <id>]
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parent.parent
AGENTS_DIR = ROOT / "agents"

PYTHON_RUNTIME = "PYTHON_3_12"
# Matches PYTHON_RUNTIME; pip needs the version to pick the right wheels.
PIP_PYTHON_VERSION = "3.12"
MANYLINUX_PLATFORM = "manylinux2014_aarch64"

# Runtime platform version. V2 restores each start from a snapshot of the
# initialized process, so cold starts stay low and consistent regardless of the
# zip size (the orchestrator's is ~57 MB). V1, the service default, loads the code
# and dependencies on every cold start. V2 requires the agent to be snapshot-safe:
# resolve credentials and the catalog in the request handler, never at import, and
# generate ids/timestamps per request (see docs/CONCEPTS.md, ADR 004).
PLATFORM_VERSION = "V2"

# The three deployable agents: directory, runtime name, and protocol.
AGENTS = [
    ("orchestrator", "orchestrator", "HTTP"),
    ("cost-estimator", "costEstimator", "A2A"),
    ("well-architected-reviewer", "waReviewer", "A2A"),
]


def build_zip(agent_dir: Path, staging: Path) -> Path:
    """Package one agent's code plus ARM64 dependencies into a zip."""
    build_dir = staging / agent_dir.name
    build_dir.mkdir(parents=True, exist_ok=True)

    # Agent code, flattened at the archive root so the entrypoint resolves.
    for item in agent_dir.iterdir():
        if item.name in ("requirements.txt", "__pycache__"):
            continue
        if item.is_dir():
            shutil.copytree(item, build_dir / item.name, dirs_exist_ok=True)
        else:
            shutil.copy2(item, build_dir / item.name)

    requirements = agent_dir / "requirements.txt"
    if requirements.exists():
        print(f"     installing dependencies for {MANYLINUX_PLATFORM}...")
        # Static argument vector, no shell (shell=False by default), and no external
        # input: the command is a fixed pip invocation whose only variable parts are
        # local build paths derived from the agent directory. It is not
        # attacker-controllable. (Scanners flag any non-literal subprocess argument;
        # this use is safe by construction — see the threat model.)
        result = subprocess.run(
            [
                sys.executable, "-m", "pip", "install",
                "--requirement", str(requirements),
                "--target", str(build_dir),
                "--platform", MANYLINUX_PLATFORM,
                "--python-version", PIP_PYTHON_VERSION,
                "--implementation", "cp",
                # Refuse source builds: a package without an aarch64 wheel would
                # otherwise be compiled for this machine and fail at runtime.
                "--only-binary=:all:",
                "--upgrade",
                "--quiet",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            print(result.stdout[-3000:])
            print(result.stderr[-3000:], file=sys.stderr)
            raise RuntimeError(f"pip install failed for {agent_dir.name}")

    # Direct code deployment flattens the agent's files next to its dependencies,
    # so a module named like an installed package is shadowed by it and the runtime
    # fails to start with an ImportError. Catch that here instead of in production.
    own_modules = {
        item.stem for item in agent_dir.iterdir()
        if item.suffix == ".py" and item.name != "__init__.py"
    }
    installed_packages = {
        item.name for item in build_dir.iterdir()
        if item.is_dir() and (item / "__init__.py").exists()
    }
    shadowed = sorted(own_modules & installed_packages)
    if shadowed:
        raise RuntimeError(
            f"{agent_dir.name}: module name(s) {shadowed} are shadowed by installed "
            f"packages of the same name. Rename the local module."
        )

    archive = staging / f"{agent_dir.name}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(build_dir.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                zf.write(path, path.relative_to(build_dir))
    size_mb = archive.stat().st_size / (1024 * 1024)
    print(f"     packaged {archive.name} ({size_mb:.1f} MB)")
    return archive


def upload(s3, bucket: str, archive: Path, account_id: str) -> str:
    key = f"runtimes/{archive.name}"
    # ExpectedBucketOwner: fail instead of uploading code to a bucket of the same
    # name that another account owns.
    s3.upload_file(
        str(archive), bucket, key, ExtraArgs={"ExpectedBucketOwner": account_id}
    )
    print(f"     uploaded to s3://{bucket}/{key}")
    return key


def find_runtime(client, name: str) -> dict | None:
    """Find a runtime by the name we asked for.

    The service appends a generated suffix to the name (costEstimator becomes
    costEstimator-eLHpTj8591), so an exact match would never find an existing
    runtime and every redeploy would create a duplicate.
    """
    paginator = client.get_paginator("list_agent_runtimes")
    for page in paginator.paginate():
        for runtime in page.get("agentRuntimes", []):
            actual = runtime.get("agentRuntimeName", "")
            if actual == name or actual.startswith(f"{name}-"):
                return runtime
    return None


def wait_ready(client, runtime_id: str, timeout: int = 600) -> str:
    """Runtime creation is asynchronous; poll until it settles."""
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        resp = client.get_agent_runtime(agentRuntimeId=runtime_id)
        status = resp.get("status", "")
        if status != last:
            print(f"     status: {status}")
            last = status
        if status == "READY":
            return status
        if status in ("CREATE_FAILED", "UPDATE_FAILED", "DELETE_FAILED"):
            reason = resp.get("statusReason") or resp.get("failureReason") or "(no reason given)"
            raise RuntimeError(f"Runtime {runtime_id} failed: {status} - {reason}")
        time.sleep(10)
    raise TimeoutError(f"Runtime {runtime_id} not READY within {timeout}s")


def deploy_agent(
    control, s3, bucket: str, account_id: str, role_arn: str, staging: Path,
    directory: str, runtime_name: str, protocol: str, env: dict,
) -> str:
    """Package, upload, and create or update one runtime. Returns its ARN."""
    print(f"\n  -- {runtime_name} ({protocol}) from agents/{directory}")
    archive = build_zip(AGENTS_DIR / directory, staging)
    key = upload(s3, bucket, archive, account_id)

    artifact = {
        "codeConfiguration": {
            "code": {"s3": {"bucket": bucket, "prefix": key}},
            "runtime": PYTHON_RUNTIME,
            # opentelemetry-instrument wraps the process so AgentCore
            # Observability captures traces without code changes.
            "entryPoint": ["opentelemetry-instrument", "agent.py"],
        }
    }
    common = {
        "agentRuntimeArtifact": artifact,
        "roleArn": role_arn,
        # PUBLIC means the runtime is reached through the public AgentCore
        # endpoint, not that it is unauthenticated: every invocation is SigV4-signed
        # and authorized by IAM (bedrock-agentcore:InvokeAgentRuntime). Use VPC
        # mode to keep traffic on private networking.
        "networkConfiguration": {"networkMode": "PUBLIC"},
        "protocolConfiguration": {"serverProtocol": protocol},
        # Set on both create and update: updating a V1 runtime to V2 migrates it in
        # place, so the ARN is preserved and the catalog's AGENT records stay valid.
        "platformVersion": PLATFORM_VERSION,
    }
    if env:
        common["environmentVariables"] = env

    existing = find_runtime(control, runtime_name)
    if existing:
        runtime_id = existing["agentRuntimeId"]
        print(f"     updating existing runtime {runtime_id} (platform {PLATFORM_VERSION})")
        control.update_agent_runtime(agentRuntimeId=runtime_id, **common)
    else:
        resp = control.create_agent_runtime(agentRuntimeName=runtime_name, **common)
        runtime_id = resp["agentRuntimeId"]
        print(f"     created runtime {runtime_id} (platform {PLATFORM_VERSION})")

    wait_ready(control, runtime_id)
    return control.get_agent_runtime(agentRuntimeId=runtime_id)["agentRuntimeArn"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Deploy agents to AgentCore Runtime (CodeZip).")
    parser.add_argument("--bucket", required=True, help="S3 bucket for the code archives")
    parser.add_argument("--role-arn", required=True, help="AgentCore Runtime execution role")
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument(
        "--registry-id", default="", help="Passed to the orchestrator as REGISTRY_ID"
    )
    parser.add_argument("--only", default="", help="Deploy a single runtime by name")
    parser.add_argument(
        "--guardrail-id", default="",
        help="Optional Amazon Bedrock Guardrail applied to every agent's model calls",
    )
    parser.add_argument(
        "--guardrail-version", default="DRAFT", help="Version of --guardrail-id"
    )
    args = parser.parse_args()

    session = boto3.Session(region_name=args.region)
    control = session.client("bedrock-agentcore-control")
    s3 = session.client("s3")
    account_id = session.client("sts").get_caller_identity()["Account"]

    arns: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="agentcore-zip-") as tmp:
        staging = Path(tmp)
        for directory, runtime_name, protocol in AGENTS:
            if args.only and args.only != runtime_name:
                continue
            env = {"AWS_REGION": args.region}
            if runtime_name == "orchestrator" and args.registry_id:
                env["REGISTRY_ID"] = args.registry_id
            if args.guardrail_id:
                env["GUARDRAIL_ID"] = args.guardrail_id
                env["GUARDRAIL_VERSION"] = args.guardrail_version
            try:
                arns[runtime_name] = deploy_agent(
                    control, s3, args.bucket, account_id, args.role_arn, staging,
                    directory, runtime_name, protocol, env,
                )
            except (ClientError, RuntimeError, TimeoutError) as exc:
                print(f"     ERROR deploying {runtime_name}: {exc}", file=sys.stderr)

    print("\n" + "=" * 60)
    for name, arn in arns.items():
        print(f"  {name} = {arn}")
    print("=" * 60)
    if not arns:
        sys.exit(1)


if __name__ == "__main__":
    main()
