# HTTP API

Run on a trusted loopback interface. All writes use same-origin browser requests or a local client. POST and PATCH requests require `Content-Type: application/json`. The live machine-readable schema is at [openapi.json](http://127.0.0.1:8000/openapi.json).

## Preview without saving or invoking a model

```sh
curl -fsS http://127.0.0.1:8000/api/preview \
  -H 'Content-Type: application/json' \
  -d '{"logs":"INFO started\nERROR database unavailable password=example"}'
```

The response is an array of `id`, `level`, `time`, `message` and `count` values. The same event fields go into the model prompt. Use `/api/preview?details=true` to receive an object with `sample` and `quality`. The provider receives only the sample. Input checks run on both preview and creation.

## Create a report

```sh
curl -fsS http://127.0.0.1:8000/api/reports \
  -H 'Content-Type: application/json' \
  -d '{"logs":"INFO started\nERROR database unavailable","routes":["mock"]}'
```

| Field | Type | Default |
| --- | --- | --- |
| logs | Nonempty string with at least one nonblank line | Required |
| routes | One to three distinct entries from `mock`, `gateway`, `ollama`, `gemini`, `openai` | `["mock"]` |
| strict_input | Reject any detected quality issue before rule evaluation or provider calls | `false` |
| extended_evidence | Include up to 16 events with roles and links instead of the default 10 | `false` |
| allow_hosted | Boolean granting hosted access for this investigation | `false` |
| allow_fallback | Boolean enabling gateway substitution, requires gateway selection | `false` |

To compare against a configured gateway, use `"routes":["mock","gateway"]`. API defaults always stay offline, even when a configured gateway is selected by default in the UI.

A 201 response includes the report `id`, relative page `url` and `report`. Inspect `report.analysis` for ordered events, pattern count, level totals, masked count and sampled IDs. Each entry of `report.results` includes route, model, provider, request ID, latency, input and output tokens, estimated USD, finding and error. Unavailable metadata is null.

**201 means the report was saved.** Check each result's `error` before consuming its finding. A gateway result with `provider` equal to `mock` tests transport and schema only.

### Input quality in v4.1

In new reports, read `report.analysis.quality` for `status` (`clean` or `warning`), physical `lines`, `excluded` row count, `issue_count` and up to 50 `issues`. Each issue includes a physical `line` such as `L3`, a machine-readable `code` and a `message`. Excluded rows retain only a placeholder with `excluded=true` under `OTHER`. The event list and level counts include placeholders. `assessment.scanned`, pattern counts, incident analysis and sampled IDs exclude them. An event flagged with `invalid_time=true` cannot establish recovery. Older snapshots may have no quality data.

Input errors return 422 with `detail` and, for errors raised by the log parser, `code` and optional `quality` with `status=rejected`. Examples include `no_events`, `invalid_encoding`, `too_large` and `strict_input`. Envelope validation is separate. Duplicate JSON properties are rejected. No rejected request creates a report.

## Other endpoints

| Method | Path | Result |
| --- | --- | --- |
| GET | `/api/sources` | Last recorded status for each log source. This endpoint is read-only |
| GET | `/health` | Process and SQLite read check |
| GET | `/ready` | 200 with application version, offline engine version, SQLite schema and mode, or 503 if the required database schema is unavailable |
| GET | `/api/history` | All local summaries, each with `id`, `title` and `created` in UTC |
| PATCH | `/api/reports/{id}` | Send `{"title":"Orders outage"}` to rename the summary. Use 1–100 printable characters and avoid sensitive names |
| POST | `/api/history/delete` | Send `{"ids":["0123456789abcdef0123456789abcdef"]}`. A successful deletion returns 204 |
| GET | `/api/reports?offset=0` | Up to 20 recent summaries |
| GET | `/api/reports/{id}` | Full saved report as JSON |
| GET | `/reports/{id}` | HTML view |
| DELETE | `/api/reports/{id}` | 204 after deleting the local record |

Batch deletion accepts a nonempty list of distinct lowercase report IDs. It deletes only the submitted IDs. The server rolls back the full selection with 409 if any ID has disappeared. Reload history and review the new list. The same request envelope limit applies to large batches. Deletion is permanent in the application and leaves external exports untouched.

Unknown reports return 404. Cross-origin writes return 403. An oversized request envelope returns 413, an unsupported media type 415 and invalid submissions 422. Log text is bounded to 256 KiB in UTF-8, 2,000 physical lines and 4,096 characters per line. The complete JSON envelope is limited to 525,312 bytes. Files selected in the UI are read locally as text and posted as JSON.

## V6 incident monitor

| Method | Resource | Result |
| --- | --- | --- |
| GET | `/incidents` | Local incident monitor |
| GET | `/api/incidents` | `items` ordered by most recent update and `demo` (null in the normal app) |
| GET | `/api/incidents/{id}` | `incident` summary and `activity` in collection order, including human actions |
| POST | `/api/incidents/{id}/status` | Updated summary after a valid transition |
| POST | `/api/demo/advance?step=1` | Only on the disposable demo server. Send the displayed step. Step four resets the exercise |

For a status change, send the revision from the summary in a JSON body.

```json
{"action":"investigate","revision":"<current revision>"}
```

Use `investigate` from open, `resolve` from any active state and `reopen` from resolved. Missing IDs return 404. Invalid inputs return 422. A conflicting state, stale revision or unexpected demo step returns 409. Fetch the latest evidence before trying again.

For an evidence entry, open `/reports/{report}#{line}`. Linked failures also reference `previous_report` and `previous_line`. New impact entries include `basis`, positive `seconds` since the predecessor and `confidence` (`moderate` for trace evidence, `limited` for request-only evidence). Older activity can return null for these fields. Use the report ID and line together because each batch restarts line numbering. Operator actions have a null report and UTC time. Deleting a report also removes its supporting activity and dependent links. There is no public log receiver. See [collector configuration](server-integration.md).

## V5 additions

New snapshots include `analysis.events[].context` with report-local `trace`, `request`, `span` and `parent` labels, the recognized `dependency` name and an `invalid` flag. `analysis.assessment.flows` contains cross-service groups. Each group lists its label, services, line IDs, failed line IDs, observed duration and the longest supported path. `hops` holds source and target line IDs, a positive delay in seconds and a basis of `dependency`, `parent_span` or `both`. The evidence graph exposes these as `possible_propagation`. Extended model previews include only links between selected lines.

The offline report adds the following fields. An older snapshot loads with empty collections. The existing `path` remains the longest supported sequence.

| Field | Meaning |
| --- | --- |
| `analysis.assessment.flows[].groups[]` | One connected set of failures. `origin` is the earliest linked line, `affected_services` lists distinct later services, `tips` lists terminal line IDs and `http_errors` lists linked caller 5xx lines. Walk `hops` backwards from a tip to recover its path. |
| `analysis.assessment.flows[].unlinked` | A mapping from isolated failure line IDs to reasons. The keys exclude every event participating in a supported link. |
| `analysis.assessment.service_relations[]` | One row per ordered `dependency` and `caller` with direct hop count `occurrences`, count of `distinct_ids`, caller 5xx count `http_errors` and the first observed line pair `first`. No cross-report identifiers are exported. |

A report from the collector has an `origin` object with public source name, inclusive `start_byte`, exclusive `end_byte` and a rotation indicator. Other reports default to null. `GET /api/sources` returns the source name, kind, last check in UTC, status, detail, byte offset, cumulative batches, scanned events, detected rotations and last report ID if available. Continuous collectors also provide `interval_seconds` and `overdue`. A stopped collector leaves its last recorded status. Check `overdue` and the UTC timestamp. A one-shot or older checkpoint has no known schedule and returns null for both fields. [Readiness and worker checks](deployment.md#check-the-deployment) are independent. No remote configuration endpoint exists.

## V3 report additions

Continue to use `"routes":["mock"]` for the offline engine. The name is retained for existing clients. It is separate from gateway mock inference. The primary result is still `report.results[i].finding`. Extra details live in `report.analysis.assessment` for all newly parsed submissions. Treat this field as optional when reading older reports.

| Property | Meaning |
| --- | --- |
| `version` and `scanned` | Dictionary version and count of usable events scanned |
| `ranked` | Up to three signals, highest score first. Empty if the engine abstains |
| `ranked[].rule`, `term`, `score`, `points` | Dictionary ID, matching phrase or suffix, ranking score and signed contributions |
| `ranked[].evidence` and `recovery` | Full event IDs and an optional recovery event ID |
| `ranked[].matches`, `errors`, `severity`, `reason` | Matching event count, matching error count, severity and its explanation |
| `ranked[].title`, `category`, `observation`, `check`, `missing` | Rule-specific diagnosis and diagnostic guidance |
| `timeline` | Ordered objects with `id` and `label` for the leading signal |

Use `analysis.events` for the full masked messages behind timeline and secondary signal IDs. `analysis.evidence` lists the bounded IDs eligible for provider responses. `events[].critical` preserves an explicit FATAL or CRITICAL marker after normalization to ERROR. The flat provider schema and consent fields are unchanged.

## V3.1 incident details

New reports include `analysis.insights`. Older snapshots may have a null value or omit the property. The default preview and inference response schema remain compatible. The event log gains `service`, `operation`, `measurements` and an optional `http` object with method, path and numeric status. Line IDs refer to the full event log, including lines outside the inference sample.

| Field under `analysis.insights` | Contents |
| --- | --- |
| `series[]` | A metric name, scope, points in file order, peak reading, trend, optional longest rise and breach IDs. Each point has an event ID, numeric value, optional limit and any pool denominator evidence. |
| `repeats[]` | Service, normalized warning or failure pattern, count, first and last IDs. |
| `phases[]` | Stage, service, event ID and reason. A stage can occur more than once. |
| `state`, `service_states` | Overall outcome and service outcomes. Values are `quiet`, `warning`, `open`, `mitigated`, `partial` or `observed`. The empty service key denotes untagged events. |
| `impact` | Total parsed requests, server and client error counts, affected services, failed operations, operations with warnings and endpoints. |
| `impact.endpoints[]` | Service, route, request count, status histogram, failures, client errors and ordered episodes. |
| `episodes[]` | First and last 5xx IDs, failure count, first qualifying 2xx ID in `recovery`, interval in `seconds`, optional deployment ID and `deploy_gap_s`. Missing times are null. |

For example, `10:01:02 ERROR POST /jobs 503` followed by `10:01:07 INFO POST /jobs 201` yields the following episode.

```json
{"first":"L1","last":"L1","failures":1,"recovery":"L2","seconds":5.0,"deployment":null,"deploy_gap_s":null,"previous_recovery":null,"relapse_after_s":null}
```

Use `analysis.assessment.ranked[].service` and `last_match` to relate a finding to its service and final dictionary hit. See [the engine guide](offline-engine.md) for scope, unit and correlation rules.

## V4 report fields

Pass the same `extended_evidence` value to preview and report creation. It defaults to false. True adds `context.role` and `context.links` to each preview event and raises the limit to 16. No credentials, consent or routing settings are inferred from this option. For example, a matching 2xx can carry the following context.

```json
{"role":"Route recovery","links":[{"source":"L1","kind":"http_recovery","confidence":"observed"}]}
```

Read these properties under `report.analysis`. Older snapshots may omit them.

| Property | Contents |
| --- | --- |
| `assessment.episodes[]` | Rule and service, first and last IDs, matching IDs, optional recovery ID and seconds since a previous recovery |
| `assessment.links[]` | Source and target line IDs, kind, explanation and confidence |
| `assessment.ranked[]` | Adds `confidence` and `confidence_reason`. Ranking points and severity are independent. |
| `assessment.sample_reasons`, `extended_evidence` | ID-to-reason map and the selected sampling mode under assessment |
| `insights.interventions[]` | Action ID, label, service, optional removed amount and bytes, metric, bracket readings, effect and rebound |
| `insights.series[]` | Adds `peak_multiple` and `segments` with start, end, direction, delta, elapsed seconds, rate and boundary IDs |
| `insights.impact.endpoints[].episodes[]` | Adds `previous_recovery` and `relapse_after_s` for repeat failures |

The six original state values remain valid. The phase list can also include `response`, `restoration` and `relapse`. Null timing indicates insufficient or incompatible clocks. See [the interpretation guide](offline-engine.md) for limitations.
