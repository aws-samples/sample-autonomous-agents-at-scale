"""Lambda target for the FinOps Gateway (mock data).

The Gateway invokes this Lambda with:
- event: the tool arguments (the inputSchema properties)
- context.client_context.custom['bedrockAgentCoreToolName']: the tool name in the
  form "<target>___<tool_name>" (target prefix included)
"""


def _tool_name(context) -> str:
    """Read the tool name from client_context and strip the target prefix."""
    raw = ""
    try:
        raw = context.client_context.custom.get("bedrockAgentCoreToolName", "")
    except AttributeError:
        raw = ""
    return raw.split("___", 1)[1] if "___" in raw else raw


def get_cost_breakdown(period: str = "last_month") -> dict:
    return {
        "period": period,
        "total_cost_usd": 47_832.15,
        "currency": "USD",
        "breakdown": [
            {"service": "Amazon EC2", "cost_usd": 18_245.30, "percentage": 38.1},
            {"service": "Amazon RDS", "cost_usd": 12_100.00, "percentage": 25.3},
            {"service": "Amazon S3", "cost_usd": 6_890.45, "percentage": 14.4},
            {"service": "AWS Lambda", "cost_usd": 4_520.80, "percentage": 9.5},
            {"service": "Amazon EKS", "cost_usd": 3_210.60, "percentage": 6.7},
            {"service": "Other", "cost_usd": 2_865.00, "percentage": 6.0},
        ],
    }


def get_cost_trend(months: int = 3) -> dict:
    return {
        "months_analyzed": months,
        "trend": "increasing",
        "variation_percentage": 8.3,
        "monthly_costs": [
            {"month": "2026-04", "total_usd": 44_150.00},
            {"month": "2026-05", "total_usd": 45_920.75},
            {"month": "2026-06", "total_usd": 47_832.15},
        ],
        "insight": "Consistent growth of about 4% per month, driven by EC2 and RDS.",
    }


def get_savings_recommendations() -> dict:
    return {
        "total_potential_savings_usd": 9_450.00,
        "recommendations": [
            {
                "title": "Move EC2 On-Demand to Savings Plans",
                "description": (
                    "15 m5.xlarge instances running 24/7 with no commitment. "
                    "A 1-year Savings Plan saves about 35%."
                ),
                "estimated_savings_usd": 6_385.00,
                "priority": "high",
            },
            {
                "title": "Rightsize RDS instances",
                "description": (
                    "3 db.r5.2xlarge instances averaging 12% CPU. Downsize to db.r5.large."
                ),
                "estimated_savings_usd": 2_100.00,
                "priority": "high",
            },
            {
                "title": "Add a lifecycle policy to S3 buckets",
                "description": (
                    "45 TB not accessed in 90+ days. Move to S3 Glacier Instant Retrieval."
                ),
                "estimated_savings_usd": 965.00,
                "priority": "medium",
            },
        ],
    }


TOOLS = {
    "get_cost_breakdown": lambda args: get_cost_breakdown(args.get("period", "last_month")),
    "get_cost_trend": lambda args: get_cost_trend(int(args.get("months", 3))),
    "get_savings_recommendations": lambda args: get_savings_recommendations(),
}


def handler(event, context):
    """Lambda entry point: dispatch to the requested tool."""
    tool = _tool_name(context)
    args = event if isinstance(event, dict) else {}
    fn = TOOLS.get(tool)
    if fn is None:
        return {"error": f"Unknown tool: '{tool}'. Available: {list(TOOLS.keys())}"}
    return fn(args)
