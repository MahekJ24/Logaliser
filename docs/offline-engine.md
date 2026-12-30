# Offline investigation engine v6

Choose **Offline rules** in a new investigation. The engine evaluates the sanitized input before a model sample exists. It operates with no external services, embeddings, downloads or training step. The server loads [knowledge.toml](../app/knowledge.toml) at startup using Python's standard TOML reader and a [validated schema](../app/knowledge.py).

## Continuous incidents

Open **Incidents** after starting the [optional collector](server-integration.md). Each report still describes its own batch. The monitor adds a timeline across new batches from a single source. The [checkout demo](demo.md) exercises the same code without a server connection.

- A non-benign error or an HTTP 5xx opens an incident. Warnings and excluded rows alone do not open one. The key combines the source name, service and strongest matching rule or exact HTTP method and path. Other failures use the operation or a generic error bucket. Sparse logs can group unrelated problems, so include service and operation names.
- A caller failure can attach to an earlier failure when both share a recognized trace or request ID and the caller failed strictly later within five minutes of the first linked failure. The caller must name the dependency or have a unique failed child in the same trace. For an unnamed dependency, the monitor requires both a child span ID and its parent ID matching the caller span. This stricter check keeps partial span records from merging persistent incidents. Conflicting request or parent-span evidence blocks the link. The monitor retains up to 256 prior tagged failures, clearing candidates on rotation and pruning them on success or resolution. Display aliases such as T1 are local to one report.
- **Start investigation** records a human action. A later matching INFO recovery phrase on the same service or a 2xx for the same HTTP route moves an active case to **Recovering**. The event must follow the most recent evidence by at most 24 hours. Silence and an unrelated health check never close it. Unclassified errors require human review.
- **Resolve** confirms closure. A later failure after recovery or resolution reopens the original incident and increments recurrences. Manually reopening a case does not increment that count. An older, comparable dated error is retained as late evidence without reopening the case. Use full UTC timestamps. Time-only clocks cannot distinguish days, and missing clocks prevent automatic recovery and cross-window links.
- Severity reflects the strongest retained direct failure. Critical events take precedence, followed by high-impact rules or repeated direct failures. A linked failure adds impact without creating a second direct failure for the same event.

The timeline follows collection order with the latest addition first. The path selector opens on the most recent linked branch. Select another terminal service and batch to inspect a sibling branch or an earlier occurrence. A later independent failure still appears in the activity list. Each batch link opens the original report at its physical line. A matched sequence is a lead for investigation. It cannot establish causality.

## Cross-service evidence

The [tracing pass](../app/tracing.py) operates on one investigation. It accepts flat JSON keys and named text fields. Each record still needs a recognizable log event and a service name to participate. Use [the checkout fixture](../examples/linked-checkout.txt) to verify ingestion.

