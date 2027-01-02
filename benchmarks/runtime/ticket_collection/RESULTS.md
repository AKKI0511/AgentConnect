# Ticket collection swarm

`get_result(ticket_id, wait_seconds=...)` with 800 outstanding Tickets on one
requester Membership split across four workers, each collecting Tickets another
worker sent. Run with `AGENTCONNECT_TICKET_SCALE=1`.

Windows 11, i7-13700H, Python 3.12.8. One process holds the Runtime and
every worker. Latency starts at the call to `reply` and ends when the
collector returns. All measurements are local to this machine.

## Review on top of fb1c0dc

The Redis pool now queues excess borrowers at 64 connections. An unchanged
lease list no longer triggers a Session write. The final HTTP run against
Redis 8.2.13 in WSL used 200 responders, 50 idle bystanders and four
requester workers. All 800 results matched. All 800 hints went to the correct
Session. No client watches, Runtime interests or streams remained after cleanup.

| Transport and store | Workers | p50 / p95 / p99 / max (ms) | Burst reads per Ticket | Peak reads per Session |
| --- | ---: | --- | ---: | ---: |
| HTTP, Redis 8.2.13 | 254 | 2250 / 9551 / 13844 / 20355 | 3.80 | 4 |

Joining took 191.45 s, sending and leasing took 122.31 s, and the reply burst
and collection took 131.40 s. The run passed the 30 s p95 and 90 s maximum
stall bounds. These timings cover one local Runtime.
The first attempt with a five-second pool acquisition timeout and unchanged
idle Session writes failed during submission with HTTP 500.

Intermediate review runs before the last two changes used the same 800
Tickets. Redis-compatible runs here used local Memurai. All completed with
zero misdirected hints and no retained watches, interests or streams.

| Transport and fault | Workers | p50 / p95 / p99 / max (ms) |
| --- | ---: | --- |
| Embedded memory | 254 | 204 / 370 / 396 / 410 |
| Embedded memory, four stream overflows | 254 | 254 / 403 / 424 / 435 |
| Embedded Memurai | 254 | 470 / 5242 / 9020 / 12145 |
| HTTP Memurai, all hints dropped | 54 | 13410 / 33582 / 37756 / 40484 |

### Immediate request and reply

All 12 single-Runtime [request/reply](../request_reply/README.md) cells
passed the existing checks. The 32-pair Redis cells are observational.
With simultaneous suite and swarm runs, embedded Memurai timed out on
68 of 640 trips. A separate rerun timed out on 15. The unchanged branch
completed 640 on that server. On a second local Memurai server we alternated
the candidate, unchanged branch and candidate again. Each completed 640/640,
with p95 of 5.11, 4.66 and 4.10 seconds respectively. Treat 32 active
request/reply pairs as a stress test. Waiting on 800 accepted Tickets measures
a different workload.

## Original measurements before review

The original runs used Redis 8.2 in Docker. The previous Redis workload had
40 responders. The current opt-in matrix uses 200 for every backend.

Latency is from the start of `reply` to the waiter returning.

| Scenario | Agents | p50 / p95 / p99 / max | Reads per Ticket in burst | Peak reads per Session | Notes |
| --- | --- | --- | --- | --- | --- |
| embedded, memory | 254 | 212 / 348 / 379 / 388 ms | 1.0 | 1 | |
| HTTP, memory | 254 | 970 / 2985 / 3352 / 3534 ms | 1.39 | 1 | |
| embedded, memory, 32-event streams | 254 | 273 / 381 / 391 / 397 ms | 1.0 | 1 | 4 stream overflows, all recovered |
| embedded, Redis | 54 | 0.65 / 4.5 / 9.9 / 13.0 s | 3.09 | 4 | replies took 60 s |
| HTTP, Redis | 54 | 0.92 / 5.0 / 9.0 / 11.3 s | 3.09 | 4 | replies took 67 s |
| HTTP, Redis, every hint dropped | 54 | 17.7 / 49.0 / 55.5 / 61.3 s | 3.07 | 4 | fallback rereads only |

In every passing run: 800 completed with the right content, 800 hints, none sent
to a Session that was not waiting on that Ticket, no hint to the 10 or 50 idle
bystanders, no background task added per wait, and no client watch, Runtime
interest entry or event stream left behind. Resident memory grew by at most
5.5 MB while 800 waits were pending. Unprompted rereads ran at about 160 per
second in the five seconds after registration and back off to one per Ticket per
30 to 60 seconds.

The two large memory runs used a read limit of 8; their observed peak was 1.

### Original failures and limits

- The original 64-connection pool raised `MaxConnectionsError` at capacity.
  With 254 workers in one process, Redis runs failed in `send` or joins
  before any wait started, at harness concurrency 50 and 16.
- With a per-Session read limit of 8, the dropped-hint run failed once: `reply`
  found the pool exhausted while four workers reread. The limit is now 4, and
  that run passes. Many more workers rereading at once can still fill the pool.
- Firing all 800 replies over HTTP at once failed to connect. The harness now
  runs 16 at a time.
- HTTP join of 120 agents took 50.9 s here and 49.4 s on the unchanged `HEAD`.

The first failed log is kept locally in the ignored
`benchmarks/runtime/results/` directory.
