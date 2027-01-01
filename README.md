# Logaliser

Logaliser is a self-hosted workbench for investigating application failures. Paste a log excerpt, inspect recurring errors and follow a hypothesis back to the lines that support it. Run the same evidence through a local model, an LLM gateway or a hosted model to compare their findings side by side.

**Offline investigation engine v6** checks input quality and scans every usable event against a [versioned knowledge base](app/knowledge.toml). It connects failure signals with affected routes, measures changes after corrective actions and preserves repeat failures after a temporary recovery. Click a line reference to verify any observation. It runs entirely on the local machine.

The [incident monitor](docs/offline-engine.md#continuous-incidents) keeps an investigation open across collection windows. Follow a checkout failure across services, inspect the exact log lines and see a resolved incident reopen when it happens again.

**Version 6.1.0** adds deployment profiles, readiness checks and verified database snapshots. See the [release notes](CHANGELOG.md) and [deployment guide](docs/deployment.md) for upgrade and rollback instructions.

## Run the guided demo

From this checkout with [uv](https://docs.astral.sh/uv/) and Python 3.12 or 3.13, run

```sh
uv run --locked python -m app.demo
```

Open [the demo](http://127.0.0.1:8010/incidents). Choose **Start investigation → Trace checkout → Send recovery → Resolve → Repeat failure**. Confirm the resolution when prompted. The [two-minute presentation guide](docs/demo.md) includes the narration, expected evidence and reset instructions.

This local process uses a temporary database, a synthetic log file and offline rules. It ignores the normal database and model configuration. Stop with Ctrl+C to discard the session.

## Test against a live checkout stack

The optional [Docker incident lab](lab/README.md) runs Nginx, FastAPI, PostgreSQL and Redis alongside a separate workbench and collector. Compare ten controlled requests with the actual offline findings. Two requests return HTTP 504 for different reasons.

```sh
docker compose -p logaliser-lab -f lab/compose.yaml up --build --wait
```

Open the [lab console](http://127.0.0.1:8021), choose **Run all** and inspect the [lab monitor](http://127.0.0.1:8020/incidents). Save the comparison as HTML or JSON before [resetting the lab](lab/README.md#isolation-and-reset). The normal workbench and its history stay separate.

## Try it in two minutes

Use Python 3.12 or 3.13 and [uv](https://docs.astral.sh/uv/). Run this command from the checkout containing `pyproject.toml`.

```sh
uv run --locked python -m app
```

Open [localhost:8000](http://localhost:8000). The sample works offline after installation. No API key, external database or model download is required.

1. Open **New investigation**, click **Use sample** and select **Offline rules**.
2. Preview the sampled data. Logaliser selects ten events from the [18-line checkout incident](examples/checkout.txt).
3. Run the investigation. The input contains six errors and four warnings. Click **L13** to inspect the exhausted connection pool and **L6** to see the earlier capacity warning.
4. Open **Why this result?** to inspect the matched phrase and points. Select **Knowledge base** and search for a phrase such as `quota` to explore the current rules.
5. Open **Measurements and trends**. Expand the order latency readings to follow the climb from 83 ms to 5,028 ms. The lifecycle shows the first successful order 61 seconds after the first 503.
6. Search for `exhausted` to find all three occurrences. Reopen the report from **History**, export JSON or delete it.

The warning and subsequent failures suggest a useful next check. They cannot establish whether the deployment, traffic or a leak caused the problem.

### Trace a checkout across services

Choose **New investigation → Trace checkout → Offline rules** and run the [11-line example](examples/linked-checkout.txt). Open **Cross-service requests**. The ledger reports storage exhaustion at L5. Orders reports a failed write 41 ms later at L7, then the edge service returns 503 another 28 ms later at L8. Both callers name their dependency and both span relationships agree. A simultaneous mailer problem belongs to another trace.

Use **Why these links?** to check the observations. Switch to R1 to see a shared request without a failure path. **Show in event log** filters the table by the selected group. The labels are local to one investigation.

### Follow two branches of a failure

Select **New investigation → Trace branches → Offline rules** and run the [12-line sample](examples/branched-checkout.txt). Under **Cross-service requests**, switch between the branches and open the linked lines.

| Trace | What to check |
| --- | --- |
| T1 | Ledger reports storage exhaustion at L2. One branch runs through orders to checkout (L3 → L5). The other reaches receipts (L4). Exports at L6 carries a conflicting request ID and stays separate. |
| T2 | The same ledger → orders → edge sequence repeats. The edge identifies its failed child by span alone. **Service links across all requests** counts two distinct IDs for each repeated pair. |
| T3 | Inventory and pricing both failed under the cart span. The caller names neither service. Check **Unlinked failures** to see why the engine leaves the cause open. |

Each arrow follows the order in which failures were recorded. It points from a dependency to a caller. The [evidence rules](docs/offline-engine.md#cross-service-evidence) describe what the logs can establish.

### Analyze new server logs periodically

The optional collector follows local files or uses read-only SFTP access. It saves offline reports to the same local database. Manual investigations work without any collector, SSH library or server connection.

Follow the [server integration guide](docs/server-integration.md) for a two-terminal demo, SSH key setup, cPanel options, a WHMCS event design and operational limits. **Sources** shows the last check, errors and latest saved report. Open **Incidents** to follow collected failures across batches. Each report remains a snapshot. Supply one ordered stream per source with shared trace IDs and named dependencies. Manual investigations stay in History.

### Investigate a recurring failure

Choose **New investigation → Try recurring failure → Offline rules** to load [30 synthetic events](examples/recurring-storage.txt). Try the default preview, then enable **Extended evidence** and compare the two samples. The offline result uses the complete log with either option.

In the report, filter the timeline to `reports`. Disk usage drops from 100% to 64% after an 8 GiB cleanup, then reaches 96% in 30 seconds. The later connection pool reset has no measured effect in the evidence. Expand **Evidence links** to inspect possible downstream failures. In **Observed impact**, find the first successful export 45 seconds after a 503, followed by a second failure 28 seconds later. The successful request on `mirror` belongs to another service.

History preserves the original findings. To use v6 on an earlier incident, submit its sanitized source again.

### Check a damaged log

Paste this into **New investigation** and choose **Preview sampled data**.

```log
11:00:00 ERROR GET /buy 500
{"message":"GET /ghost 500"
25:61:00 INFO GET /buy 200
```

Logaliser excludes the truncated JSON at L2. It keeps the request at L3, flags the clock and leaves the original failure open. The evidence contains L1 and L3. Click a warning in the report to locate the affected line. With **Strict input** enabled, either defect stops investigation before scoring, inference or storage. Inputs without usable events are always rejected. [Input handling and limitations](docs/offline-engine.md#input-quality).

### Manage saved reports

Open **History** to search by title or ID, sort, rename, download JSON or delete reports. Select individual rows across pages or use **Select all** for every report matching the current search. Changing the search clears your selection. Review the count before confirming permanent deletion. The sample stays separate from saved history. Renaming a history entry leaves its original analysis intact.

### Run with Docker Compose

```sh
docker compose up --build --wait
```

The default service runs on [localhost:8000](http://localhost:8000) with a named SQLite volume. `docker compose down` preserves history. For an isolated replay, run `docker compose --profile demo up --build --wait demo` and open [the demo monitor](http://127.0.0.1:8010/incidents).

To collect local files automatically, follow the [monitor profile quickstart](docs/deployment.md#first-monitored-file). The containers do not receive the host's `.env`. Use Python for SFTP, a gateway or Ollama on the host.

## Connect a model

Copy `.env.example` to `.env` if you do not already have one. Uncomment the desired settings, enter your own values and restart. Keep credentials on the server.

| Route | Server settings | Purpose |
| --- | --- | --- |
| Offline rules | None | Full-input analysis with weighted rules, no LLM |
| LLM Gateway | `GATEWAY_API_KEY` and `GATEWAY_MODEL` | Authenticated structured requests and traceable request IDs |
| Ollama | `OLLAMA_MODEL` | Direct inference with a trusted local daemon |
| Gemini | `GEMINI_MODEL` and `GEMINI_API_KEY` | Direct hosted structured generation |
| OpenAI | `OPENAI_MODEL` and `OPENAI_API_KEY` | Direct hosted chat completions |

Choose up to three routes per investigation. The UI preselects the gateway when configured. Model routes receive the same previewed sample. The default cap is ten events. Extended evidence allows up to sixteen with relationship labels. Compare the finding, evidence, latency, reported tokens and optional estimated costs. Failed routes retain an error alongside the successful results.

**Privacy defaults.** Hosted processing and gateway fallback each require an explicit choice. Remove sensitive data before submission. Masking is best effort. The app stores parsed events locally in plaintext and has no login. Keep it on a trusted single-user machine.

## Documentation

- [Server integration](docs/server-integration.md) covers local files, SFTP, cPanel and WHMCS.
- [Offline engine v6](docs/offline-engine.md) explains scoring, the incident timeline and how to extend the dictionary.
- [Gateway walkthrough and native providers](docs/providers.md) covers the first request, consent, mock behaviour and troubleshooting.
- [API reference](docs/api.md) includes runnable examples, limits and error handling.
- [Architecture and data handling](docs/architecture.md) describes parsing, inference boundaries, persistence and limitations.
- [Evaluation and development](docs/evaluation.md) explains scoring, CI and the next engineering milestones.

## Development checks

```sh
uv run ruff format --check
uv run ruff check
uv run pytest -q --cov=app --cov-fail-under=85
uv run python -m evaluations.run
uv run python -m evaluations.robustness --strict
uv run python -m evaluations.compare --strict
uv run python -m evaluations.compare --cases evaluations/extra.json --strict
```

The offline checks require no external credentials. CI tests the optional SFTP reader against a local server with ephemeral keys. CI checks 75 input-handling cases and 50 classification fixtures, then compares 100 synthetic incidents against [labelled results](docs/evaluation.md). Evaluate real model quality separately with independently labelled incidents.
