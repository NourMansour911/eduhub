import importlib
from typing import Any, Dict

_EXPORTS: Dict[str, str] = {
    "EDUHUB_DATA_CONVERTER": ".client",
    "create_temporal_client": ".client",
    "execute_durable_workflow": ".client",
    "query_workflow_status": ".client",
    "raise_http_from_workflow_error": ".client",
}

__all__ = [*_EXPORTS.keys(), "lazy_getattr"]


def lazy_getattr(package: str, exports: Dict[str, str], name: str) -> Any:
    module_path = exports.get(name)
    if module_path is None:
        raise AttributeError(f"module {package!r} has no attribute {name!r}")
    module = importlib.import_module(module_path, package)
    return getattr(module, name)


def __getattr__(name: str) -> Any:
    return lazy_getattr(__name__, _EXPORTS, name)
