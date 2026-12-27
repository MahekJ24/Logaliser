import asyncio

from evaluations.run import CASES, score


def test_offline_gate():
    assert len({log for _, log in CASES}) == len(CASES) >= 50
    result = asyncio.run(score("mock", len(CASES)))
    assert result["valid"] == len(CASES)
    assert result["accuracy"] >= 0.85
