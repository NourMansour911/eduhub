from typing import Any, Dict

from temporal import lazy_getattr

_EXPORTS: Dict[str, str] = {
    "SessionActivities": ".activities",
    "DeleteCollectionWorkflowInput": ".schemas",
    "DeleteCollectionWorkflowResult": ".schemas",
    "DeleteSessionDataWorkflowInput": ".schemas",
    "DeleteSessionDataWorkflowResult": ".schemas",
    "EndSessionWorkflowInput": ".schemas",
    "EndSessionWorkflowResult": ".schemas",
    "SessionArchivePreparedDTO": ".schemas",
    "DeleteCollectionWorkflow": ".workflow",
    "DeleteSessionDataWorkflow": ".workflow",
    "EndSessionWorkflow": ".workflow",
}

__all__ = list(_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    return lazy_getattr(__name__, _EXPORTS, name)