| Field | Interpretation |
| --- | --- |
| `trace_id` or `traceId` | Preferred grouping key, such as a 32-character hex trace ID |
| `request_id`, `req_id`, `x-request-id` or `correlation_id` | Fallback grouping when a trace ID is absent |
| `span_id` and `parent_span_id` | A child event identifies the caller by its parent span within a trace |
| `traceparent` | An **inbound** [W3C version 00 header](https://www.w3.org/TR/trace-context/). Extracts the trace ID and remote parent span. Keep the local span ID separate |
| `dependency`, `upstream` or `peer.service` | An explicit service name reported by the caller. Must match the earlier failing service |

Flat field names tolerate common case and separator variations. Use 3–96 character string IDs with letters, numbers, dots, underscores, hyphens or colons, starting with a letter or digit. All-zero values, common placeholders, malformed headers and conflicting IDs trigger a quality issue. Reports carry aliases such as T1, R1 and S1 for recognized fields. Aliases reset for each analysis. They are unsuitable for joining reports. Other occurrences of an identifier in arbitrary text can remain visible. Review masked samples before sharing.

A trace takes precedence over a request ID. The engine never fills in a missing trace by stitching request IDs across groups. Different trace IDs stay separate. A group must span at least two named services. A clock reversal, incompatible clocks or a span of more than five minutes from the first event starts a separate window. Invalid clocks do not participate. Entirely untimed streams permit shared context across 30 physical lines.

A possible failure path needs strictly ordered timestamps, a shared ID, two failed services and either a named dependency or a matching child-to-parent span. Failure includes HTTP 5xx or a non-benign ERROR without a parsed HTTP status. Arrows point from the earlier failing dependency to its caller. A matching request ID gives limited support. A matching trace and a supported hop give moderate support.

1. Match eligible failures by the service the caller names or the parent span within a trace. A report can use the remote parent from an inbound trace header even when the child has no local span ID. The monitor applies the additional requirement above when a service name is absent.
2. Reject conflicting request IDs even if spans agree. Carry the predecessor's request ID through intervening failures without an explicit request ID. Ignore malformed dependency names as evidence and flag invalid context. A failed service cannot point to itself.
3. A matching child span narrows the candidates. When several child services fit, the caller must name one. Distinct candidate request IDs require disambiguation. Repeated observations for one service and request use the most recent eligible failure. A successful retry or explicit recovery clears the matching service on that trace while keeping failures with a different explicit request ID.
4. Keep one supported predecessor per failed event. Several callers may point to the same failure. Store shared links once. Show the longest path first and let the reader switch between the terminal events. Other failures stay visible with a reason when the evidence does not support a link.

Try [Trace branches](../examples/branched-checkout.txt). **Service links across all requests** aggregates direct links inside this report. A chain from ledger to orders to edge contributes two pairs. It never adds a direct ledger-to-edge link. One ID reused across time windows counts once toward the distinct ID total. HTTP counts describe 5xx events at the caller end of each pair. These counts cannot establish the number of affected users.

A path describes reported failures in file order. It cannot prove a root cause, detect spoofed IDs, align skewed clocks or reconstruct unlogged calls. A shared request with no supported direction appears as context only. The existing route-level success indicator still describes the method, path and service across requests. It cannot establish that a specific transaction completed.

For instrumentation, see the [OpenTelemetry log record data model](https://opentelemetry.io/docs/specs/otel/logs/data-model/). Use a flat log export for V5. Native OTLP payloads require a separate adapter.

## Try a mixed failure

```log
10:02:10 WARN Database check passed
10:02:15 ERROR Database write failed: no space left on device
10:02:17 ERROR POST /orders 503
10:02:28 INFO GET /health 200
10:02:36 INFO POST /orders 201
```

The storage rule recognizes `no space left` and outranks the generic database rule for the same clause. Inspect the write target, free blocks, inodes and quotas. A health check on another path cannot close the order failure. The final line provides evidence that one order request succeeded. That observation alone cannot prove sustained recovery or causation.

## Input quality

The [ingestion checks](../app/quality.py) run before the dictionary, time correlation, sampling and model calls. The same policy applies to every route. Previewing never saves a report.

| Input | Default action |
| --- | --- |
| Binary control bytes, Unicode replacement characters, private key markers, empty input or exceeded limits | Reject before scoring |
| No usable event, including unrelated prose or a file containing only broken JSON | Reject with an explanation |
| Broken JSON, duplicate keys, contradictory levels, conflicting service names or contradictory HTTP fields alongside valid records | Exclude the affected rows and retain physical line references |
| Unsupported HTTP status, invalid measurement, conflicting values or inconsistent pool counts | Flag the issue. Omit invalid interpretations. A raw connection count above an earlier pool size can still be valid after a resize |
| Invalid, missing or inconsistent clocks | Keep usable message evidence. Avoid unsupported elapsed times and recovery links |
| Valid events with no known rule match | Return an unknown finding and keep the evidence |

Strict input converts warnings to a rejection. The issue list shows up to 50 entries and keeps the total count. HTML and JSON exports use the same snapshot. Blank lines retain their place in line numbering. Repeated records can be meaningful and are never deduplicated automatically.

Supported signals include known log levels, timestamps, HTTP requests, measured values, service tags, common lifecycle messages, recognizable stack frames and flat JSON log messages. A JSON record with only HTTP or measurement fields needs a usable request or reading. Unknown fields are never turned into searchable free text. An unsupported custom prefix can be excluded. A recognizable prefix can also precede misleading text. A clean result means the checks found no supported defect. It cannot certify completeness, authenticity or factual accuracy. The percentage parser expects a 0–100 scale, which can flag CPU readings aggregated over multiple cores.

## From input to report

1. [Normalize and mask](../app/analysis.py) the bounded input. Preserve original physical IDs and aggregate repeated patterns without dropping their individual occurrences.
2. [Scan and rank](../app/engine.py) each WARN and ERROR message, including normalized FATAL and CRITICAL events. Split clauses at commas, semicolons, newlines, “but” and “however”. Ignore recognized negation, healthy and deprecation phrases. Context can come from informational events. OTHER rows remain visible for manual review.
3. In each clause the most specific rule wins by weight, then matched phrase length and rule ID. Count a rule at most once per event. Multiple clauses can contribute independent signals. Aggregate by service and rule within the submission.
4. Give priority to designated primary evidence, then matching errors, then more recent lines. Prefer independent diagnostic clues over another copy of the same error. The leading finding cites one or two IDs. Secondary matches are visible in **Why this result?**.
5. [Reconstruct each service](../app/incident.py) and match [corrective actions](../app/actions.py) to their own measurements. Generate [evidence links and a summary](../app/correlation.py) before allocating model input. Provider citations must stay within the previewed selection.

### Sampling and preview

The default budget is ten events. **Extended evidence** increases it to sixteen and attaches a role and up to three incoming links to each selected line. Only links between selected IDs are eligible. The extended preview and the model user message have the same content. Changing the selection resets hosted consent and fallback in the browser.

Keep primary citations first. When space permits, include the lead path and a second terminal with its immediate predecessor. Prioritize a measured intervention with its adjacent readings, the most relevant route episode and a recovery in another service. Where space permits, add rebounds, signal restorations, possible consequences, open routes, latency peaks, escalation, ranked alternatives and diverse context. Selection is deterministic and returned in file order. The report records a reason per sampled line. A capped preview can omit context even in extended mode.

Each excerpt contains up to 180 message characters. The window can move to include a late matching term. Offline analysis reads every usable event, including lines outside the preview.

### Episode history and evidence links

Dictionary hits group by service and rule. A qualifying restoration closes that episode. A later match starts another. Ranking uses the final episode for its recovery discount. Older recoveries stay in the history. The dashboard shows the full scrollable phase list and separates recovery work starting, completed actions, restoration signals, route successes and relapses.

Events are nodes identified by their physical line IDs. Each link in the report has a source, target, explanation and confidence label.

| Relationship | Evidence required |
| --- | --- |
| Possible cause | An active rule and a later error matching a configured consequence in the same service and correlation window. This yields moderate support. |
| Possible HTTP impact | A nearby error followed by a 5xx on the same service. Support is limited because requests can overlap. |
| Observed | Explicit recovery, recurrence, a paired HTTP response or a directly measured change. These links describe sequence. |

Diagnosis confidence is a separate heuristic. Multiple errors on a rule of weight seven or more give high confidence. Other matching errors give moderate confidence. Warnings alone give limited confidence. The labels are uncalibrated. Confirm suspected dependencies with traces, database diagnostics or resource metrics.

### Actions and outcomes

Configure a rule's `actions`, `action_label` and `metric` together. Use `consequences` and `consequence_note` to describe candidate mechanisms. The engine matches these phrases literally. The initial rules cover storage, pool pressure, memory, DNS and connectivity.

A start message only records response work. Eligible completed actions need an active incident. For a measured effect, compare consecutive readings of the same resource in the same service across one matching action. Missing or ambiguous brackets leave the effect unverified. An adverse change or unchanged reading stays visible. Cleanup sizes recognize decimal and binary units. After a decrease, the engine records a rebound when the resource crosses an explicit threshold again or reaches its prior value within the forward window. A later pool reset cannot explain an earlier disk change.

The code tracks measurement scope by service. Multiple filesystems, processes or database pools on a single service can share a scope. Split such inputs before drawing conclusions. The measurements alone cannot establish which process consumed the storage.

### Ranking

| Contribution | Points |
| --- | ---: |
| Dictionary specificity | 1 to 10 |
| At least one matching error | +2 |
| Each additional matching event | +1, capped at +3 |
| Each distinct nearby supporting or diagnostic phrase | +1, capped at +2 |
| A qualifying recovery signal after the last matching event | −6 |

A score orders candidates within this report. It is not a probability. Ties favor greater specificity, then the later match, then the rule ID. The dashboard ranks up to three candidates. Every matching rule retains its own episode history. With no eligible rule, the finding has unknown category and severity. Its line is shown as context.

### Severity and recovery

A matching FATAL or CRITICAL event produces critical severity. Repeated matching errors or a single error from a high-impact rule produce high severity. A single other matching error produces medium, and warnings alone produce low. Unrelated errors have no effect. These levels are triage heuristics. Confirm actual user impact separately.

A context link spans at most 30 event positions and, when both timestamps are comparable, five minutes in forward order. A rule-specific recovery phrase must occur on a subsequent INFO line. An immediately following successful retry can also reduce the score when only one rule last matched the preceding event. Severity describes the observed failure even if it later recovered.

The timeline can include a prior deployment, a nearby HTTP failure, a pool reset and a subsequent 2xx on the same method and path as a prior 5xx. Those entries document sequence and do not by themselves lower the score. Correlation uses file order and proximity. A log containing multiple services, requests or independent outages can still combine unrelated events. Prefer a narrow incident window.

## Extend the dictionary

Browse the current configuration with **Knowledge base**. To change it, edit the server-side TOML, bump the version within major version 4 and restart. The browser is read-only. Each rule has a stable lowercase identifier.

```toml
[rules.queue]
category = "capacity"
title = "Worker queue saturated"
weight = 8
terms = ["queue full", "backlog limit reached"]
exclude = ["queue full test"]
support = ["oldest job age"]
recovery = ["queue drained"]
observation = "A queue rejected work at its capacity limit."
check = "Compare arrival and completion rates with worker availability."
missing = "Queue depth, oldest job age and worker counts"
```

The example is an optional extension. Use existing categories to keep the flat inference contract compatible. Terms are literal, case-insensitive and bounded by word boundaries. Regex special characters have no special meaning. Supply `requires` for a list of additional terms where one must be present in the same clause. `suffixes` matches endings such as Exception in NullPointerException.

Optional `primary` terms must belong to `terms`. They can customize `primary_title` and `primary_summary`, a noun phrase used to count explicit reports. A paired `diagnostic` list and `diagnostic_note` adds a tentative explanation when a nearby clue matches. Set `high_impact = true` only when a single matching error warrants high severity. New ranking algorithms or timeline event types require code changes.

Check both recognition and restraint before releasing a rule.

```sh
uv run pytest -q tests/test_engine.py tests/test_api.py
uv run python -m evaluations.run
```

Existing snapshots preserve their original results. Re-submit a sanitized original log to analyze it with the current dictionary. The engine cannot guarantee complete masking or infer a definitive root cause from keyword matches.

## Measurements and trends

[Telemetry parsing](../app/telemetry.py) reads known values on each event. It accepts labelled percentages for CPU, memory, disk, pool usage and error rate. It also recognizes active and unreleased connections, pool size, queue depth, HikariCP pool statistics, and memory or disk usage with a same-line binary limit. For example, `memory used=512MiB limit=1GiB` yields 50%. Missing units and impossible ratios are skipped. Unreleased percentage uses the latest valid nonzero pool size for the same service, and records the source line. Separate pools sharing one service tag can be confused.

Durations use milliseconds. Request latency, p95, p99, SQL query, connection acquisition and timeout measurements have separate series. The text parser accepts labelled seconds, milliseconds and microseconds. Flat numeric JSON fields such as `cpu_pct`, `queue_depth`, `duration_ms` and `p99_ms` work alongside message text. Text takes precedence for duplicate metrics. A threshold breach requires a single explicit compatible limit on the same line, one eligible metric and a value strictly above that limit.

Series follow input order. Service is the main scope. HTTP latency and percentile series also use the method and query-free path. A single reading has insufficient history. Equal readings are steady. A positive interior peak at least three times each neighbour is a spike. Otherwise a nondecreasing series rises, a nonincreasing one falls, and other sequences are variable. The longest strictly increasing run of three or more readings is retained even after a recovery. These rules describe changes without assuming a baseline, sample interval or cause. V4 also records rising, falling and steady runs. Consecutive runs share a turning point. A rate uses the net change divided by positive elapsed seconds, with percentages expressed as percentage points. Missing or reversed clocks suppress rates. The peak multiple uses the first reading as baseline and is unavailable for a zero baseline. Repeats group normalized warnings and failures within the same service, operation, route and HTTP status.

## Lifecycle and observed impact

[Incident reconstruction](../app/incident.py) uses the complete event list. It tracks each service separately using Compose names, explicit service tags or flat JSON fields. Untagged events share one scope. Explicit jobs and operations are supported, alongside a short vocabulary for common activities such as payment processing and transaction rollback.

| Stage | Evidence |
| --- | --- |
| Onset | First eligible warning, threshold breach or failure |
| Escalation | Second warning or breach before a failure |
| Failure | HTTP 5xx or an eligible error outside a parsed HTTP response |
| Mitigation | A nearby corrective action such as a recorded reset or completed rollback |
| Recovery | A matching 2xx or a qualifying recovery for any matched rule |

A missing stage stays absent. Deployment timing is context. A reset alone cannot verify recovery. Each endpoint episode starts with a 5xx. A subsequent 2xx must match service, method and exact path. Another 5xx after a recovery creates a new episode. Client errors are counted separately. A successful health probe on another route cannot close the failed request. Mixed outcomes produce partial recovery. Both the dashboard and JSON expose each episode. The service filter applies to lifecycle events only.

The lifecycle uses a forward window of five minutes from both the first and last failures for a 2xx. For a stream without timestamps it uses up to 30 physical lines and leaves the duration unknown. A missing clock on one side of a timed pair or an invalid clock cannot establish recovery. Reversed or incompatible clocks cannot produce a duration. Common access logs with a dated offset are supported. The evidence ranking above also imposes its own 30-event bound. If an explicit resource failure remains unresolved, a route success alone can leave the service in partial recovery. A nearby decrease across the resource failure, within any threshold on the final reading, can corroborate a matching route success. A first success measures the observed interval only. Logs may omit requests, duplicate retries or mix independent failures, so counts cannot establish unique users, actual downtime or sustained recovery.
