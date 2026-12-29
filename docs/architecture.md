# Architecture and data handling

Logaliser is a single-user FastAPI application. A report represents one immutable snapshot of the submitted events and up to three independent inference results. The application performs no remediation.

```mermaid
flowchart TD
    A[Browser or local client] --> B[Request limits and consent]
    B --> C[Parse, mask and group]
    C --> R[Match and rank offline rules]
    R --> S[Measurements, lifecycle and impact]
    S --> X[Correlate actions and outcomes]
    X --> D[Select evidence]
    X --> J
    D --> E[Preview]
    D --> F[Selected routes]
    F --> G[Offline rules]
    F --> H[Gateway]
    F --> I[Native adapters]
    G --> J[Report]
    H --> K[Validate fields and references]
    I --> K
    K --> J
    J --> L[(SQLite)]
```

## Optional collection

A [separate polling process](../app/collect.py) reads bounded file slices locally or over SFTP. It runs the same analysis and local baseline directly. It has no route selection, hosted inference or gateway fallback. A versioned checkpoint and optional report commit together in SQLite. Only the [public status fields](../app/sources.py) reach the web app. The browser cannot supply a collector path, endpoint, key or command. See [server integration](server-integration.md).

### V6 persistence

During a poll, the [monitor](../app/monitor.py) updates one incident summary per source, service and rule or HTTP route. It appends evidence and operator actions to a separate activity table. The cursor, retained report, incident summaries and new activity commit in one transaction. A stale cursor rolls back. Status changes acquire the SQLite write lock before checking the revision. Resolution clears the pending links for that incident and invalidates a stale reader if necessary.

The collector derives keyed fingerprints from recognized IDs before discarding the report-local alias map. It retains up to 256 recent failure records in a source checkpoint. Public status, snapshots and model requests exclude that map, the fingerprints and their per-source key. The key and checkpoint share the same plaintext database. Protect the file and its backups accordingly. The fingerprints support equality tests within one source. They do not authenticate events.

Deleting evidence rebuilds the affected summaries from surviving rows. It drops dependent links that lost their supporting line and removes an incident with no remaining direct failure. History deletion never rewinds a file position. The [demo process](demo.md) uses a separate temporary directory and a mock-only provider map.

## Processing a submission

1. [HTTP layer](../app/main.py) enforces content type, body bounds and strict request validation. Unconfigured routes reject the whole job before any outbound calls. The sample page uses offline rules and does not write to history.
2. [Analysis](../app/analysis.py) assigns IDs using the original line numbers. Blank lines are skipped. Plain lines, optional bracketed levels, timestamped text and JSON Lines are accepted. JSON objects can use `message` or `msg`, `level`, `severity` or `loglevel`, and `timestamp` or `time`. The parser handles common Compose prefixes, syslog-style timestamps, bracketed thread labels and the ERR abbreviation. [Quality checks](../app/quality.py) distinguish recognizable events without a level from unusable records. In a mixed file the latter appear as content-free OTHER placeholders. They cannot enter scoring, sampling, prompts or telemetry. Strict mode stops on any recorded issue. Offset-aware timestamps become UTC. Naive timestamps retain their local value. The event table preserves file order.
3. Messages pass through masking before grouping. The pattern key combines level and message after replacing selected identifiers, durations and long numbers. Count is the frequency across the whole input. A repeated event keeps its own line and shares a count with its group.
4. [Offline engine v6](offline-engine.md) scans all usable events before sampling. It prioritizes evidence for the leading diagnosis, impact and recovery, then competing matches and context. Remaining space goes to varied patterns. The sample contains up to ten events by default or sixteen with extended evidence. Events stay in file order with at most 180 message characters each. Preview uses the same [sample function](../app/findings.py). The timeline strip shows the first 60 events in order. Bar height represents severity, not elapsed time.
   [Measurement extraction](../app/telemetry.py) and [incident reconstruction](../app/incident.py) use all usable events. The [tracing pass](../app/tracing.py) groups services by report-local aliases and builds directed links from explicit dependencies and span relationships. The [correlation pass](../app/correlation.py) builds report evidence links. Extended evidence includes only roles and selected links alongside the sampled events. Sanitized service and operation tags, query-free HTTP paths and numerical observations can be stored separately from the message. Paths and tags can still contain personal information.
5. [Provider adapters](../app/providers.py) dispatch selected requests concurrently. The default transport ignores environment proxies and refuses redirects. Each request has a 100-second outer deadline and a 64 KiB response limit. Individual provider errors keep the rest of the investigation usable.
6. A finding contains a category, severity, hypothesis, two evidence slots, one next check and missing information. Both slots must cite IDs from the sample. Free text references matching `L<number>` are checked too. This verifies membership only. An existing line may be irrelevant, and a plausible inference may be wrong.
7. [Persistence](../app/storage.py) stores a UUID, UTC creation time, summary title and JSON snapshot. The first startup runs the [Alembic migration](../migrations/versions/001_reports.py) automatically. Keep one server worker. Back up the database with the app stopped before changing versions. New snapshot fields should provide defaults or migrate existing reports.

History reads summary columns without loading snapshots. Search, sort and selection run in the browser. Selection uses a set of IDs across pages and resets when the filter changes. Deletion runs in one SQLite transaction with up to 400 bound IDs per statement. A stale selection rolls back every chunk. A newly inserted row cannot join an earlier selection. Renaming updates only the summary title. There is no schema migration for these changes.

## Boundaries and limitations

- **Trust boundary.** No user accounts or authorization. Keep the service bound to loopback. Anyone with process or database access can read the history, submit paid requests and delete reports. The application cannot enforce how a configured external service handles its inputs.
- **Sensitive data.** Masking covers selected credential fields, session IDs, URL signatures, bearer credentials, some key prefixes, URL user info, emails and IPv4 addresses. Detection can miss unusual formats, encoded values, multiline secrets and personal data. Recognized keys mask the remainder of their message. When a key has no value the next nonblank line is conservatively masked too, which can discard a diagnostic line. Review old snapshots separately because previous masking is unchanged. Remove sensitive content before pasting. Inspect the preview before granting hosted access.
- **Retention.** The application does not save the raw upload as a file. Unmasked text in accepted events can still survive unchanged in SQLite, exported JSON or provider responses. SQLite is plaintext. Deleting a row does not securely erase disk pages, backups or copies retained by third parties. No automatic expiry runs.
- **Untrusted input.** Log data can include instructions. The system message treats it as evidence, model output is validated, and Jinja escapes displayed text. No generated commands are executed. Human review remains necessary.
- **Scope.** One primary finding per route and up to three ranked offline explanations, manual reports remain independent, no automated root cause confirmation and no streaming ingestion. Stack frames are separate lines. Grouping and sampling can hide context. Compare against the full event log before relying on a conclusion.
- **Frontend.** Server-rendered Jinja templates, local CSS, JavaScript and inline SVG keep the offline view free of CDNs and Node build steps. The bounded sampler uses Python collections. A dataframe engine would add unnecessary startup cost at the current input size.
