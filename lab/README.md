# Live checkout incident lab

Can the offline engine distinguish a cache timeout from a slow SQL query when the customer sees HTTP 504 in both cases? This optional Docker project runs real checkout requests and compares ten known outcomes with Logaliser's reports and incident history.

## Start from a clean checkout

Use Docker Compose v2 with `--wait`. From the **repository root**, start the isolated lab.

```sh
docker compose -p logaliser-lab -f lab/compose.yaml up --build --wait
```

1. Open the [lab console](http://127.0.0.1:8021) and the [incident monitor](http://127.0.0.1:8020/incidents) in separate tabs. The first build downloads images and Python packages. No provider keys or remote server are required.
2. Choose **Run all** or walk through the sequence one case at a time. Allow about two minutes for a complete run. The collector checks for new lines every ten seconds. **Pause after case** stops the browser from scheduling the next request.
3. Select any case to compare expected and observed outcomes. **Incident** opens its current timeline. **Report** opens the original batch. One request can span multiple polls.
4. Use **Save report** for a self-contained HTML comparison that works offline, or **JSON** for the underlying results. Save before stopping the stack. Each result captures the state observed at that step. Later activity can change the live incident.

Use one control tab. Keep it open during automatic execution. Reloading the console shows completed cases while the console process is running. Leave the lab history, incident states and source file unchanged during evaluation. Existing input or an interrupted collection can invalidate the comparison.

## What to show in a demo

Start with cases 1–2. A valid order and an invalid quantity produce different HTTP statuses, and neither opens a server incident. In cases 3–6, watch the same pool incident reopen with a new request ID. Compare cases 7 and 8 side by side. The HTTP code is identical but the recorded service and rule differ. Finish with case 10 to show why a single successful checkout should leave unrelated failures open.

| Case | Controlled event | HTTP | Expected offline result |
| --- | --- | ---: | --- |
| 01 | Read a Redis price and insert an order in PostgreSQL | 201 | No incident change |
| 02 | Reject a simulated invalid quantity | 422 | No incident change |
| 03 | Hold the only pool slot and wait 120 ms for another | 503 | `pool` opens on `pg-client` |
| 04 | Release the connection and confirm a successful insert | 201 | Same pool incident recovering |
| 05 | Repeat contention on a new trace | 503 | Same incident opens again, one recurrence |
| 06 | Confirm a second successful insert | 201 | Recovering, recurrence count stays at one |
| 07 | Exceed an 80 ms Redis read deadline on an empty queue | 504 | `timeout` opens on `redis-client` |
| 08 | Cancel a 250 ms SQL sleep with a transaction-local 60 ms deadline | 504 | `database` opens on `pg-client`, SQLSTATE 57014 |
| 09 | Catch a missing cart key in the API | 500 | `exception` opens on `checkout` |
| 10 | Perform a normal checkout | 201 | No new incident or unverified closure |

The grader also checks how the engine linked each failure, its support level and a positive time gap. The pool case and the Nginx edge use named dependencies. In case 7 the Redis client records its parent span and checkout omits the dependency name. Case 8 supplies both a matching span and the named PostgreSQL client. These spans describe the instrumented client operations inside the checkout application. Open **Incident** to verify the link explanations, including when one request spans multiple collector polls.

The expected final board has four incidents. The pool is recovering. The other three remain open for investigation. The SQL rule identifies a database problem broadly. The query cancellation itself is verified by the server error code in the checkout response.

## Where the evidence comes from

```mermaid
flowchart TD
    C["Lab console"] -->|POST /checkout| N["Nginx"]
    N -->|Request ID| A["FastAPI checkout"]
    A --> P["PostgreSQL"]
    A --> R["Redis"]
    N -->|Access records| F["Shared log"]
    A -->|Client and application events| F
    F -->|Read only| W["Logaliser collector"]
    W --> S["Lab SQLite volume"]
    S --> UI["Logaliser workbench"]
    UI -->|Reports and incident history| C
```

- The [checkout app](shop/shop.py) uses a real one-connection client pool. The Redis exercise blocks only its own test connection with a bounded wait. The PostgreSQL deadline applies only inside the test transaction. The app records client-side failures and a brief error-handling delay, including the trace ID that Nginx supplied. These are instrumented client events. Native database server logs are outside this test.
- [Nginx](nginx.conf) writes the final HTTP method, path, status, request duration and timestamp. Both producers append one JSON record at a time to the same volume. The production collector reads that volume with [save-all enabled](collector.toml), including clean controls.
- The [comparison code](control/checks.py) sends one fixed request, checks the actual response and reads the workbench API. It waits for the edge record, verifies contiguous source offsets and checks the observed events, top rule, service order, incident counts, recurrence and linked evidence. It never writes reports or assigns diagnoses. The source reads and HTTP responses determine the outcome.
- A mismatch is a failed check. Missing data, a stalled collector or an incomplete session stops evaluation. The console reports request duration separately from time to detection. The latter includes polling delay. These cases check known scenarios and cannot estimate accuracy on production logs.

## Automated verification

For a fresh stack, run the following once instead of using the browser controls. This command uses only Python's standard library.

```sh
python3 lab/check.py
```

The script exercises the same API and exits nonzero on a mismatch or an incomplete run. [GitHub Actions](../.github/workflows/incident-lab.yml) runs this check on an isolated Compose project. The [local tests](../tests/test_lab.py) use a temporary SQLite database and synthetic records to test grading, including split polls, incorrect traces and missed observations.

## Isolation and reset

The lab publishes only the two browser ports on loopback. The database, cache, checkout and proxy have no host ports. The exercise selector exists only in the lab. The collector has no network and mounts the log read-only. Lab credentials are disposable fixtures. Never use this configuration for a real server. Do not connect real logs or reuse passwords here.

Inspect a failed startup from the repository root.

```sh
docker compose -p logaliser-lab -f lab/compose.yaml ps -a
docker compose -p logaliser-lab -f lab/compose.yaml logs --tail 40
```

A run belongs to a single console process. To repeat after finishing, restarting a service or hitting a timeout, save the results and **delete only the disposable lab volumes** with this command. Keep both the project name and file flag. The standard workbench uses a separate Compose project.

```sh
docker compose -p logaliser-lab -f lab/compose.yaml down --volumes
```

Run the startup command again for an empty monitor. If you want a short, repeatable presentation with no Docker services, use the [offline four-step replay](../docs/demo.md).
