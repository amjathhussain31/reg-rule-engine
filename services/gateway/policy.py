"""Routing policy: which models may see data of a given class. Pure functions, no I/O."""
from __future__ import annotations

from services.registry.labels import Label

from .config import GatewayConfig


class Denied(Exception):
    def __init__(self, code: str, message: str, status: int = 403):
        super().__init__(message)
        self.code, self.status = code, status


class PolicyUnavailable(Exception):
    """No model is allowed to serve this request. The workflow must pause, never relax policy."""


def eligible_models(cfg: GatewayConfig, task: str, data_class: Label, exclude_families: frozenset[str] = frozenset()
                    ) -> list[str]:
    if data_class >= Label.RESTRICTED:
        raise Denied("restricted_data", "restricted data is never sent to any model")
    route = cfg.routes.get(task)
    if route is None:
        raise Denied("unknown_task", f"no route for task {task!r}", 404)
    mode = cfg.global_.deployment_mode
    out = []
    for mid in route.candidates:
        m = cfg.models[mid]
        if m.status != "approved" or data_class.name.lower() not in m.classes:
            continue
        if m.family in exclude_families:
            continue
        if m.location == "cloud":
            if mode == "local_only":
                continue
            if data_class >= Label.INTERNAL and not (mode == "private_endpoint" and m.private_endpoint):
                continue
        out.append(mid)
    return out
