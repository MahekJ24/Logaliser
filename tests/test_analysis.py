import json

import pytest

from app.analysis import MAX_BYTES, analyze, redact
from app.findings import baseline, prompt, schema


def test_parser_and_normalization():
    a = analyze(
        "2026-02-20T09:00:00+05:30 [INFO] hello\n\n[11:04:25] WARNING disk\n"
        + '{"time":"2026-02-21T12:00:00Z","severity":"fatal","msg":"offline"}\n{broken\nplain'
    )
    assert a.levels == {"INFO": 1, "WARN": 1, "ERROR": 1, "OTHER": 2}
    assert a.events[0].time == "2026-02-20T03:30:00Z"
    assert a.events[1].id == "L3"
    assert a.events[2].message == "offline"
    assert a.events[3].excluded and "{broken" not in a.events[3].message
    assert a.events[4].time == ""
    assert analyze("0001-01-01T00:00:00+01:00 INFO hi").events[0].time == ""


@pytest.mark.parametrize(
    "line",
    [
        "abc DEF password=secret123",
        "X-API-Key: secret123",
        "Authorization: Basic secret123",
        "bearer secret123",
        "postgres://u:secret123@db",
        "secret123@mail.com",
        '{"token": "secret123"}',
        "access_token=secret123",
        "Cookie: session=secret123",
    ],
)
def test_masking(line):
    assert "secret123" not in redact(line)
    a = analyze(json.dumps({"message": line}))
    assert "secret123" not in a.model_dump_json()
    assert "secret123" not in prompt(a)
    assert a.masked == 1


def test_grouping_and_sampling():
    a = analyze(
        "\n".join(f"INFO item {chr(i + 65)}" for i in range(12))
        + "\nERROR database unavailable after 100ms\nERROR database unavailable after 150ms"
    )
    assert a.events[-1].count == 2
    assert a.patterns == 13
    assert len(a.evidence) == 10 and "L14" in a.evidence
    f = baseline(a)
    f.verify(a.evidence)
    with pytest.raises(ValueError):
        f.model_copy(update={"missing": "see L11"}).verify(a.evidence)
    assert len(json.loads(prompt(a))) == 10
    definition = schema(a.evidence)
    assert set(definition["required"]) == set(f.model_dump())
    assert definition["properties"]["related_id"]["enum"] == a.evidence


@pytest.mark.parametrize(
    "logs",
    [
        "  \n",
        "x" * 4097,
        "a\n" * 2001,
        "x" * (MAX_BYTES + 1),
        "-----BEGIN OPENSSH PRIVATE KEY-----",
    ],
)
def test_reject(logs):
    with pytest.raises(ValueError):
        analyze(logs)
