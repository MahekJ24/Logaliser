# Provider setup

## First request through LLM Gateway

This adapter targets the [MahekJ24/LLM-Gateway request contract](https://github.com/MahekJ24/LLM-Gateway/blob/9d97acd90aba2016e286756905163532bf442da7/src/llm_gateway/contracts.py) on the phase-6-7-logs line of development. It expects gateway metadata as well as the chat completion envelope. A generic OpenAI endpoint cannot supply this contract.

1. Start the gateway separately and check `http://127.0.0.1:3000/health/ready`. Run Logaliser on the host alongside it.
2. Create a dedicated gateway application with a local-only policy. Grant its inference key access to the structured mock model `mock/echo` or alias `demo`. [Gateway key guide](https://github.com/MahekJ24/LLM-Gateway/blob/9d97acd90aba2016e286756905163532bf442da7/docs/phases/phase-6.4.md).
3. Set the following in Logaliser's ignored `.env`, replacing the placeholder privately. Restart the server.

```dotenv
GATEWAY_API_KEY=replace-with-application-key
GATEWAY_MODEL=demo
GATEWAY_PORT=3000
```

4. Run the checkout sample with **LLM Gateway** and **Offline rules** selected. Leave both permissions unchecked. The gateway mock should return a schema check and a request ID. Match that ID in the gateway's request history. The separate offline card interprets the synthetic log using local rules.
5. For an actual model, change `GATEWAY_MODEL` to an authorized structured Ollama alias, restart and repeat. Check the model's context limit. The gateway conservatively budgets message bytes, schema bytes and 512 output tokens. The checkout example needs about 2,700 units in the referenced contract. Longer events require more room.

### What crosses the boundary

Logaliser sends one bearer-authenticated POST to `/v1/chat/completions` for the gateway route. The system message describes the task. The user message contains JSON events from the preview. Extended evidence is opt-in. It includes up to sixteen excerpts with local role labels and tentative links between sampled IDs. The default remains ten excerpts. Review the new preview before enabling hosted access. Output is a strict, flat JSON object. The two evidence fields are enums of the sampled IDs. A model may repeat an ID when only one line supports the finding.

Default routing fields are shown below.

```json
{
  "routing": {
    "privacy_policy": "local_only",
    "allowed_providers": ["mock", "ollama"],
    "allow_fallback": false
  }
}
```

- Fallback consent changes only `allow_fallback`. With hosted consent off, the local-only restrictions remain in force.
- Hosted consent removes the request's local-only restrictions. The gateway still enforces the application and key policies. Use a restricted key if only particular providers may receive data.
- A gateway outage never triggers a direct provider call. Selecting a second route explicitly starts a separate request even if the first succeeds.
- No automatic retries. Inspect request history before resubmitting a timed-out or failed request. A provider may have already processed it.

## Direct models

**Ollama.** Start a trusted local daemon on `127.0.0.1:11434` with cloud inference disabled, for example `OLLAMA_NO_CLOUD=1 ollama serve`. Set `OLLAMA_MODEL` to an already installed local tag supporting JSON schema. Logaliser rejects names containing `cloud` or a slash. A local URL cannot verify where the daemon executes the model.

**Gemini.** Configure a model ID without the `models/` prefix and a server-side key. The adapter calls `generateContent` with a JSON response schema.

**OpenAI.** Set a Chat Completions model that supports strict structured output and `max_completion_tokens`. The adapter sends `store=false`. Provider data policies still apply.

The form requires hosted consent for Gemini and OpenAI. Review the sample before granting consent. Each selected route may incur charges. Model selection is server-side, one model per route. No credentials or custom provider URLs are accepted from browser requests.

### Pricing and timing

Set both `<ROUTE>_INPUT_USD_PER_MILLION` and `<ROUTE>_OUTPUT_USD_PER_MILLION` using the uppercase route name. Estimate = (input tokens × input rate + output tokens × output rate) / 1,000,000. Missing counts or rates give an unavailable estimate. Gateway auto routing and enabled fallback suppress the estimate because prices may differ. The estimate excludes unreported reasoning, cache adjustments, retries and taxes. Latency is elapsed client time for the route.

### Troubleshooting

| Symptom | Check |
| --- | --- |
| Route disabled | Verify both model and credentials as applicable, then restart. Shell environment values take precedence over .env |
| 400 | Confirm the model supports the schema and has enough context |
| 401 or 403 | Verify key expiry, inference scope, allowed model and privacy policy |
| 429 | Inspect throttling, budgets and quota before sending more requests |
| 5xx or timeout | Use the request ID when present to check upstream status and accounting |
| Invalid response | Check provider format, output length, evidence IDs and gateway metadata |
