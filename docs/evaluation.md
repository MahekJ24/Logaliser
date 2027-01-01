# Evaluation and development

## Live integration check

The [Docker lab](../lab/README.md) compares ten real HTTP transactions against a predefined outcome matrix. CI starts a fresh seven-service stack, waits for the production collector and checks each request through the lab API. A failure on any expected HTTP status, offline rule, incident lifecycle transition or evidence link fails the job. The local fixture tests separately exercise broken traces, wrong responses, absent polls and cases split across multiple reports.

## Offline regression gate

```sh
uv sync --locked
uv run --locked ruff format --check
uv run --locked ruff check
uv run --locked pytest -q --cov=app --cov-fail-under=85
uv run --locked python -m evaluations.run
```

[CI](../.github/workflows/ci.yml) runs these checks and checks the standard and disposable Compose services, file collection, backup verification and restore. The [release tests](../tests/test_release.py) also cover overdue workers, partial schemas, write-ahead logs and refusal to overwrite existing files. An evaluation run fails if any response lacks a valid finding, if any checked evidence ID is absent from the sample or if exact category accuracy falls below 85%. A failing workflow reports a failed check. Repository maintainers control whether that check is required for merging.

The [50 synthetic fixtures](../evaluations/cases.json) cover database, network, capacity, authentication, application and unknown signals. They intentionally exercise the offline rules. They are small smoke cases with known keywords. They do not estimate real-world incident accuracy, severity calibration, semantic grounding or model performance.

## Input handling and limits

```sh
uv run --locked python -m evaluations.robustness --strict --stress --output /tmp/logaliser-audit.json
```

The [audit](../evaluations/robustness.py) posts 75 synthetic requests through the HTTP API with a temporary SQLite database and an offline-only adapter. It records the expected action, response code, calls to the real scoring function, result state, HTTP failures, save outcome and issue details. It reloads each saved snapshot, requests its HTML page and blocks outbound HTTP. The CLI flag `--strict` makes a mismatch fail CI. It is separate from the application's `strict_input` option, exercised for every recoverable case in [the tests](../tests/test_quality_history.py).

| Group | Cases | Expected handling | v4.0.0 matched | v4.1.0 matched |
| --- | ---: | --- | ---: | ---: |
| Valid controls | 15 | Accept | 15 | 15 |
| Unusable files | 18 | Reject | 3 | 18 |
| Recoverable defects | 26 | Warn and analyze usable evidence | 0 | 26 |
| Boundary cases | 9 | Accept 5 and reject 4 | 9 | 9 |
| HTTP envelope | 7 | Reject | 7 | 7 |
| **Total** | **75** | | **34** | **75** |

The baseline was commit `8ce7180`. A 201 without a structured quality issue counted as clean. The earlier version sometimes ignored a bad field silently. In the damaged JSON replay it counted one phantom server error. With an invalid clock on a later 200 it also reported recovery. Both outcomes have targeted regression checks.

The optional `--stress` run sends 1,000 seeded preview requests with field changes and truncation. It checks for controlled responses, retained masking and empty history. These inputs have no per-case diagnostic labels. Neither suite measures production accuracy, concurrency or throughput.

## V6 continuous incidents

Run `uv run --locked pytest -q tests/test_monitor.py tests/test_demo.py`. The monitor tests append real file records across polls, reopen SQLite, exercise mismatched IDs and clocks, force a rollback, rotate a file and delete supporting evidence. The [demo test](../tests/test_demo.py) drives the HTTP API and checks every evidence line against its saved report.

| Batch | Expected ledger state after ingestion | Direct failures | Linked failures | Recurrences |
| --- | --- | ---: | ---: | ---: |
| 1 | Open, then start investigating | 1 | 0 | 0 |
| 2 | Investigating, with an independent DNS case | 1 | 2 | 0 |
| 3 | Recovering, then confirm resolution | 1 | 2 | 0 |
| 4 | Open under the original ID | 2 | 4 | 1 |

The labelled single-report evaluation below tests a different layer. Its scores do not estimate production incident-grouping accuracy.

## V5 correlation and collection

[Tracing tests](../tests/test_tracing.py) cover mixed ID formats, W3C headers, ambiguous parents, unrelated failures, incompatible times, aliases in prompts, successful retries and a 2,000-event path. [Collector tests](../tests/test_collect.py) cover restarts, truncation, partial records, split credentials, blocked files, read interruptions, stale writers, quiet batches and deleted history.

```sh
uv run --locked --extra sftp pytest -q --cov=app --cov-fail-under=85
```

The [SFTP integration test](../tests/test_sftp.py) creates a temporary loopback server with ephemeral keys. It first requires rejection of an incorrect host key, then checks two reads and an idle poll. It skips when the extra is absent. CI runs it explicitly with the extra installed. A real hosting account may impose additional authentication and file permissions.

## Offline engine v4 regressions

