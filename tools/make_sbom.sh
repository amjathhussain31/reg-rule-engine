#!/usr/bin/env bash
# Regenerates docs/sbom/*.cdx.json (CycloneDX). Python: the active environment; console: runtime dependencies only.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p docs/sbom
cyclonedx-py environment --of JSON -o docs/sbom/python.cdx.json "$(python -c 'import sys;print(sys.prefix)')"
(cd console && npm sbom --sbom-format cyclonedx --omit dev > ../docs/sbom/console.cdx.json)
