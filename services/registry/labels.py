"""Data classification labels shared by the registry and the model gateway."""
from __future__ import annotations

from enum import IntEnum


class Label(IntEnum):
    """Ordered so that max() is the label join: an output inherits the highest input label."""

    PUBLIC = 0
    INTERNAL = 1
    RESTRICTED = 2

    @classmethod
    def parse(cls, text: str) -> Label:
        return cls[text.strip().upper()]


def join(labels) -> Label:
    labels = list(labels)
    if not labels:
        raise ValueError("cannot compute a label from zero inputs")
    return max(labels)
