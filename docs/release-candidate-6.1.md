# Logaliser 6.1 release candidate verification

GitHub already merged #10 into #9, #9 into #8, and #8 into main. The integration branch starts at main (`bbbb06ff`). This report is the only new file. No release tag or version change is included.

| PR | Final head | Scope |
| --- | --- | --- |
| #8 | `b390cff9` | Deployment profiles, readiness and collector health, SQLite backup, verification and restore |
| #9 | `eee212bf` | Isolated checkout lab, browser console, ten live scenarios and portable results |
| #10 | `cd291c22` | Evidence for branching failures across services and collector batches, conflicting IDs and explanations for unlinked events |

All three heads are ancestors of the baseline. [The comparison from #10 to main](https://github.com/MahekJ24/Logaliser/compare/cd291c22...bbbb06ff) shows three merge commits and zero changed files. Checks ran on the equivalent #10 tree. The app reports 6.1.0 and retains schema 003. The changelog still lists cross-service investigation under Unreleased.

## Verification

- **Python 3.13.18 with locked dependencies.** Ruff lint and formatting passed. Pytest passed 252 tests with 97.61% application coverage. The optional SFTP test skipped in the base environment and passed separately with the locked SFTP extra. FastAPI emitted a deprecation warning about Starlette TestClient using httpx.
- **Offline engine.** Classification matched 50/50 fixtures. Both strict comparisons matched every labelled case (80/80 and 20/20). All 75 strict robustness cases passed. These are synthetic checks with no external model calls.
- **SQLite recovery.** A one-shot file collector ingested a synthetic storage failure. The maintenance CLI backed up the database, verified the snapshot, restored to a fresh destination and verified the restored database. Each contained one report, one incident and one source. SQL dumps matched across all three databases.
- **Docker.** Compose configuration validated for the demo and monitor profiles and the isolated lab. All ten live checkout scenarios and the HTML snapshot check passed. The console port 8021 was occupied, so temporary copies of lab/compose.yaml and lab/check.py used loopback port 18021. The lab containers and volumes were removed afterward. Recovery ran locally with SQLite. The standard demo and monitor profiles were configuration-checked only.
