"""Gateway configuration: routes, models, providers and agent identities (validated, version-controlled)."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict
from pydantic import Field as PField

from services.registry.labels import Label


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProviderCfg(_Strict):
    kind: Literal["openai_compatible", "fake"]
    base_url: str | None = None
    api_key_env: str | None = None  # name of the env var holding the key; never the key itself
    timeout_s: float = 60.0


class ModelCfg(_Strict):
    provider: str
    model_name: str  # name as the provider knows it
    family: str
    location: Literal["local", "cloud"]
    status: Literal["candidate", "approved", "retired"]
    classes: list[Literal["public", "internal"]]  # 'restricted' can never be listed
    private_endpoint: bool = False  # contracted private cloud endpoint (zero retention)


class RouteCfg(_Strict):
    candidates: list[str]  # ordered; first allowed wins, the rest are failover


class AgentCfg(_Strict):
    token_sha256: str  # sha256 hex of the bearer token; plaintext tokens never live in config
    tasks: list[str]


class GlobalCfg(_Strict):
    deployment_mode: Literal["local_only", "hybrid", "private_endpoint"] = "hybrid"
    temperature: float = 0.0
    max_tokens_per_case: int = 800_000


class GatewayConfig(_Strict):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    providers: dict[str, ProviderCfg]
    models: dict[str, ModelCfg]
    routes: dict[str, RouteCfg]
    agents: dict[str, AgentCfg]
    global_: GlobalCfg = PField(default_factory=GlobalCfg, alias="global")

    def model_post_init(self, _ctx) -> None:
        validate_config(self)

    def label_of(self, name: str) -> Label:
        return Label.parse(name)


class ConfigError(ValueError):
    pass


def validate_config(cfg: GatewayConfig) -> None:
    """Static checks that mirror the OPA policy planned for CI (WP9)."""
    for mid, m in cfg.models.items():
        if m.provider not in cfg.providers:
            raise ConfigError(f"model {mid!r} uses unknown provider {m.provider!r}")
        if m.location == "cloud" and "internal" in m.classes and not m.private_endpoint:
            raise ConfigError(f"cloud model {mid!r} may not serve internal data without a private endpoint")
        if m.location == "local" and m.private_endpoint:
            raise ConfigError(f"model {mid!r}: private_endpoint only applies to cloud models")
    for task, route in cfg.routes.items():
        for mid in route.candidates:
            if mid not in cfg.models:
                raise ConfigError(f"route {task!r} references unknown model {mid!r}")
    for aid, a in cfg.agents.items():
        for task in a.tasks:
            if task not in cfg.routes:
                raise ConfigError(f"agent {aid!r} is allowed unknown task {task!r}")


def load_config(path: str | Path) -> GatewayConfig:
    return GatewayConfig.model_validate(yaml.safe_load(Path(path).read_text()))
