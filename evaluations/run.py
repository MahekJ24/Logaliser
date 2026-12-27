"""Score a local-only route against synthetic smoke cases without storing reports."""

import argparse
import asyncio
import json
import statistics
from pathlib import Path

from dotenv import load_dotenv

from app.providers import Adapter, Investigation, configured, investigate

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
CASES = json.loads(Path(__file__).with_name("cases.json").read_text())


async def score(route: str, limit: int) -> dict:
    if route == "mock":
        options = {"mock": Adapter("Offline rules")}
    else:
        load_dotenv(ENV_FILE)
        options = configured()
    if route not in options:
        raise SystemExit("Configure the requested route first")
    correct = valid = 0
    latencies = []
    failures = []
    for i, (category, logs) in enumerate(CASES[:limit], 1):
        report = await investigate(Investigation(logs=logs, routes=[route]), options)
        result = report.results[0]
        latencies.append(result.latency_ms)
        if result.finding:
            result.finding.verify(report.analysis.evidence)
            valid += 1
            if result.finding.category == category:
                correct += 1
                continue
        failures.append(
            {
                "case": i,
                "expected": category,
                "actual": result.finding.category if result.finding else None,
                "error": result.error,
                "request_id": result.request_id,
            }
        )
    return {
        "route": route,
        "requested_model": options[route].model,
        "cases": limit,
        "valid": valid,
        "accuracy": correct / limit,
        "median_ms": statistics.median(latencies),
        "failures": failures,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--route", choices=["mock", "gateway", "ollama"], default="mock"
    )
    parser.add_argument("--limit", type=int, default=len(CASES))
    args = parser.parse_args()
    if not 1 <= args.limit <= len(CASES):
        parser.error("Limit must be within the size of the dataset")
    data = asyncio.run(score(args.route, args.limit))
    print(json.dumps(data, indent=2))
    if data["valid"] != args.limit or data["accuracy"] < 0.85:
        raise SystemExit(1)
