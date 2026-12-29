# Connecting Logaliser to a server

Logaliser still runs as a single-user local application. A separate collector is optional. It can read a plain file on the same machine, a mounted file or a file on an SSH server via SFTP. The web app can stay on loopback. The collector reads files and issues no remote commands. It always analyzes locally, even when a gateway is configured in the browser.

## Pick an integration

| Environment | Practical starting point | Current support |
| --- | --- | --- |
| Local development or Linux VM | Read an application log directly, or bind-mount a read-only directory | File reader |
| One VPS or dedicated server | Use an account restricted to reading the required logs via SFTP. Poll from an always-on machine | Optional SFTP reader |
| Shared cPanel hosting | Ask the host which active logs the account can read and whether SSH file access is enabled. Prefer a sanitized application log outside the web root | SFTP if access is available |
| WHMCS | Emit selected provisioning events to a private JSON Lines file using a hook. Collect that file like any other log | File format supported. Hook installation is separate |
| Multiple busy hosts, containers or Kubernetes | Run an established agent close to each workload with durable offsets. Use a separate ingestion service if the output must travel over the network | Future architecture. No public HTTP receiver or OTLP endpoint |

## First run on a laptop

For a local file with Docker Compose, use the [monitor profile](deployment.md#first-monitored-file). The following steps run the two processes directly in Python.

Use a source checkout with Python 3.12 or 3.13. Run both processes as the same local user in the same checkout. Keep the SQLite file on local disk. Back up an existing database with the app stopped before upgrading. Migration 002 adds a source checkpoint table and leaves saved reports intact.

In the first terminal, start the app.

```sh
uv sync --locked
.venv/bin/python -m app
```

In a second terminal, create a temporary configuration. The command prints its path for the health check. Use a fresh demo directory so any previous source configuration stays intact.

```sh
demo=$(mktemp -d)
printf 'Config file: %s/sources.toml\n' "$demo"
cp examples/linked-checkout.txt "$demo/checkout.log"
cat > "$demo/sources.toml" <<EOF
interval_seconds = 30

[[sources]]
name = "trial-$(date +%s)"
kind = "file"
path = "$demo/checkout.log"
start_at = "beginning"
save = "all"
EOF
.venv/bin/python -m app.collect --config "$demo/sources.toml" --once
printf '%s\n' '10:01:00 ERROR service=orders connection refused' >> "$demo/checkout.log"
.venv/bin/python -m app.collect --config "$demo/sources.toml"
```

Open **Sources → Refresh → Latest report**. The first run creates a report with eleven events. The next run adds a one-event report, then waits 30 seconds between polls. Both are in **History**. Stop the collector with Ctrl-C. Starting it with the same config resumes at its last committed byte. For a continuous worker, run `.venv/bin/python -m app.collect --config /path/to/sources.toml --check` in another terminal. Substitute the printed configuration path. This checks stored poll times and status without reading more logs. [Check the deployment](deployment.md#check-the-deployment) explains overdue polls.

## A remote server over SFTP

Use an authorized account with server-enforced read-only access to one private log directory. Obtain the SSH host key fingerprint from the operator through a trusted channel. Verify it before adding the host key to a dedicated OpenSSH known-hosts file. Use the correct host and port name, including `[hostname]:port` for a nonstandard port. Never accept an unexpected key automatically.

Run `uv sync --locked --extra sftp` in the checkout where the collector runs. Copy [sources.example.toml](../sources.example.toml) to `sources.toml`, remove the demo entry and adapt this example.

```toml
interval_seconds = 60

[[sources]]
name = "orders-production"
kind = "sftp"
host = "logs.example.org"
port = 22
username = "log-reader"
path = "/logs/orders.log"
key_file = "/absolute/private/path/reader_key"
known_hosts = "/absolute/private/path/known_hosts"
start_at = "end"
save = "issues"
```

Use absolute paths. The log path is on the remote server as seen by the SFTP user. Both key paths are on the collector machine. Protect the private key and config with owner-only permissions. Keep them outside the checkout, backups shared with others and any public web directory. Use only a dedicated restricted key that works without an interactive prompt. The reader uses [Paramiko host-key verification](https://docs.paramiko.org/en/stable/api/client.html) and the [SFTP file API](https://docs.paramiko.org/en/stable/api/sftp.html). No password field, SSH agent, automatic key discovery or trust on first use is enabled.

```sh
.venv/bin/python -m app.collect --config sources.toml --once
.venv/bin/python -m app.collect --config sources.toml
```

With `start_at = "end"` the first poll records the existing end of file. Wait for a new complete record to arrive. Use `"beginning"` only to deliberately backfill a small log on a fresh source. Each name represents one location. A path, host, port or account change requires a new name. Rotating the private key alone keeps the checkpoint. No credentials, host names or paths appear in the source status API. Choose non-sensitive source names.

For continuous monitoring use a process supervisor on an always-on machine. For scheduled checks run `--once` via a scheduler with a fixed working directory and a non-overlap policy. Use one collector per config. The regular loop polls each source sequentially and then sleeps. A sleeping laptop collects nothing, and files may rotate while it is disconnected. The supplied Docker Compose setup remains a manual demo. Keep the web app and collector together on the same host and point both at the same `LOGALISER_DB`.

## What cPanel makes possible

1. **Direct file access.** Confirm the provider allows [SSH access](https://docs.cpanel.net/cpanel/security/ssh-access/) and check the actual file path. The [cPanel SFTP guide](https://docs.cpanel.net/knowledge-base/ftp/how-to-configure-your-sftp-client/) requires SSH account credentials. An FTP-only account cannot connect over SFTP. A cPanel account can have broad privileges. If the host cannot provide an appropriately scoped account, avoid storing the main account key in the collector.
2. **Fallback for restricted accounts.** If allowed, use [cPanel Cron Jobs](https://docs.cpanel.net/cpanel/advanced/cron-jobs/) to periodically write a sanitized log to a private, readable location. Cron only schedules work. There must still be a permitted way to transfer that file. If no automated transfer is available, use manual export.
3. **Manual snapshots.** [Raw Access](https://docs.cpanel.net/cpanel/metrics/raw-access/) provides compressed web access logs. Extract a bounded UTF-8 excerpt before manual analysis. Archives cover web traffic and can lag statistics processing. They usually lack internal application errors and shared trace IDs.
4. **Possible future adapter.** The [Domain Statistics API](https://api.docs.cpanel.net/specifications/cpanel.openapi/domain-statistics) documents `Stats/get_site_errors` for domain error or suexec entries. Its bounded result needs an overlap and duplicate-handling policy. This is a separate future reader, with provider-specific permission checks.

## Where WHMCS fits

[WHMCS addons](https://developers.whmcs.com/addon-modules) can provide an administrator view and hooks. The [module hook reference](https://developers.whmcs.com/hooks-reference/module) exposes provisioning outcomes such as `AfterModuleCreateFailed`. A useful extension would emit a small record to an append-only private file and let the worker read it later. Keep analysis off the provisioning request path.

```json
{"timestamp":"2026-12-01T08:42:10Z","level":"ERROR","service":"whmcs","operation":"provision","request_id":"job-461","dependency":"provisioner","message":"Account provisioning failed"}
```

Generate a non-sensitive request ID in the integration and explicitly pass it to the provisioning service if the integration controls both ends. A hook alone cannot associate independent server logs. Never dump the entire hook parameters, raw failure response, credentials, customer details or payment data. Use an allowlist, a fixed message vocabulary and file permissions. A future addon could link a service to its incident history after authorization and tenant isolation exist. Do not expose the current local report URL to customers.

## Boundaries and failure handling

- Each poll reads at most 256 KiB and 2,000 complete newline-terminated UTF-8 lines per source. Each line is limited to 4,096 characters. No decompression is performed. Pending tails are held by the input file. Backlogs drain one batch per poll. At a 60-second interval a single source can consume at most 2,000 lines or 256 KiB per minute, less polling time.
- `save = "issues"` skips history only for a quiet batch without input warnings or incident updates. A matching recovery is saved. `"all"` saves each analyzed batch. No automatic expiry runs. The SQLite database contains masked evidence in plaintext. Masking is best effort. Minimize sensitive content at the source.
- Empty files and incomplete lines do not generate reports. A malformed record in a usable batch is excluded according to the offline quality rules. An entirely unusable batch, unreadable file or invalid UTF-8 blocks that source. Fix the file or use a deliberately new source name to start elsewhere. Other sources continue. A one-shot run returns nonzero on a blocked source.
- Checkpoint and report writes are atomic. A stale concurrent writer rolls back. Deleting a report leaves its source position in place. A shorter file or changed 128-byte suffix before the saved offset is treated as replacement. The reader resumes at byte zero. This is best effort. Unread bytes in a renamed file, same-prefix replacement and rapid rotation can lose or duplicate events.
- **Incidents** refreshes every 15 seconds while visible. The collector poll interval is independent. Separate batches retain separate reports. V6 groups new failures within one source by service and rule or route. Existing reports are never backfilled. Use one time-ordered stream with full UTC timestamps, shared trace IDs and explicit dependencies to [link failures across batches](offline-engine.md#continuous-incidents).
- Stop older collectors before upgrading. Back up the local SQLite database with the processes stopped. Start the new application first to apply migration 003, then restart the collector using the same database. Existing offsets survive. Keep a unique name per source. The [guided demo](demo.md) is a separate process that leaves this database alone.
- For high volume or fragmented streams, consider [OpenTelemetry Collector agents](https://opentelemetry.io/docs/collector/deploy/agent/) or [Fluent Bit Tail](https://docs.fluentbit.io/manual/data-pipeline/inputs/tail) with persisted offsets. A future central receiver needs source authentication, tenant isolation, backpressure, durable deduplication, time windows and retention controls. The browser-facing API is unsuitable for that role.
