# Component licence ledger (WP1 acceptance item)

Verified on 5 Dec 2026 by reading each project's LICENSE file in its official GitHub repository
(or the SPDX id from the GitHub API for Temporal), and, for Python packages, the installed package metadata.
"Verified" means the repository licence; container images are assumed to carry the same licence and
must be re-checked when image tags are pinned.

| Component | Licence (verified) | Category | Note |
|---|---|---|---|
| Temporal server, Temporal Python SDK | MIT | permissive | |
| Open Policy Agent | Apache-2.0 | permissive | |
| Keycloak | Apache-2.0 | permissive | |
| DuckDB | MIT | permissive | |
| pgvector | PostgreSQL licence | permissive | |
| Prometheus | Apache-2.0 | permissive | |
| OpenBao | MPL-2.0 | weak copyleft (file-level) | |
| Drools (Apache KIE) | Apache-2.0 | permissive | project is an Apache Incubator podling |
| SeaweedFS | Apache-2.0 | permissive | Verified 2026-12-10 on the official repo page (ADR 0002). Replaces MinIO. Image `chrislusf/seaweedfs:4.57`: licence assumed same as the repo. |
| ~~MinIO~~ | AGPL-3.0 | strong copyleft | Dropped 2026-12-10: upstream repo archived 2026-04-25, no longer maintained, images gone from Docker Hub. |
| **Grafana** | **AGPL-3.0** | **strong copyleft** | Same consideration. Candidate: Apache Superset (not verified). |
| pydantic, fastapi, pyyaml, pytest, temporalio | MIT | permissive | pip metadata |
| httpx, uvicorn | BSD-3-Clause | permissive | pip metadata |
| pyarrow | Apache-2.0 | permissive | pip metadata |
| duckdb (Python package) | MIT | permissive | pip metadata |
| Alembic, SQLAlchemy | MIT | permissive | Official project pages, 2026-12-10 (ADR 0003). SQLAlchemy is only Alembic's dependency. |
| psycopg 3 | LGPL-3.0 | weak copyleft | Official project page, 2026-12-10 (ADR 0003). We import it unmodified. psycopg-pool and psycopg-binary: licence not yet verified. |
| Mako, MarkupSafe, typing-extensions | not yet verified | | Transitive via Alembic. Package metadata showed no licence field; read the official pages before P1.2 is ticked. |
| pdfplumber 0.11.11 | MIT | permissive | pip metadata (classifier), 2026-12-11. P4.1 PDF parser (owner decision). |
| pdfminer.six 20260107 | MIT | permissive | pip metadata (License-Expression), 2026-12-11. pdfplumber dependency. |
| Pillow 13.0.0 | MIT-CMU (HPND-style) | permissive | pip metadata, 2026-12-11. pdfplumber dependency. |
| pypdfium2 5.15.2 | BSD-3-Clause, Apache-2.0 (+ PDFium BSD-3 and its bundled deps) | permissive | pip metadata, 2026-12-11. pdfplumber dependency. |
| cryptography 51.0.1 (direct dependency since P6.4: Ed25519 approval tokens), cffi 2.1.1, pycparser 3.12, charset-normalizer 3.5.3 | Apache-2.0 OR BSD-3 / MIT-0 / BSD-3 / MIT | permissive | pip metadata, 2026-12-11. pdfminer.six dependencies. |
| opentelemetry-api, opentelemetry-sdk 1.46.1, opentelemetry-semantic-conventions 0.67b1 | Apache-2.0 | permissive | pip metadata, 2026-12-11. P3.5 (owner approved API + SDK only). |
| typing-extensions 4.16.0 | PSF-2.0 | permissive | pip metadata, 2026-12-11 (was unverified). |
| PyJWT 2.15.1 | MIT | permissive | pip metadata (License-Expression), 2026-12-12. P7.2 OIDC token verification. |
| Console (P8, `console/package-lock.json`): react 18.3, react-dom, scheduler, loose-envify, js-tokens (runtime, shipped) | MIT | permissive | package.json licence fields, 2026-12-12. |
| Console build/test only, not shipped: vite 5, @vitejs/plugin-react, vitest 2, typescript 5 (Apache-2.0), esbuild, rollup, babel (tree: 86 MIT, 6 ISC, 3 Apache-2.0, 1 BSD-3, 1 CC-BY-4.0) | MIT / Apache-2.0 / ISC / BSD-3 | permissive; CC-BY-4.0 is `caniuse-lite` browser DATA used at build time only | scanned `node_modules` package.json, 2026-12-12. |
| cyclonedx-bom 9.0.2 (SBOM tool, dev only) | Apache-2.0 | permissive | pip metadata, 2026-12-12. Its dependency fqdn is MPL-2.0 (build tool, not shipped). |
| certifi 2026.11.20 | MPL-2.0 | weak copyleft (file-level) | pip metadata, 2026-12-12. CA bundle data, unmodified. |
| psycopg, psycopg-binary, psycopg-pool 3.3.x | LGPL-3.0-only | weak copyleft | SBOM 2026-12-12 (resolves the earlier "unverified"): imported unmodified, ADR 0003. |
| pypdfium2 5.15.2 | BSD-3-Clause / Apache-2.0 | permissive | SBOM lists no licence field; see its row above. |

**SBOM (P10.1, 2026-12-12):** `docs/sbom/python.cdx.json` (81 components) and `docs/sbom/console.cdx.json` (runtime npm deps); `tests/unit/test_licence_ledger.py` fails on GPL/AGPL/SSPL or any unreviewed weak copyleft. Regenerate: `tools/make_sbom.sh`.

**Not yet verified:** PostgreSQL server itself, vLLM, Ollama, every LLM model licence (chosen only after the
parity harness exists), Redis/Valkey (not used), Docker base images.
