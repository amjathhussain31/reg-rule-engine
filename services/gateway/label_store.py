"""Label store for the gateway backed by the Registry (P1.4).

The label of an artefact is the maximum over it and everything it derives from (see `Registry.label_of`), so the
gateway reads the registry's answer and never keeps its own copy. Two failure modes, both fail-closed:
- the registry does not know the artefact -> `None` (the gateway answers 403 `unlabelled_input`);
- the registry cannot answer at all (database down, timeout) -> `LabelStoreUnavailable` (503). Never a default label.
"""
from __future__ import annotations

import re

from services.contracts import errors
from services.contracts.protocols import Registry
from services.registry.labels import Label

from .app import LabelStoreUnavailable

_PROFILE = re.compile(r"^profile:[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class RegistryLabelStore:
    def __init__(self, registry: Registry):
        self._registry = registry

    def get(self, artifact_id: str) -> Label | None:
        try:
            return self._registry.label_of(artifact_id)
        except errors.NotFound:
            # a bank profile is bank configuration: INTERNAL, never stored (P9.2); a stored label always wins
            return Label.INTERNAL if _PROFILE.match(artifact_id) else None
        except errors.SchemaFailure:
            return None  # an id the registry refuses to store has no label either
        except Exception as exc:  # noqa: BLE001 - any other failure means "cannot tell": deny
            raise LabelStoreUnavailable(type(exc).__name__) from None
