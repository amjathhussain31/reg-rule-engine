"""Generate JSON Schemas from the Pydantic models. Run: python tools/export_schemas.py [--check]."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from services.contracts.models import SHARED_MODELS
from services.registry.models import Circular, Obligation
from services.rules.dsl.schema import RuleV1

OUT = Path(__file__).resolve().parent.parent / "schemas"


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


MODELS = {"rule_v1": RuleV1, "circular": Circular, "obligation": Obligation}
MODELS.update({f"contract_{_snake(n)}": c for n, c in SHARED_MODELS.items()})


def render() -> dict[str, str]:
    return {f"{n}.schema.json": json.dumps(m.model_json_schema(by_alias=True), indent=2, sort_keys=True) + "\n"
            for n, m in MODELS.items()}


if __name__ == "__main__":
    files = render()
    if "--check" in sys.argv:  # CI: fail if committed schemas drift from the models
        stale = [n for n, text in files.items() if not (OUT / n).exists() or (OUT / n).read_text() != text]
        if stale:
            sys.exit(f"schemas out of date: {stale}; run python tools/export_schemas.py")
        print("schemas up to date")
    else:
        OUT.mkdir(exist_ok=True)
        for n, text in files.items():
            (OUT / n).write_text(text)
            print("wrote", OUT / n)
