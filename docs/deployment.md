# Deploy and maintain a single-user Logaliser instance

Use a local checkout on a trusted machine. The workbench has no login. Keep its port on loopback, limit who can read the database and avoid public reverse proxies. For a presentation use the [disposable replay](demo.md).

## Choose a run mode

| Goal | Command from the checkout | Where to look | Storage |
| --- | --- | --- | --- |
| Standalone, Python | `uv run --locked python -m app` | [Workbench](http://127.0.0.1:8000) | `data/logaliser.db` by default |
| Standalone, Compose | `docker compose up --build --wait` | [Workbench](http://127.0.0.1:8000) | Named `reports` volume |
| Interactive demo, Python | `uv run --locked python -m app.demo` | [Replay](http://127.0.0.1:8010/incidents) | Temporary directory |
| Interactive demo, Compose | `docker compose --profile demo up --build --wait demo` | [Replay](http://127.0.0.1:8010/incidents) | Temporary container filesystem |
| Local file monitoring, Compose | Prepare the inbox below, then run `docker compose --profile monitor up --build --wait` | [Incidents](http://127.0.0.1:8000/incidents) | Same volume as standalone Compose |

Install Python 3.12 or 3.13 with uv, or use a Docker installation with Compose v2 supporting `--wait`. The first sync or build needs network access. Pick one runtime per port. Use `--port 8080` after `-m app` to change the Python port. The standard Python application reads settings from the environment and the checkout's `.env`. The Compose services do not forward the host's credentials. Use Python for [gateway integration](providers.md) or [SFTP collection](server-integration.md).

## First monitored file

Use a fresh checkout or a dedicated directory for this exercise. The commands below add synthetic events to normal history. If you already monitor a real inbox, use a separate checkout and Compose project. Keep only the files intended for collection in `inbox/`.

```sh
mkdir -p inbox
printf '%s\n' '2026-01-02T10:00:00Z ERROR service=ledger no space left on device' >> inbox/application.log
docker compose --profile monitor up --build --wait
docker compose --profile monitor ps
```

Open [Incidents](http://127.0.0.1:8000/incidents). Look for **Storage capacity exhausted** on `ledger` under `local-inbox`. Wait for the first incident, then append the recovery in another poll.

```sh
printf '%s\n' '2026-01-02T10:01:00Z INFO service=ledger disk space restored' >> inbox/application.log
```

The case should move to **Recovering**. The worker checks every ten seconds. The visible board refreshes every fifteen seconds and has a **Refresh** button. Confirm sustained health before selecting **Resolve**.

The collector waits for the web application to finish migrations, then reads [its configuration](../deploy/collector.toml) and the read-only inbox. It has no network interface beyond loopback and publishes no ports. SQLite is shared through the named volume. Use local storage. The `path` in the TOML is inside the container. The first poll reads from the beginning. Set `start_at = "end"` before the first run for a live file when only new lines matter. Use a new source name when changing the file location.

The image runs as UID 10001. On Linux ensure that user can traverse the input directory and read the log and configuration. Use narrow permissions or ACLs. If the inbox is absent, Compose refuses the bind mount. If the log is absent or unreadable, the worker reports a blocked source and retries. Fix the input and check **Sources** or `docker compose --profile monitor logs --tail 30 collector`.

## Check the deployment

```sh
curl -fsS http://127.0.0.1:8000/ready
docker compose --profile monitor exec -T collector .venv/bin/python -m app.collect --config /config/collector.toml --check
```

Run the second command only for the monitor profile. A successful web check looks like this.

```json
{"status":"ready","version":"6.1.0","engine_version":"6.0.0","schema":"003","mode":"standalone"}
```

The version fields identify the application and offline rules independently. Readiness verifies the expected SQLite revision and readable columns. It does not contact providers, test disk capacity or prove the worker is running. For continuous collectors, `--check` requires a recent successful poll for every configured source with the same identity and interval. It does not contact a server or advance a cursor. A quiet file with a current check is healthy. **Sources → Refresh** shows **Poll overdue** when a check is older than three intervals or 60 seconds, whichever is longer. Significant future clock skew is flagged too. A one-shot collector or replay has no continuous schedule.

## Back up and test recovery

Run from the checkout used to start the app. Protect backups like the original SQLite file. Each includes masked event text, incident activity, checkpoints and correlation keys. The original logs, external credentials, source configuration and environment file are separate. Keep them private. The following commands require schema 003, shared by V6 and V6.1.

```sh
uv run --locked python -m app.maintenance backup backups/before-upgrade.db
uv run --locked python -m app.maintenance verify backups/before-upgrade.db
uv run --locked python -m app.maintenance restore backups/before-upgrade.db data/recovered.db
LOGALISER_DB=data/recovered.db uv run --locked python -m app --port 8011
```

Open [the recovered history](http://127.0.0.1:8011), inspect reports and compare incident counts. Stop the test instance before switching over. Set `LOGALISER_DB` to the same recovered path for **both** the worker and the app. An older checkpoint may replay log lines or miss already rotated records. Check the source position before resuming.

The CLI uses SQLite's online backup API, including committed write-ahead log pages. It checks schema and SQLite integrity before publishing a copy. It refuses to replace a destination or its sidecars. Choose a fresh name on a local filesystem supporting hard links. A busy or failing database can cause a nonzero exit. Verification checks file integrity and schema, not the accuracy of the saved findings.

For a running Compose instance, use the CLI in the container. The host checkout's default database is independent of the named volume.

```sh
docker compose exec -T logaliser .venv/bin/python -m app.maintenance backup data/before-upgrade.db
docker compose exec -T logaliser .venv/bin/python -m app.maintenance verify data/before-upgrade.db
mkdir -p backups
docker compose cp logaliser:/opt/logaliser/data/before-upgrade.db backups/
```

Choose a fresh backup name on the host and in the volume. Store a copy off the machine. You can test the exported file with the Python restore command above. To validate a recovery inside the volume, run `docker compose exec -T logaliser .venv/bin/python -m app.maintenance restore data/before-upgrade.db data/recovered.db`. To activate this copy, stop both services, configure `LOGALISER_DB=/opt/logaliser/data/recovered.db` in the shared Compose service settings and recreate both services. Confirm the health check, report count and source positions. Preserve the original for rollback.

## Upgrade and rollback

1. Record the current commit and stop collection. Use `docker compose --profile monitor stop collector` for the container worker. Back up the database before updating. On a V6 checkout without the snapshot CLI, stop all writers and retain a copy of the entire data directory or volume, including any SQLite sidecars.
2. Stop the workbench and update the checkout. V6.1 keeps V6 schema 003. When upgrading from V5, keep an untouched backup of the original and let the new web app apply migration 003 before starting a worker. Existing reports remain snapshots.
3. Restart the chosen mode and verify `/ready`, a saved report and a fresh worker poll. For Docker use the same Compose project and volume as before.
4. To roll back, stop both services and return to the previous checkout with its matching pre-upgrade database. Keep newer data separate until the recovered instance is verified.

`docker compose --profile monitor --profile demo down` stops the services in this project and retains the named volume. Avoid `down -v` if the history matters. Ctrl+C stops a foreground Python process. Demo state is disposable.
