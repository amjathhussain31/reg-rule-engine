"""P10.1: the committed SBOMs (CycloneDX) contain no forbidden licence. GPL, AGPL and SSPL never; weak copyleft
only for the named, owner-approved or build-tool exceptions below (recorded in docs/LICENSES.md). Regenerate with
tools/make_sbom.sh when dependencies change."""
import json
import re
from pathlib import Path

SBOM = Path(__file__).resolve().parents[2] / "docs" / "sbom"
FORBIDDEN = re.compile(r"(?<!L)GPL|AGPL|SSPL|BUSL|Commons-Clause", re.I)
WEAK = re.compile(r"LGPL|MPL", re.I)
EXCEPTIONS = {"psycopg", "psycopg-binary", "psycopg-pool",   # LGPL-3.0, ADR 0003, imported unmodified
              "certifi", "fqdn"}                              # MPL-2.0 data / build-tool dependency, unmodified


def licences(c: dict) -> str:
    out = []
    for lic in c.get("licenses") or []:
        x = lic.get("license") or {}
        out.append(x.get("id") or x.get("name") or lic.get("expression") or "")
    return " ".join(out)


def test_sboms_exist_and_have_no_forbidden_or_unreviewed_copyleft_licence():
    files = sorted(SBOM.glob("*.cdx.json"))
    assert {f.name for f in files} >= {"python.cdx.json", "console.cdx.json"}
    for f in files:
        doc = json.loads(f.read_text())
        assert doc["bomFormat"] == "CycloneDX" and doc["components"]
        for c in doc["components"]:
            lic = licences(c)
            assert not FORBIDDEN.search(lic.replace("LGPL", "")), (f.name, c["name"], lic)
            if WEAK.search(lic):
                assert c["name"] in EXCEPTIONS, f"{c['name']} ({lic}) needs a recorded decision in docs/LICENSES.md"
