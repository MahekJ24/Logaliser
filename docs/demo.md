# Present Logaliser in two minutes

A customer sees checkout fail. Three services report errors and the mailer starts failing at almost the same time. Which events belong together, and did the fix last?

## Prepare before the call

Use a checkout containing `app/demo.py` with Python 3.12 or 3.13 and uv. Install the locked dependencies while online. Rehearse once, stop with Ctrl+C, then restart the demo before sharing your browser tab.

```sh
uv sync --locked
uv run --offline --locked python -m app.demo
```

Open [the incident monitor](http://127.0.0.1:8010/incidents). Look for **Offline demo**, **Step 1 of 4** and a ledger incident. A 1280×800 or larger browser window works well. Share only that window. The demo uses [17 synthetic records](../app/replay.py), a temporary database and the normal file collector. Each click supplies the next batch. You control the timing. No server, gateway, model or credentials are needed.

## Live script

| Time | Action | Suggested narration |
| --- | --- | --- |
| 0:00 | Point to **Storage capacity exhausted** and the short ID. | “Imagine a customer calls about a checkout failure. I want to find the first useful clue and see which requests it affected.” |
| 0:12 | Choose **Latest report**. Under **Investigation**, click **L4**. | “Disk use rose from 71% to 100%. This database write failed because the device ran out of space. The next check is whether we hit a storage or quota limit.” |
| 0:32 | Click **← Demo**, **Start investigation**, then **Trace checkout**. | “A second batch arrived. The orders service failed two seconds after the ledger. One second later, the edge service returned 503. We have a shared trace and each caller names the dependency that failed.” |
| 0:55 | Click **edge** in the path. Point to highlighted L3 and the separate mailer on L1. | “Here is the customer's failed POST. The mailer had a DNS error in the same second range. It belongs to another trace, so it gets its own incident.” |
| 1:15 | Return with **← Demo**, then choose **Send recovery**. | “The ledger reports restored space. The monitor marks this as recovering. A successful checkout is encouraging, but I still want to verify service health.” |
| 1:32 | For this exercise, assume the on-call engineer verified health. Choose **Resolve** and confirm. | “A person makes the decision to close this incident. The unrelated mailer issue stays open.” |
| 1:45 | Choose **Repeat failure**. Point to the same ID, one recurrence and the activity history. | “The fix didn’t last. The same incident reopened. We can see four batches, two direct failures and four linked failures. The earlier recovery and decision to close it are still visible.” |

End with “Logaliser gives the person on call a short list of things to verify, with a link back to every log line behind the conclusion.”

## Audience questions

- **Is this an LLM answer?** This replay uses deterministic, local rules. In the standard application a user can optionally send selected evidence to a configured LLM gateway for comparison. The collector always runs offline analysis.
- **Where would logs come from?** The [collector](server-integration.md) follows an append-only file locally or through read-only SFTP. Here a button simulates each delivery. A deployed collector runs on a schedule.
- **Is the chain proof of the root cause?** No. It is a supported sequence. Check the traces, storage metrics and application behavior. The storage error alone cannot explain why disk use grew.
- **What if a log is damaged?** Invalid rows can be excluded and flagged. An unusable batch blocks the source until repaired. A quiet period or missing data cannot close an incident.

## Reset and fallback

**Replay from start** resets the synthetic source and its reports. For a clean restart at any step, stop the demo and start it again. Reloading the page keeps the current step. If the port is busy, append `--port 8011` and open [port 8011](http://127.0.0.1:8011/incidents). If another tab advanced the exercise, click **Refresh**. To demonstrate standalone analysis separately, choose **Investigations → New investigation → Trace checkout**. A manual investigation stays out of the monitor.

The demo binds to loopback. Leave it there and screen-share. The temporary database is removed on a clean shutdown. Use synthetic data only.
