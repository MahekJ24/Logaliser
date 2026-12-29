"""Inference adapters. No retries, redirects, implicit providers or client-supplied URLs."""

import asyncio
import json
import os
import re
from dataclasses import dataclass, field
from time import perf_counter
from typing import Literal, get_args

import httpx
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, model_validator

from .analysis import Analysis, analyze
from .findings import SYSTEM, Finding, baseline, prompt, schema

Route = Literal["mock", "gateway", "ollama", "gemini", "openai"]
HOSTED = {"gemini", "openai"}


class Investigation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    logs: str = Field(min_length=1)
    routes: list[Route] = Field(
        default_factory=lambda: ["mock"], min_length=1, max_length=3
    )
    allow_hosted: bool = False
    allow_fallback: bool = False
    extended_evidence: bool = False
    strict_input: bool = False

    @model_validator(mode="after")
    def permissions(self):
        if len(set(self.routes)) != len(self.routes):
            raise ValueError("Choose distinct providers")
        if HOSTED.intersection(self.routes) and not self.allow_hosted:
            raise ValueError("Hosted inference requires consent")
        if self.allow_fallback and "gateway" not in self.routes:
            raise ValueError("Only the gateway handles fallback")
        return self


@dataclass(frozen=True)
class Adapter:
    model: str
    url: str = ""
    key: str = field(default="", repr=False)
    input_rate: float | None = None
    output_rate: float | None = None


def configured() -> dict[str, Adapter]:
    options = {"mock": Adapter("Offline rules")}
    for route in get_args(Route):
        if route == "mock":
            continue
        prefix = route.upper()
        model = os.getenv(prefix + "_MODEL", "demo" if route == "gateway" else "")
        key = os.getenv(prefix + "_API_KEY", "")
        if not model or (route != "ollama" and not key):
            continue
        if len(model) > 256 or not re.fullmatch(
            r"[a-zA-Z0-9_][a-zA-Z0-9_.:-]*(/[a-zA-Z0-9_][a-zA-Z0-9_.:-]*)?", model
        ):
            raise ValueError(f"Invalid {prefix}_MODEL")
        if route == "ollama" and re.search(r"cloud|/", model, re.I):
            raise ValueError("Configure a locally installed Ollama tag")
        port = int(os.getenv("GATEWAY_PORT", "3000"))
        if not 1 <= port <= 65535:
            raise ValueError("Invalid GATEWAY_PORT")
        urls = {
            "gateway": f"http://127.0.0.1:{port}/v1/chat/completions",
            "ollama": "http://127.0.0.1:11434/api/chat",
            "gemini": f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            "openai": "https://api.openai.com/v1/chat/completions",
        }
        rates = []
        for direction in ("INPUT", "OUTPUT"):
            raw = os.getenv(f"{prefix}_{direction}_USD_PER_MILLION")
            if raw and not 0 <= float(raw) < 1e9:
                raise ValueError("Invalid token rate")
            rates.append(float(raw) if raw else None)
        options[route] = Adapter(model, urls[route], key, *rates)
    return options


class Result(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    route: Route
    model: str = Field(max_length=256, pattern=r"^[\w./: -]+$")
    provider: str | None = Field(default=None, max_length=64, pattern=r"^[\w.-]+$")
    request_id: str | None = Field(default=None, max_length=128, pattern=r"^[\w.:-]+$")
    latency_ms: int = 0
    input_tokens: NonNegativeInt | None = Field(default=None, le=10**12)
    output_tokens: NonNegativeInt | None = Field(default=None, le=10**12)
    estimated_usd: float | None = None
    finding: Finding | None = None
    error: str | None = None


class Origin(BaseModel):
    name: str
    start_byte: int
    end_byte: int
    rotated: bool = False


class Report(BaseModel):
    origin: Origin | None = None
    analysis: Analysis
    results: list[Result]
    allow_hosted: bool
    allow_fallback: bool


def payload(
    route: Route, adapter: Adapter, job: Investigation, analysis: Analysis
) -> tuple[dict, dict]:
    definition = schema(analysis.evidence)
    content = prompt(analysis)
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": content},
    ]
    body = {"model": adapter.model, "messages": messages, "stream": False}
    if route == "ollama":
        return {}, {
            **body,
            "format": definition,
            "options": {"temperature": 0, "num_predict": 512},
        }
    if route == "gemini":
        return {"x-goog-api-key": adapter.key}, {
            "systemInstruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": content}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": definition,
                "maxOutputTokens": 1024,
            },
        }
    body["response_format"] = {
        "type": "json_schema",
        "json_schema": {"name": "incident", "strict": True, "schema": definition},
    }
    if route == "gateway":
        routing = {"allow_fallback": job.allow_fallback}
        if not job.allow_hosted:
            routing.update(
                privacy_policy="local_only", allowed_providers=["mock", "ollama"]
            )
        body.update(routing=routing, max_tokens=512, temperature=0)
    else:
        body.update(max_completion_tokens=1024, store=False)
    return {"Authorization": f"Bearer {adapter.key}"}, body


