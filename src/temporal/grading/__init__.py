from typing import Any, Dict

from temporal import lazy_getattr

_EXPORTS: Dict[str, str] = {
    "GradingActivities": ".activities",
    "BatchGradingProgressDTO": ".schemas",
    "BatchGradingWorkflowInput": ".schemas",
    "BatchGradingWorkflow": ".workflow",
}

__all__ = list(_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    return lazy_getattr(__name__, _EXPORTS, name)
