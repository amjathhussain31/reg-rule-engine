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

**Not yet verified:** PostgreSQL server itself, vLLM, Ollama, every LLM model licence (chosen only after the
parity harness exists), Redis/Valkey (not used), Docker base images.