[The v4 tests](../tests/test_v4.py) use the [recurring storage example](../examples/recurring-storage.txt) and focused counterexamples. They check action attribution, consequences across service and time boundaries, restoration outside the ranked results, recurrence, measurement segments and sample selection. A gateway payload check compares its user message with the extended preview and confirms local-only routing. It does not call a live provider.

```sh
uv run --locked pytest -q tests/test_v4.py
```

The historical cases below retain their original expectations. They check compatibility with previous classifications and measurements. The new tests assess additional properties, including whether an explanation has evidence on both sides of an action.

## Existing offline engine regressions

[Engine tests](../tests/test_engine.py) check ranking, specificity, abstention, negation, severity, evidence position, long messages, parsing and directional recovery windows. [API tests](../tests/test_api.py) check masking across the preview, database, saved page and JSON export, as well as the offline HTTP boundary. These tests run as part of the existing pytest job.

To validate a dictionary change, add a positive example, a negative control containing a similar word and a case with a competing category. Check the selected rule and the actual cited line. Keep examples used for tuning separate from independently labelled performance evaluations.

## Compare complete offline reports

[The comparison runner](../evaluations/compare.py) submits each synthetic incident to the offline route with FastAPI's test client. It uses a temporary SQLite database, disables configured models, blocks outbound adapter requests and checks the saved JSON against the response. Save the output outside version control. A result file contains the input logs, expectations, actual checked values, mismatched fields and complete API report.

```sh
uv run --locked python -m evaluations.compare --strict --output /tmp/first-suite.json
uv run --locked python -m evaluations.compare --cases evaluations/extra.json --strict --output /tmp/second-suite.json
```

The two suites use the same scoring rules. Each incident passes only when all labelled fields agree. A missing metric produces an empty sequence and an unknown duration is null. Measurements are rounded to two decimal places. Phase labels select the first occurrence of a stage. Endpoint expectations include all failed routes, their total 5xx counts and the latest episode's recovery and duration. The deployment gap is the shortest measured deployment-to-failure interval, and repeats use the largest normalized group. A section only counts cases with an expectation for it.

| Synthetic suite | Category | Measurements | Trends | Lifecycle | Impact | All labelled fields |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| [First 80](../evaluations/incidents.json), initial run | 75/80 | 33/33 | 24/24 | 44/45 | 41/41 | 74/80 |
| First 80 after corrections | 80/80 | 33/33 | 24/24 | 45/45 | 41/41 | 80/80 |
| [Next 20](../evaluations/extra.json), first pass at `e3f413f` | 19/20 | 9/11 | 8/10 | 20/20 | 14/15 | 17/20 |
| Next 20 after corrections | 20/20 | 11/11 | 10/10 | 20/20 | 15/15 | 20/20 |

The first batch exposed missing database, storage, memory, DNS and traceback vocabulary plus an unrelated recovery. The second caught a missing access-log timestamp, an incorrectly classified HikariCP timeout and an unrecognized binary memory ratio. The expected fields stayed fixed during correction. Both suites now run in CI with zero allowed mismatches. These are authored regression examples. Their results cannot establish production accuracy or the quality of unlabelled claims, free-text explanations or model responses.

## Evaluate a configured model

Configure an authorized local model following the [provider guide](providers.md). Start with one request. Each case makes one client request on the selected route. The runner keeps hosted consent and fallback disabled and does not save Logaliser reports. The gateway can still record request metadata and apply its own limits.

```sh
uv run python -m evaluations.run --route gateway --limit 1
uv run python -m evaluations.run --route ollama --limit 5
```

The gateway `demo` mock generates placeholders. It should fail the classification threshold on the first database case even when the connection and schema are correct. Use a real structured local model to evaluate classification. Record its exact model tag, gateway alias, runtime and dataset revision when comparing runs.

The CLI reports the requested model, number of valid findings, correct classifications divided by all cases, median client latency and failed case numbers. Unknown classifications count as correct only on unknown examples. Failures count as incorrect. The UI provides side-by-side comparison for individual submissions without assuming a ground-truth category.

## Extend the project

- **New format.** Add a parser fixture with a timestamp, level, masked value and expected physical ID. Keep unsupported inputs visible. Check both saved snapshots and the sampled prompt.
- **New provider.** Extend route validation and the server-side registry, declare its privacy class, implement request and response mapping, and add a UI label. Cover no-consent rejection, malformed output, unavailable service and one successful structured response with a fake transport.
- **New schema.** Keep the gateway's closed scalar schema, Pydantic validation and stored reports compatible. Include examples with fabricated citations and IDs that exist outside the chosen sample.

## Next milestones

1. Validate a deployed gateway using a restricted test application. Capture request IDs for local inference, denied routing, timeout and explicitly authorized fallback.
2. Build an independently labelled evaluation set with multistep failures, conflicting signals, benign warnings and irrelevant evidence. Score citation support separately from citation existence.
3. Add multiline stack trace grouping and context around each selected event. Preserve source line ranges and compare token budgets and accuracy before raising input limits.
4. Evaluate authenticated workspaces, retention controls and live ingestion before any shared deployment.
