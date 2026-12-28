# HTTP API

Run on a trusted loopback interface. All writes use same-origin browser requests or a local client. POST requests require `Content-Type: application/json`. The live machine-readable schema is at [openapi.json](http://127.0.0.1:8000/openapi.json).

## Preview without saving or invoking a model

```sh
curl -fsS http://127.0.0.1:8000/api/preview \
  -H 'Content-Type: application/json' \
  -d '{"logs":"INFO started\nERROR database unavailable password=example"}'
```

The response is an array of `id`, `level`, `time`, `message` and `count` values. The same event fields go into the model prompt.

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
| allow_hosted | Boolean granting hosted access for this investigation | `false` |
| allow_fallback | Boolean enabling gateway substitution, requires gateway selection | `false` |

To compare against a configured gateway, use `"routes":["mock","gateway"]`. API defaults always stay offline, even when a configured gateway is selected by default in the UI.

A 201 response includes the report `id`, relative page `url` and `report`. Inspect `report.analysis` for ordered events, pattern count, level totals, masked count and sampled IDs. Each entry of `report.results` includes route, model, provider, request ID, latency, input and output tokens, estimated USD, finding and error. Unavailable metadata is null.

**201 means the report was saved.** Check each result's `error` before consuming its finding. A gateway result with `provider` equal to `mock` tests transport and schema only.

## Other endpoints

| Method | Path | Result |
| --- | --- | --- |
| GET | `/health` | Process and SQLite read check |
| GET | `/api/reports?offset=0` | Up to 20 recent summaries |
| GET | `/api/reports/{id}` | Full saved report as JSON |
| GET | `/reports/{id}` | HTML view |
| DELETE | `/api/reports/{id}` | 204 after deleting the local record |

Unknown reports return 404. Cross-origin writes return 403. An oversized request envelope returns 413, an unsupported media type 415 and invalid submissions 422. Log text is bounded to 256 KiB in UTF-8, 2,000 physical lines and 4,096 characters per line. The complete JSON envelope is limited to 525,312 bytes. Files selected in the UI are read locally as text and posted as JSON.

## V3 report additions

Continue to use `"routes":["mock"]` for the offline engine. The name is retained for existing clients. It is separate from gateway mock inference. The primary result is still `report.results[i].finding`. Extra details live in `report.analysis.assessment` for all newly parsed submissions. Treat this field as optional when reading older reports.

| Property | Meaning |
| --- | --- |
| `version` and `scanned` | Dictionary version and count of parsed nonblank events |
| `ranked` | Up to three signals, highest score first. Empty if the engine abstains |
| `ranked[].rule`, `term`, `score`, `points` | Dictionary ID, matching phrase or suffix, ranking score and signed contributions |
| `ranked[].evidence` and `recovery` | Full event IDs and an optional recovery event ID |
| `ranked[].matches`, `errors`, `severity`, `reason` | Matching event count, matching error count, severity and its explanation |
| `ranked[].title`, `category`, `observation`, `check`, `missing` | Rule-specific diagnosis and diagnostic guidance |
| `timeline` | Ordered objects with `id` and `label` for the leading signal |

Use `analysis.events` for the full masked messages behind timeline and secondary signal IDs. `analysis.evidence` lists the bounded IDs eligible for provider responses. `events[].critical` preserves an explicit FATAL or CRITICAL marker after normalization to ERROR. The flat provider schema and consent fields are unchanged.
