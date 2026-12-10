# ADR 0002: Object store (replaces MinIO)

- Status: Proposed (2026-12-10), waiting for the owner's choice
- Supersedes: Master Context section 6 line "Object store (MinIO for development)"

## Context
We store originals (circular PDFs/HTML), extracted text, backtest outputs and evidence packs, addressed by content
hash (invariant 5: results pinned to hashes; invariant 3: lineage). Needed by P2.3 (snapshots) and P6.3 (evidence
packs), not by `make up`. Required properties: S3-compatible API (so production can use any bank-approved store),
immutable objects keyed by hash, runs in docker compose, licence acceptable for a bank.

MinIO status (checked 2026-12-10 against the official repository page): licence AGPL-3.0; the repository was
archived by its owner on 2026-04-25 and says "THIS REPOSITORY IS NO LONGER MAINTAINED"; the community edition is
"distributed as source code only" and the legacy binaries "will not receive updates". Third-party reports say the
`minio/minio` Docker Hub images were removed (matches what we saw on 2026-12-09). Unpatched storage that holds
regulatory evidence is not acceptable, so MinIO is out.

## Options
| | A. SeaweedFS | B. Garage | C. RustFS | D. Filesystem only |
|---|---|---|---|---|
| What | Distributed store with S3 gateway | Small S3-compatible store (Deuxfleurs) | MinIO-style S3 store in Rust | Directory of files named by hash |
| Licence | Apache-2.0 (verified on the official repo page) | AGPL-3.0 (from search results and the project mirror; not read on the official repo) | Apache-2.0 (verified on the official repo page) | none |
| Maintenance | Active; image `chrislusf/seaweedfs` has a `latest` and versioned tags (e.g. `4.57_large_disk`); plain version tag not confirmed | Active, releases 2.x (not verified) | Active, but README marks features "Preview"; maturity unverified | n/a |
| Invariant fit | Fine; keep object keys = content hash, write-once by convention | Same | Same | Same; no network zone issue |
| Effort | Medium: compose service plus an S3 client | Medium | Medium | Lowest |
| Lock-in | Low (S3 API) | Low | Low | Higher: no S3 path until built |
| Risk | Large project; run S3 gateway config carefully | AGPL again | Younger project | Not a production answer |

## Recommendation
**A. SeaweedFS** for the compose stack and as the default S3-compatible store, behind an `ObjectStore` protocol
(P1.1 contracts). Also ship an in-memory/filesystem fake of that protocol for unit tests; that is a test double, not
a second storage product. Trade-off accepted: one more service to run and a pinned image whose exact tag we must
verify on a machine with Docker (P0.4/P7 gate) before relying on it.

Not decided here: the S3 client library (boto3 or similar). That is a new dependency and needs its own `/decision`
when P2.3 starts.

## Consequences if accepted
- `docker-compose.yml`: replace the `minio` service with `seaweedfs` (profile `objectstore`, ports bound to
  `127.0.0.1`), pin a tag verified on Docker Hub.
- `docs/LICENSES.md`: replace the MinIO row; record SeaweedFS Apache-2.0 as verified 2026-12-10.
- `docs/MASTER_CONTEXT.md` lines about MinIO updated to match.
- The AGPL concern for the object store disappears (Grafana remains AGPL).
