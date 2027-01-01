# Release notes

## Unreleased · Cross-service investigation

- Inspect every supported failure branch in a report or monitored incident. Use **Trace branches** to try the sample. Follow a link to its original line and compare repeated service pairs across trace and request IDs.
- Keep conflicting request IDs separate even when spans agree or an intermediate service omits the request ID. Explain isolated failures and ambiguous callers.
- Recognize complete, unambiguous child-to-parent spans across collector batches. Keep source boundaries, the five-minute limit and the existing SQLite schema. Previous snapshots remain readable without reanalysis.
- Check all three link types in the live incident lab. The offline dictionary, model routes and consent controls are unchanged.

## 6.1.0 · Release candidate

The application now reports its own version separately from the offline knowledge base (6.0.0). This release keeps the V6 SQLite schema (003). See the [deployment and recovery guide](docs/deployment.md).

- Launch the workbench with `uv run --locked python -m app`. The existing Uvicorn command continues to work.
- Start a disposable Docker demo or add a file collector to the standalone service. The collector has a read-only input directory and shares the report volume with the web app.
- Check web readiness at `/ready` and continuous collector status with `app.collect --check`. The Sources dialog flags overdue polls.
- Create and verify SQLite snapshots. Restore into a new file without replacing the live database.
- Run deployment checks in CI for the standard service, isolated replay, file ingestion and database recovery.

This remains a single-user application intended for loopback access. Existing manual investigations and the consent controls for model comparisons are unchanged.

## 6.0.0 · Continuous incidents

The first consolidated version on `main` brought together offline investigation, evidence-linked reports, input checks, history management, local file and SFTP collection, and incident tracking. The [guided replay](docs/demo.md) demonstrates recovery and recurrence across four batches.
