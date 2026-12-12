"""P9.3: every alert has a runbook section, and every runbook section is used by an alert."""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_alerts_and_runbooks_match():
    doc = yaml.safe_load((ROOT / "deploy/compose/prometheus/alerts.yml").read_text())
    alerts = [r for g in doc["groups"] for r in g["rules"]]
    assert alerts and all({"alert", "expr", "labels", "annotations"} <= set(a) for a in alerts)
    used = {a["annotations"]["runbook"] for a in alerts}
    sections = set(re.findall(r"^## ([a-z-]+)$", (ROOT / "docs/RUNBOOKS.md").read_text(), re.M))
    assert used == sections
    assert len({a["alert"] for a in alerts}) == len(alerts)
    assert all(a["labels"]["severity"] in ("page", "ticket", "info") for a in alerts)
