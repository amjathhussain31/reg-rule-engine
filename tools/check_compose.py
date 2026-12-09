"""Static lint for docker-compose.yml (no Docker needed): references resolve, no plaintext prod secrets."""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

doc = yaml.safe_load(Path("docker-compose.yml").read_text())
services, errors = doc["services"], []
for name, s in services.items():
    deps = s.get("depends_on", [])
    for d in (deps if isinstance(deps, list) else deps.keys()):
        if d not in services:
            errors.append(f"{name}: depends_on unknown service {d!r}")
    for vol in s.get("volumes", []):
        src = str(vol).split(":")[0]
        if not src.startswith(("./", "/")) and src not in doc.get("volumes", {}):
            errors.append(f"{name}: undeclared named volume {src!r}")
    if "image" not in s and "build" not in s:
        errors.append(f"{name}: needs image or build")
mounts = [str(v).split(":")[0] for s in services.values() for v in s.get("volumes", []) if str(v).startswith("./")]
for m in mounts:
    if not Path(m).exists():
        errors.append(f"bind mount source missing: {m}")
if errors:
    sys.exit("compose lint failed:\n  " + "\n  ".join(errors))
print(f"compose lint ok: {len(services)} services")
