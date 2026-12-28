"""Score fixed expectations against POST /api/reports using temporary storage."""

import argparse
import json
import os
import tempfile
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.main import create_app
from app.providers import Adapter

CASES = json.loads(
    Path(__file__).with_name("incidents.json").read_text(encoding="utf-8")
)
SECTIONS = {
    "values": "Measurements",
    "breaches": "Measurements",
    "trend": "Trends",
    "repeats": "Trends",
    "state": "Lifecycle",
    "phases": "Lifecycle",
    "deploy_gap_s": "Lifecycle",
    "services": "Impact",
    "operations": "Impact",
    "degraded": "Impact",
    "severity": "Diagnosis",
    "evidence": "Diagnosis",
    "client_errors": "Impact",
    "impact": "Impact",
    "category": "Diagnosis",
}


def observed(report, expected):
    result = report["results"][0]
    assert result["route"] == "mock" and result["error"] is None
    details = report["analysis"]["insights"]
    series = {
        "|".join(filter(None, [s["scope"], s["name"]])): s for s in details["series"]
    }
    impact = details["impact"]
    affected = []
    gaps = []
    for r in impact["endpoints"]:
        if r["episodes"]:
            ep = r["episodes"][-1]
            affected.append(
                [
                    "|".join(filter(None, [r["service"], r["route"]])),
                    r["failures"],
                    "observed" if ep["recovery"] else "open",
                    ep["seconds"],
                ]
            )
            gaps.extend(
                e["deploy_gap_s"]
                for e in r["episodes"]
                if e["deploy_gap_s"] is not None
            )
    phases = {}
    for item in details["phases"]:
        phases.setdefault(item["stage"], item["id"])
    actual = {
        "values": {
            name: [round(p["value"], 2) for p in series.get(name, {}).get("points", [])]
            for name in expected.get("values", {})
        },
        "trend": {
            name: series.get(name, {}).get("trend")
            for name in expected.get("trend", {})
        },
        "state": details["state"],
        "category": result["finding"]["category"],
        "phases": {phase: phases.get(phase) for phase in expected.get("phases", {})},
        "deploy_gap_s": min(gaps, default=None),
        "impact": sorted(affected),
        "services": impact["affected_services"],
        "operations": impact["operations"],
        "degraded": impact["degraded_operations"],
        "severity": result["finding"]["severity"],
        "evidence": [result["finding"][key] for key in ("evidence_id", "related_id")],
        "client_errors": impact["client_errors"],
        "breaches": sorted(
            {id for s in series.values() for id in s["breaches"]},
            key=lambda x: int(x[1:]),
        ),
        "repeats": max((r["count"] for r in details["repeats"]), default=0),
    }
    return {field: actual[field] for field in expected}


def compare(cases=CASES):
    rows = []
    with (
        tempfile.TemporaryDirectory() as directory,
        patch.dict(os.environ, {"LOGALISER_DB": str(Path(directory) / "test.db")}),
        patch("app.main.load_dotenv", return_value=False),
        patch("app.main.configured", return_value={"mock": Adapter("Offline rules")}),
        patch(
            "httpx.AsyncClient.send",
            side_effect=AssertionError("Unexpected external call"),
        ) as outbound,
        TestClient(create_app()) as client,
    ):
        for case in cases:
            expected = case["expected"]
            response = client.post(
                "/api/reports", json={"logs": case["logs"], "routes": ["mock"]}
            )
            assert response.status_code == 201, case["id"]
            saved = response.json()
            report = saved["report"]
            assert client.get("/api/reports/" + saved["id"]).json() == report
            actual = observed(report, expected)
            diff = [key for key in expected if expected[key] != actual[key]]
            rows.append(
                {**case, "actual": actual, "differences": diff, "report": report}
            )
        assert outbound.call_count == 0
    totals = Counter()
    matched = Counter()
    for row in rows:
        for section in {SECTIONS[k] for k in row["expected"]}:
            totals[section] += 1
            if not any(SECTIONS[k] == section for k in row["differences"]):
                matched[section] += 1
    return {
        "matches": sum(not row["differences"] for row in rows),
        "total": len(rows),
        "scores": {k: [matched[k], totals[k]] for k in sorted(totals)},
        "rows": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cases", type=Path, help="Use a different labelled JSON suite"
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    result = compare(
        json.loads(args.cases.read_text(encoding="utf-8")) if args.cases else CASES
    )
    if args.output:
        args.output.write_text(
            json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    print("Exact cases", result["matches"], "/", result["total"])
    print(result["scores"])
    for row in result["rows"]:
        for field in row["differences"]:
            print(
                row["id"],
                row["title"],
                field,
                "expected",
                row["expected"][field],
                "observed",
                row["actual"][field],
            )
    if args.strict and result["matches"] < result["total"]:
        raise SystemExit(1)
