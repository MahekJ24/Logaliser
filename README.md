# Logaliser

Logaliser is a self-hosted workbench for investigating application failures. Paste a log excerpt, inspect recurring errors and follow a hypothesis back to the lines that support it. Run the same evidence through a local model, an LLM gateway or a hosted model to compare their findings side by side.

**Offline investigation engine v3.1** scans every parsed event against a [versioned knowledge base](app/knowledge.toml). It ranks up to three explanations and shows evidence, severity and recovery context for the leading match. It runs entirely on the local machine.

![Logaliser showing a synthetic checkout outage with pool exhaustion, evidence links and an incident timeline](docs/dashboard.png)

## Try it in two minutes

Use Python 3.12 or 3.13 and [uv](https://docs.astral.sh/uv/). Run these commands from the checkout containing `pyproject.toml`.

```sh
uv sync --locked
uv run uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

Open [localhost:8000](http://localhost:8000). The sample works offline after installation. No API key, external database or model download is required.

1. Open **New investigation**, click **Use sample** and select **Offline rules**.
2. Preview the sampled data. Logaliser selects ten events from the [18-line checkout incident](examples/checkout.txt).
3. Run the investigation. The input contains six errors and four warnings. Click **L13** to inspect the exhausted connection pool and **L6** to see the earlier capacity warning.
4. Open **Why this result?** to inspect the matched phrase and points. Select **Knowledge base** and search for a phrase such as `quota` to explore the current rules.
5. Open **Measurements and trends**. Expand the order latency readings to follow the climb from 83 ms to 5,028 ms. The lifecycle shows the first successful order 61 seconds after the first 503.
6. Search for `exhausted` to find all three occurrences. Reopen the report from **History**, export JSON or delete it.

The warning and subsequent failures suggest a useful next check. They cannot establish whether the deployment, traffic or a leak caused the problem.

![The sample report shows each incident phase, order failures and response-time measurements](docs/insights.png)

### Docker demo

```sh
docker compose up --build
```

The included Compose service exposes the same loopback URL, uses a named SQLite volume and runs the offline route. `docker compose down` preserves history. The container does not receive the host's `.env`. Use the Python launch above for a gateway or Ollama running on the host.

## Connect a model

Copy `.env.example` to `.env` if you do not already have one. Uncomment the desired settings, enter your own values and restart. Keep credentials on the server.

| Route | Server settings | Purpose |
| --- | --- | --- |
| Offline rules | None | Full-input analysis with weighted rules, no LLM |
| LLM Gateway | `GATEWAY_API_KEY` and `GATEWAY_MODEL` | Authenticated structured requests and traceable request IDs |
| Ollama | `OLLAMA_MODEL` | Direct inference with a trusted local daemon |
| Gemini | `GEMINI_MODEL` and `GEMINI_API_KEY` | Direct hosted structured generation |
| OpenAI | `OPENAI_MODEL` and `OPENAI_API_KEY` | Direct hosted chat completions |

Choose up to three routes per investigation. The UI preselects the gateway when configured. Each route receives the same sample. Compare the finding, evidence, latency, reported tokens and optional estimated costs. Failed routes retain an error alongside the successful results.

**Privacy defaults.** Hosted processing and gateway fallback each require an explicit choice. Remove sensitive data before submission. Masking is best effort. The app stores parsed events locally in plaintext and has no login. Keep it on a trusted single-user machine.

## Documentation

- [Offline engine v3](docs/offline-engine.md) explains scoring, the incident timeline and how to extend the dictionary.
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
uv run python -m evaluations.compare --strict
uv run python -m evaluations.compare --cases evaluations/extra.json --strict
```

The offline checks require no credentials. CI checks 50 classification fixtures and compares 100 synthetic incidents against [labelled results](docs/evaluation.md). Evaluate real model quality separately with independently labelled incidents.
