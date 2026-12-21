"""Lambda target for the Team Management Gateway (mock data).

The Gateway invokes this Lambda with:
- event: the tool arguments
- context.client_context.custom['bedrockAgentCoreToolName']: "<target>___<tool>"
"""


TEAMS = {
    "data-engineering": {
        "name": "Data Engineering",
        "members": [
            {"name": "Ana Silva", "role": "Tech Lead", "joined": "2023-03-15"},
            {"name": "Carlos Oliveira", "role": "Senior Data Engineer", "joined": "2023-06-01"},
            {"name": "Mariana Costa", "role": "Data Engineer", "joined": "2024-01-10"},
            {"name": "Pedro Santos", "role": "Data Engineer", "joined": "2024-08-20"},
            {"name": "Julia Ferreira", "role": "Junior Data Engineer", "joined": "2025-02-01"},
        ],
        "projects": [
            {
                "name": "Data Lake Migration v2",
                "status": "in progress",
                "deadline": "2026-08-30",
                "progress": 65,
            },
            {
                "name": "Real-time Pipeline (Kafka)",
                "status": "in progress",
                "deadline": "2026-07-15",
                "progress": 80,
            },
            {
                "name": "Data Quality Framework",
                "status": "planned",
                "deadline": "2026-10-01",
                "progress": 10,
            },
        ],
        "allocation": [
            {"name": "Ana Silva", "allocation_pct": 90, "main_project": "Data Lake Migration v2"},
            {
                "name": "Carlos Oliveira",
                "allocation_pct": 100,
                "main_project": "Real-time Pipeline (Kafka)",
            },
            {
                "name": "Mariana Costa",
                "allocation_pct": 80,
                "main_project": "Data Lake Migration v2",
            },
            {
                "name": "Pedro Santos",
                "allocation_pct": 70,
                "main_project": "Real-time Pipeline (Kafka)",
            },
            {
                "name": "Julia Ferreira",
                "allocation_pct": 50,
                "main_project": "Data Quality Framework",
            },
        ],
    },
    "platform": {
        "name": "Platform Engineering",
        "members": [
            {"name": "Ricardo Lima", "role": "Staff Engineer", "joined": "2022-01-10"},
            {"name": "Fernanda Souza", "role": "Senior Platform Engineer", "joined": "2023-04-01"},
            {"name": "Lucas Pereira", "role": "Platform Engineer", "joined": "2024-03-15"},
        ],
        "projects": [
            {
                "name": "Agent Platform Rollout",
                "status": "in progress",
                "deadline": "2026-07-30",
                "progress": 40,
            },
            {
                "name": "Internal Developer Portal",
                "status": "in progress",
                "deadline": "2026-09-15",
                "progress": 55,
            },
        ],
        "allocation": [
            {
                "name": "Ricardo Lima",
                "allocation_pct": 60,
                "main_project": "Agent Platform Rollout",
            },
            {
                "name": "Fernanda Souza",
                "allocation_pct": 100,
                "main_project": "Internal Developer Portal",
            },
            {
                "name": "Lucas Pereira",
                "allocation_pct": 80,
                "main_project": "Agent Platform Rollout",
            },
        ],
    },
}


def _tool_name(context) -> str:
    """Read the tool name from client_context and strip the target prefix."""
    raw = ""
    try:
        raw = context.client_context.custom.get("bedrockAgentCoreToolName", "")
    except AttributeError:
        raw = ""
    return raw.split("___", 1)[1] if "___" in raw else raw


def _team_or_error(team_id: str):
    team = TEAMS.get(team_id)
    if not team:
        return None, {"error": f"Team '{team_id}' not found. Available: {list(TEAMS.keys())}"}
    return team, None


def get_team_members(team_id: str) -> dict:
    team, error = _team_or_error(team_id)
    if error:
        return error
    return {
        "team_name": team["name"],
        "member_count": len(team["members"]),
        "members": team["members"],
    }


def get_active_projects(team_id: str) -> dict:
    team, error = _team_or_error(team_id)
    if error:
        return error
    return {
        "team_name": team["name"],
        "project_count": len(team["projects"]),
        "projects": team["projects"],
    }


def get_member_allocation(team_id: str) -> dict:
    team, error = _team_or_error(team_id)
    if error:
        return error
    allocation = team["allocation"]
    average = sum(m["allocation_pct"] for m in allocation) / len(allocation)
    return {
        "team_name": team["name"],
        "average_allocation_pct": round(average, 1),
        "members_with_availability": [m["name"] for m in allocation if m["allocation_pct"] < 80],
        "allocation_details": allocation,
    }


TOOLS = {
    "get_team_members": lambda args: get_team_members(args.get("team_id", "")),
    "get_active_projects": lambda args: get_active_projects(args.get("team_id", "")),
    "get_member_allocation": lambda args: get_member_allocation(args.get("team_id", "")),
}


def handler(event, context):
    """Lambda entry point: dispatch to the requested tool."""
    tool = _tool_name(context)
    args = event if isinstance(event, dict) else {}
    fn = TOOLS.get(tool)
    if fn is None:
        return {"error": f"Unknown tool: '{tool}'. Available: {list(TOOLS.keys())}"}
    return fn(args)
