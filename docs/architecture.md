# Architecture and data handling

Logaliser is a single-user FastAPI application. A report represents one immutable snapshot of the submitted events and up to three independent inference results. The application performs no remediation.

```mermaid
flowchart TD
    A[Browser or local client] --> B[Request limits and consent]
    B --> C[Parse, mask and group]
    C --> D[Select evidence]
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

## Processing a submission

1. [HTTP layer](../app/main.py) enforces content type, body bounds and strict request validation. Unconfigured routes reject the whole job before any outbound calls. The sample page uses offline rules and does not write to history.
2. [Analysis](../app/analysis.py) assigns IDs using the original line numbers. Blank lines are skipped. Plain lines, optional bracketed levels, timestamped text and JSON Lines are accepted. JSON objects can use `message` or `msg`, `level` or `severity`, and `timestamp` or `time`. Unrecognized lines remain visible. Offset-aware timestamps become UTC. Naive timestamps retain their local value. The event table preserves file order.
3. Messages pass through masking before grouping. The pattern key combines level and message after replacing selected identifiers, durations and long numbers. Count is the frequency across the whole input. A repeated event keeps its own line and shares a count with its group.
4. The sampler prioritizes errors, warnings and informational messages in that order. It takes the last occurrence of each of up to ten distinct patterns, restores file order and sends at most 180 message characters per event. Preview uses the same [sample function](../app/findings.py). The timeline strip shows the first 60 events in order. Bar height represents severity, not elapsed time.
5. [Provider adapters](../app/providers.py) dispatch selected requests concurrently. The default transport ignores environment proxies and refuses redirects. Each request has a 100-second outer deadline and a 64 KiB response limit. Individual provider errors keep the rest of the investigation usable.
6. A finding contains a category, severity, hypothesis, two evidence slots, one next check and missing information. Both slots must cite IDs from the sample. Free text references matching `L<number>` are checked too. This verifies membership only. An existing line may be irrelevant, and a plausible inference may be wrong.
7. [Persistence](../app/storage.py) stores a UUID, UTC creation time, summary title and JSON snapshot. The first startup runs the [Alembic migration](../migrations/versions/001_reports.py) automatically. Keep one server worker. Back up the database with the app stopped before changing versions. New snapshot fields should provide defaults or migrate existing reports.

## Boundaries and limitations

- **Trust boundary.** No user accounts or authorization. Keep the service bound to loopback. Anyone with process or database access can read the history, submit paid requests and delete reports. The application cannot enforce how a configured external service handles its inputs.
- **Sensitive data.** Masking covers selected credential fields, bearer credentials, some key prefixes, URL user info, emails and IPv4 addresses. Detection can miss unusual formats, encoded values, multiline secrets and personal data. Some keys cause the rest of a message to be masked. Remove sensitive content before pasting. Inspect the preview before granting hosted access.
- **Retention.** The application does not save the raw upload as a file. Unrecognized text can still survive unchanged in SQLite, exported JSON or provider responses. SQLite is plaintext. Deleting a row does not securely erase disk pages, backups or copies retained by third parties. No automatic expiry runs.
- **Untrusted input.** Log data can include instructions. The system message treats it as evidence, model output is validated, and Jinja escapes displayed text. No generated commands are executed. Human review remains necessary.
- **Scope.** One hypothesis per route, no cross-run memory, no automated root cause confirmation and no streaming ingestion. Stack frames are separate lines. Grouping and sampling can hide context. Compare against the full event log before relying on a conclusion.
- **Frontend.** Server-rendered Jinja templates, local CSS, JavaScript and inline SVG keep the offline view free of CDNs and Node build steps. The bounded sampler uses Python collections. A dataframe engine would add unnecessary startup cost at the current input size.
