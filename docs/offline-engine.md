# Offline investigation engine v3

Choose **Offline rules** in a new investigation. The engine evaluates the sanitized input before a model sample exists. It operates with no external services, embeddings, downloads or training step. The server loads [knowledge.toml](../app/knowledge.toml) at startup using Python's standard TOML reader and a [validated schema](../app/knowledge.py).

## Try a mixed failure

```log
10:02:10 WARN Database check passed
10:02:15 ERROR Database write failed: no space left on device
10:02:17 ERROR POST /orders 503
10:02:28 INFO GET /health 200
10:02:36 INFO POST /orders 201
```

The storage rule recognizes `no space left` and outranks the generic database rule for the same clause. Inspect the write target, free blocks, inodes and quotas. A health check on another path cannot close the order failure. The final line provides evidence that one order request succeeded. That observation alone cannot prove sustained recovery or causation.

## From input to report

1. [Normalize and mask](../app/analysis.py) the bounded input. Preserve original physical IDs and aggregate repeated patterns without dropping their individual occurrences.
2. [Scan and rank](../app/engine.py) each WARN and ERROR message, including normalized FATAL and CRITICAL events. Split clauses at commas, semicolons, newlines, “but” and “however”. Ignore recognized negation, healthy and deprecation phrases. Context can come from informational events. OTHER rows remain visible for manual review.
3. In each clause the most specific rule wins by weight, then matched phrase length and rule ID. Count a rule at most once per event. Multiple clauses can contribute independent signals. Aggregate by rule within the submission.
4. Give priority to designated primary evidence, then matching errors, then more recent lines. Prefer independent diagnostic clues over another copy of the same error. The leading finding cites one or two IDs. Secondary matches are visible in **Why this result?**.
5. Reserve sample space for the strongest evidence and incident timeline, then competing signals and diverse patterns. Restore file order. The sample contains at most ten events with 180 message characters each. For a late primary match in a long line the excerpt shifts to keep the term visible. A provider sees the same event data as the preview. Only the offline engine evaluates entire messages.

### Ranking

| Contribution | Points |
| --- | ---: |
| Dictionary specificity | 1 to 10 |
| At least one matching error | +2 |
| Each additional matching event | +1, capped at +3 |
| Each distinct nearby supporting or diagnostic phrase | +1, capped at +2 |
| A qualifying recovery signal after the last matching event | −6 |

A score orders candidates within this report. It is not a probability. Ties favor greater specificity, then the later match, then the rule ID. The engine keeps up to three candidates. With no eligible rule, the finding has unknown category and severity. Its line is shown as context.

### Severity and recovery

A matching FATAL or CRITICAL event produces critical severity. Repeated matching errors or a single error from a high-impact rule produce high severity. A single other matching error produces medium, and warnings alone produce low. Unrelated errors have no effect. These levels are triage heuristics. Confirm actual user impact separately.

A context link spans at most 30 event positions and, when both timestamps are comparable, five minutes in forward order. A rule-specific recovery phrase must occur on a subsequent INFO line. An immediately following successful retry can also reduce the score when only one rule last matched the preceding event. Severity describes the observed failure even if it later recovered.

The timeline can include a prior deployment, a nearby HTTP failure, a pool reset and a subsequent 2xx on the same method and path as a prior 5xx. Those entries document sequence and do not by themselves lower the score. Correlation uses file order and proximity. A log containing multiple services, requests or independent outages can still combine unrelated events. Prefer a narrow incident window.

## Extend the dictionary

Browse the current configuration with **Knowledge base**. To change it, edit the server-side TOML, bump the version within major version 3 and restart. The browser is read-only. Each rule has a stable lowercase identifier.

```toml
[rules.queue]
category = "capacity"
title = "Worker queue saturated"
weight = 8
terms = ["queue full", "backlog limit reached"]
exclude = ["queue full test"]
support = ["oldest job age"]
recovery = ["queue drained"]
observation = "A queue rejected work at its capacity limit."
check = "Compare arrival and completion rates with worker availability."
missing = "Queue depth, oldest job age and worker counts"
```

The example is an optional extension. Use existing categories to keep the flat inference contract compatible. Terms are literal, case-insensitive and bounded by word boundaries. Regex special characters have no special meaning. Supply `requires` for a list of additional terms where one must be present in the same clause. `suffixes` matches endings such as Exception in NullPointerException.

Optional `primary` terms must belong to `terms`. They can customize `primary_title` and `primary_summary`, a noun phrase used to count explicit reports. A paired `diagnostic` list and `diagnostic_note` adds a tentative explanation when a nearby clue matches. Set `high_impact = true` only when a single matching error warrants high severity. New ranking algorithms or timeline event types require code changes.

Check both recognition and restraint before releasing a rule.

```sh
uv run pytest -q tests/test_engine.py tests/test_api.py
uv run python -m evaluations.run
```

Existing snapshots preserve their original results. Re-submit a sanitized original log to analyze it with the current dictionary. The engine cannot guarantee complete masking or infer a definitive root cause from keyword matches.
