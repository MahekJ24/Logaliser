"""Drive a new, isolated Docker lab through the browser API. Standard library only."""

import json
from urllib.request import Request, urlopen


def check():
    root = "http://127.0.0.1:8021/api"
    with urlopen(root + "/lab", timeout=5) as reply:
        board = json.load(reply)
    if board["results"] or board["running"] or board["error"]:
        raise SystemExit("Expected a fresh lab session.")
    for index, step in enumerate(board["plan"], 1):
        req = Request(root + "/next", method="POST", headers={"X-Lab-Step": str(index)})
        with urlopen(req, timeout=60) as reply:
            board = json.load(reply)
        if board["error"]:
            raise SystemExit(board["error"])
        result = board["results"][-1]
        failures = [name for name, value in result["checks"].items() if not value]
        print(
            f"{index:02} {step['title']} | expected {step['code']} {step['expected']} | actual {result['code']} {result['actual']} | {failures or 'PASS'}",
            flush=True,
        )
        if failures:
            print(json.dumps(result, indent=2))
    if len(board["results"]) != 10 or not all(r["passed"] for r in board["results"]):
        raise SystemExit("Live incident evaluation failed.")
    print("All ten end-to-end checks passed.")


if __name__ == "__main__":
    check()
