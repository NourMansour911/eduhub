from dataclasses import dataclass
from typing import Optional, Dict


@dataclass(frozen=True)
class PlanConfig:
    name: str
    rpm: int
    daily_limit: int
    monthly_budget_usd: float
    model_alias: str


PLANS: Dict[str, PlanConfig] = {
    "free": PlanConfig(
        name="Free",
        rpm=10,
        daily_limit=60,
        monthly_budget_usd=2.00,
        model_alias="eduhub/answering-free",
    ),
    "standard": PlanConfig(
        name="Standard",
        rpm=25,
        daily_limit=250,
        monthly_budget_usd=15.00,
        model_alias="eduhub/answering",
    ),
    "premium": PlanConfig(
        name="Premium",
        rpm=60,
        daily_limit=1000,
        monthly_budget_usd=50.00,
        model_alias="eduhub/answering-premium",
    ),
}


# Retrieve plan configuration; defaults to free if unspecified or unknown
def get_user_plan_config(plan_name: Optional[str]) -> PlanConfig:
    if not plan_name:
        return PLANS["free"]
    normalized = str(plan_name).lower().strip()
    return PLANS.get(normalized, PLANS["free"])