def decode(
    route: Route,
    adapter: Adapter,
    job: Investigation,
    analysis: Analysis,
    data: dict,
    request_id: str | None,
) -> Result:
    details = {
        "route": route,
        "model": adapter.model,
        "request_id": request_id,
        "provider": route,
    }
    if route == "gemini":
        content = data["candidates"][0]["content"]["parts"][0]["text"]
        usage = data.get("usageMetadata") or {}
        inputs, outputs = (
            usage.get("promptTokenCount"),
            usage.get("candidatesTokenCount"),
        )
    elif route == "ollama":
        content = data["message"]["content"]
        inputs, outputs = data.get("prompt_eval_count"), data.get("eval_count")
    else:
        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage") or {}
        inputs, outputs = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if route == "gateway":
            meta = data["gateway"]
            if not job.allow_hosted and meta["provider"] not in ("ollama", "mock"):
                raise ValueError("Unexpected upstream")
            if request_id and request_id != meta["request_id"]:
                raise ValueError("Mismatched request ID")
            details.update(
                model=data["model"],
                provider=meta["provider"],
                request_id=meta["request_id"],
            )
    finding = Finding.model_validate_json(content)
    finding.verify(analysis.evidence)
    result = Result(
        **details, input_tokens=inputs, output_tokens=outputs, finding=finding
    )
    if None not in (inputs, outputs, adapter.input_rate, adapter.output_rate) and (
        route != "gateway" or (not job.allow_fallback and adapter.model != "auto")
    ):
        result.estimated_usd = (
            inputs * adapter.input_rate + outputs * adapter.output_rate
        ) / 1_000_000
    return result


async def infer(
    route: Route,
    adapter: Adapter,
    job: Investigation,
    analysis: Analysis,
    client: httpx.AsyncClient,
) -> Result:
    start = perf_counter()
    result = Result(route=route, model=adapter.model)
    try:
        if route == "mock":
            result.finding = baseline(analysis)
        else:
            headers, body = payload(route, adapter, job, analysis)
            async with asyncio.timeout(100):
                async with client.stream(
                    "POST", adapter.url, headers=headers, json=body
                ) as response:
                    rid = response.headers.get("x-request-id", "")
                    if re.fullmatch(r"[\w.:-]{1,128}", rid):
                        result.request_id = rid
                    response.raise_for_status()
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(raw) + len(chunk) > 65536:
                            raise ValueError("Large response")
                        raw.extend(chunk)
            result = decode(
                route, adapter, job, analysis, json.loads(raw), result.request_id
            )
    except (TimeoutError, httpx.TimeoutException):
        result.error = "Provider timed out. Check request history before retrying."
    except httpx.HTTPStatusError as exc:
        result.error = f"Provider returned HTTP {exc.response.status_code}. Check access, limits and model settings."
    except httpx.HTTPError:
        result.error = "Provider unavailable. Check the configured service."
    except (
        KeyError,
        IndexError,
        ValueError,
        TypeError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        result.error = "Invalid provider response or unsupported evidence reference."
    result.latency_ms = round((perf_counter() - start) * 1000)
    return result


async def investigate(
    job: Investigation, options: dict[str, Adapter], transport=None
) -> Report:
    if any(route not in options for route in job.routes):
        raise ValueError("Configure every selected route before running")
    analysis = analyze(
        job.logs, extended_evidence=job.extended_evidence, strict_input=job.strict_input
    )
    async with httpx.AsyncClient(
        transport=transport, trust_env=False, follow_redirects=False, timeout=95
    ) as client:
        results = await asyncio.gather(
            *(
                infer(route, options[route], job, analysis, client)
                for route in job.routes
            )
        )
    return Report(
        analysis=analysis,
        results=results,
        allow_hosted=job.allow_hosted,
        allow_fallback=job.allow_fallback,
    )
