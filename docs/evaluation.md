# Evaluation and development

## Offline regression gate

```sh
uv sync --locked
uv run --locked ruff format --check
uv run --locked ruff check
uv run --locked pytest -q --cov=app --cov-fail-under=85
uv run --locked python -m evaluations.run
```

[CI](../.github/workflows/ci.yml) runs these checks and boots the Compose service. An evaluation run fails if any response lacks a valid finding, if any checked evidence ID is absent from the sample or if exact category accuracy falls below 85%. A failing workflow reports a failed check. Repository maintainers control whether that check is required for merging.

The [50 synthetic fixtures](../evaluations/cases.json) cover database, network, capacity, authentication, application and unknown signals. They intentionally exercise the offline rules. They are small smoke cases with known keywords. They do not estimate real-world incident accuracy, severity calibration, semantic grounding or model performance.

## Offline engine v3 regressions

[Engine tests](../tests/test_engine.py) check ranking, specificity, abstention, negation, severity, evidence position, long messages, parsing and directional recovery windows. [API tests](../tests/test_api.py) check masking across the preview, database, saved page and JSON export, as well as the offline HTTP boundary. These tests run as part of the existing pytest job.

To validate a dictionary change, add a positive example, a negative control containing a similar word and a case with a competing category. Check the selected rule and the actual cited line. Keep examples used for tuning separate from independently labelled performance evaluations.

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
