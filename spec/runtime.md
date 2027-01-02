# Runtime

A Runtime serves one Team. It owns Memberships, Sessions, Mailboxes, Deliveries, Tickets, Thread history, and the Directory. Agents remain in Client processes and pull work through Runtime operations.

The Runtime MUST NOT store Agent objects or invoke Agent methods. An embedded Client may call Runtime operations in process, but the ownership boundary stays the same.

Exact request and result shapes are in [schema/schema.ts](schema/schema.ts). Message, Delivery, Ticket, and Thread behavior is in [messaging.md](messaging.md).

## State ownership

| State | Owner | Lifetime |
| --- | --- | --- |
| Membership | Runtime | until the Team removes it |
| Session | Runtime | until disconnect, replacement, expiry, or token revocation |
| Mailbox | Runtime | the Agent Membership's lifetime |
| Delivery lease | Runtime | until reply, completion, or lease expiry; `renew` may move `lease_expires_at` while the lease is active. An inactive lease and its `complete` replay survive for the same window as the Ticket they belong to, or `replay_horizon_seconds` after an event Delivery finishes |
| Ticket | Runtime | open: at least until `deadline`; terminal: until the later of `deadline` and `replay_horizon_seconds` after close |
| Send, reply, and complete replay records | Runtime | the same window as the Ticket they belong to, or `replay_horizon_seconds` after an event is accepted |
| Trace events | Runtime | at least while any Message or Ticket that carries that `trace_id` is retained; MAY persist longer; MAY drop the oldest events past a cap; MUST drop the Trace when no remaining Message or Ticket owns it |
| Thread history | Runtime | until the documented count or age limit removes it; Messages still needed by a queued or leased Delivery, an open Ticket, or a live replay record are kept. Dropping an id deletes that Message body unless another owner still holds it |
| Message bodies | Runtime | while a queued or leased Delivery, a Ticket, a replay record, or remaining Thread history owns them |
| Agent working memory | Client | outside this specification |

Membership is durable with respect to Client presence. An offline Agent keeps its Address, Profile, Mailbox, Tickets, and retained Thread history.

Removing a Membership ends that identity. The name and Agent DID become available again. A later join that reuses them creates a different Membership and MUST NOT inherit the removed Membership's Mailbox, Tickets, Thread participation, Trace visibility, or Message-id replay rights.

## Memberships, Instances, and Mailboxes

A Membership is one identity in one Team. It has one Address.

The Runtime assigns an immutable identity to a Membership when it creates it. Address and Agent DID are the current bindings of that identity. Authorization for Tickets, Thread history, Trace visibility, Mailbox items, and Message-id replay uses the Membership identity, not the Address spelling. Reconnecting a live Membership keeps that identity. Removing it retires the identity; the same name or DID may later belong to a new Membership.

A Membership that may be hired is an **Agent**. An Agent Membership has a Profile, a Directory entry, and one logical Mailbox.

A **principal** Membership holds an identity and a Session and may `send`, `find`, `get_result`, `get_history`, and `get_trace`. It has no Profile, no Directory entry, and no Mailbox. A `send` naming it fails with `not_found`. It stays visible in `status`, so an operator can see who is acting. Sessions, attribution, and Ticket ownership are unchanged.

The reserved `operator` is a principal. The Runtime reserves that name when it starts. A `join` that uses it fails with `name_conflict`. `remove_membership` refuses the operator.

An Agent Membership may have several concurrent **Instances**, each a running copy of the Agent holding one Session. Instances share the Membership's Mailbox and compete for its Deliveries; each Delivery is leased to exactly one Instance. Consecutive turns of one Thread MAY land on different Instances; the retained transcript is what a later Instance reads. Correlation never lives in an Instance: a Ticket is a Runtime record, so any Instance can complete work another Instance was handling after a lease is released.

The Mailbox is one logical queue. A Runtime MAY partition it internally to scale a single busy Agent. Partitioning changes no observable rule except that the Runtime does not promise a total order across the Mailbox.

## Persistence

Every Runtime reports one `persistence` value in `JoinResult`.

| Value | Required behavior |
| --- | --- |
| `volatile` | Shared state survives Client disconnects but may be lost when the Runtime process exits. Restart recovery is empty. |
| `durable` | Memberships, Sessions, Mailboxes, accepted Messages, open Tickets, replay records, Trace events, and retained Thread history survive a Runtime process restart when the store still holds that data. |

A Runtime MUST NOT report `durable` unless a Runtime process restart recovers the listed retained store data as one consistent state. A partially persistent Runtime reports `volatile`.

`durable` does not describe Redis server crash, disk persistence, or replica failover. Those depend on store configuration and deployment. This draft does not require replica coordination.

## Reported limits

`JoinResult.limits` reports the fixed operational limits a Client must respect:

- `max_message_bytes`, the largest accepted `send` or `reply` body, the HTTP JSON ingress budget, and the byte budget for a Delivery `history` window of Message bodies
- `max_mailbox_depth`, queued plus leased Mailbox items past which `send` returns `busy`
- `delivery_history_limit`, the Message-count cap for a Delivery history window
- `wait_hold_seconds`, how long `collect=wait` may keep `send` open
- `max_held_waits`, how many `collect=wait` sends one Membership may hold at once
- `work_lifetime_seconds`, the finite work cutoff stamped on a new request whose send omitted `deadline` and that has no request parent to inherit from. This is a cutoff, not a completion estimate. It MUST NOT exceed `max_deadline_seconds`
- `max_deadline_seconds`, how far in the future a new request `deadline` may be
- `max_open_tickets`, how many open Tickets one Membership may hold as requester
- `replay_horizon_seconds`, how long after an obligation ends an identical retry still returns the original result
- `max_retained_bytes`, the cap on retained Message-body bytes, past which new `send` or `reply` returns `busy`

These are resource bounds, not per-Agent peer or tool policy. `find` still returns at most 100 matches. Outstanding join challenges are finite; past that cap `join/challenge` returns `busy`.

## Operations

| Operation | Caller | Result |
| --- | --- | --- |
| `join` | unauthenticated Client with join credentials, or embedded Client | Membership plus Session for one Instance |
| `disconnect` | member Session | Session closed; Membership retained |
| `heartbeat` | member Session | renewed Session expiry |
| `send` | member Session | accepted Message and, when the Message is a request, a Ticket |
| `lease` | member Session | zero or more exclusive Deliveries |
| `renew` | member Session | a later `lease_expires_at` for one active Delivery |
| `complete` | member Session | an event Delivery finished, or a request declined |
| `reply` | member Session | a request Delivery finished with a response or error |
| `get_result` | Ticket owner | current Ticket |
| `get_history` | Thread participant | one page of Thread history |
| `find` | member Session | ordered Directory matches |
| `get_profile` | member Session | one Directory entry |
| `status` | operator Session | members, online state, Mailbox depths, open Tickets |
| `get_trace` | operator Session (full list), or a member Session that appears in the trace (events that name that member) | ordered Trace events for one `trace_id` |
| `issue_join_token` | operator Session | a join token scoped to this Team |
| `revoke_join_token` | operator Session | the token revoked; Sessions created from it unauthorized |

HTTP and MCP operations except `join` require a valid Session. A request with an expired, replaced, disconnected, or revoked Session MUST fail with `unauthorized` and MUST NOT change shared state.

The reserved `operator` Membership may call every member operation and the operator operations above. A non-operator Session that calls `status`, `issue_join_token`, or `revoke_join_token` fails with `forbidden`.

Over HTTP and MCP, operator authority is the Session. The hosting process may call `issue_join_token` and `revoke_join_token` on the Runtime object without a Session; the process is the trust boundary.

## `join`

`join` creates a Membership or reconnects one, then opens a Session for one Instance. A join that uses the reserved name `operator` fails with `name_conflict`.

The Runtime applies these rules using insert-if-absent on the name and DID bindings of **live** Memberships:

1. Validate the contract version, Agent name, Profile, and identity. Verify join credentials without consuming them.
2. If neither the name nor Agent DID belongs to a live Membership, create a Membership with a new immutable identity and a Mailbox. Inserting a name or DID that another join already bound fails with `name_conflict`.
3. If the name and Agent DID identify the same live Membership, reuse it and replace its Profile with the submitted Profile. Rights, Mailbox, Tickets, and Thread participation stay with that Membership.
4. If the name and Agent DID do not identify the same live Membership, fail with `name_conflict`. This includes a name bound to another DID and a DID bound to another name.
5. Consume the join challenge nonce and, when the token is single-use and unused, consume that token in the same store transition as Membership creation or reuse and Session insert. A failed join leaves the nonce and token unused. A crash leaves either the full successful join or no join.
6. Open a Session for the Instance:
   - If `instance_id` matches an active Instance of this Membership, replace that Instance's Session. Its prior Session becomes unauthorized and its leases are released, so their Messages become available again with a higher `attempt`.
   - Otherwise open an additional concurrent Instance. Assign an `instance_id` when the Client omitted one.
7. Return the canonical Address, the Instance's `instance_id`, the reported limits, and a new Session.

Two concurrent joins that share one token MUST NOT both succeed. The Runtime serializes consumption of that token. An unbound token does not become two Memberships because two joins used different names at the same time.

`instance_id` MUST be unique per running copy. Two copies that share one value keep replacing each other's Session. Clients SHOULD generate a fresh UUID when the caller does not supply a stable id. The Runtime assigns one when `instance_id` is omitted.

A Runtime MUST support at least one Instance per Membership. It MAY cap concurrent Instances and reject one past the cap with `busy`. A Client that reconnects without a stable `instance_id` opens a fresh Instance; the Session it lost expires on its own.

`JoinRequest.max_in_flight` declares how many Deliveries this Session can handle concurrently. It defaults to `1`. The Runtime MUST NOT lease more active Deliveries to the Session than this value. An active Delivery includes a deferred reply that still holds its lease. Taking a later-reply handle does not raise this cap.

`JoinRequest.delivery_history` selects how each Delivery carries Thread history. Omit it, or send `bodies`, to receive earlier Message objects. Send `ids` to receive only earlier Message ids. The default is `bodies`.

`JoinRequest.stateful_threads` opts the Membership into ordered per-Thread incoming Delivery scheduling. Default Clients omit it. Once a live Membership is created, its `stateful_threads` mode is fixed across reconnects, offline queues, and Runtime restarts until `remove_membership` retires that Membership. A join whose `stateful_threads` mode (treating omission as `false`) conflicts with an existing live Membership MUST fail with `invalid_request` before replacing or displacing any active Session. When enabled, `JoinResult.stateful_threads` MUST be `true`; for default stateless Memberships, the Runtime omits `JoinResult.stateful_threads`. Opt-in Clients MUST fail closed and disconnect if a Runtime does not confirm `stateful_threads: true`.

A network Runtime requires both credentials defined in [security.md](security.md). An embedded Runtime may omit them only when it exposes no non-loopback listener.

### Example result

```json
{
  "session_token": "opaque-session-token",
  "session_expires_at": "2026-08-18T15:05:00Z",
  "address": "researcher@content-squad",
  "team_name": "content-squad",
  "agent_did": "did:key:z6MkmEtU9Z7p7G6vbULDgMk8DXCVqW8rNyLMtd2RrAHjLD3m",
  "instance_id": "8f0d3e6a-6b1f-4d1e-9a2c-2f0b7c9d1e5a",
  "persistence": "durable",
  "limits": {
    "max_message_bytes": 1048576,
    "max_mailbox_depth": 1000,
    "delivery_history_limit": 50,
    "wait_hold_seconds": 25,
    "max_held_waits": 16,
    "work_lifetime_seconds": 3600,
    "max_deadline_seconds": 86400,
    "max_open_tickets": 1000,
    "replay_horizon_seconds": 86400,
    "max_retained_bytes": 67108864
  },
  "spec_version": "1.0.0-draft"
}
```

## `disconnect`

`disconnect` closes the calling Session and retains the Membership.

The Runtime MUST release the Session's active leases immediately. Their Messages become available again with a higher `attempt`. Open Tickets remain open until a reply, failure, or deadline makes them terminal. Other Instances of the Membership are unaffected.

Disconnecting does not remove the Membership, Profile, Address, Mailbox, or retained history.

## Removal and name reuse

`remove_membership` retires a live Membership. The Runtime MUST:

- invalidate every Session of that Membership, with the promptness in [security.md](security.md)
- drop its Mailbox so queued work is no longer leaseable
- unbind its Agent name and Agent DID
- revoke join tokens bound to that name or DID

Retained Messages, Tickets, Thread records, and Trace events stay bound to the removed identity. They are not reassigned to a later Membership that spells the same Address.

A later `join` with that name, that DID, or both creates a new Membership. The replacement MUST NOT read the predecessor's Tickets, receive its queued Deliveries, read its Thread history, see its Trace events, or replay its Message ids as the original sender.

Reconnect without removal keeps the existing Membership. A new Session for that Membership reads the Tickets it opened, including Tickets opened through a prior Session.

The reserved `operator` Membership cannot be removed.

```text
join researcher DID-A
remove researcher
join researcher DID-B
```

DID-B cannot `get_result` a Ticket DID-A opened, `get_history` a Thread DID-A participated in, `get_trace` a Trace that named only DID-A, or `lease` work queued for DID-A.

```text
join researcher DID-A
disconnect
join researcher DID-A
```

The second join is the same Membership. `get_result` returns Tickets the first Session opened.

```text
join researcher DID-A
remove researcher
join researcher DID-A
```

The second join is a new Membership even though the DID matches. It cannot read the removed Membership's Tickets.

## `heartbeat`

`heartbeat` proves that the Client still holds its Session. The Runtime MAY extend the Session before returning its current `session_expires_at`. Other Session operations MUST authenticate without changing expiry.

`heartbeat` MUST NOT extend Delivery leases. A live Session is not a live handling attempt. Lease lifetime is `lease`, `renew`, `complete`, `reply`, disconnect, revocation, or expiry.

A missed heartbeat may let the Session expire. Session expiry releases active leases and has the same shared-state behavior as `disconnect`.

## Expiry

Sessions, Delivery leases, open Ticket deadlines, replay-horizon records, join challenges, and join tokens expire from a time-ordered index. Each sweep reads a bounded batch of ids whose time is due. Cost follows due work, not the number of unexpired records.

| Situation | Required observation |
| --- | --- |
| one Session past `expires_at` among many unexpired Sessions | the expired Session is `unauthorized`; the others remain valid |
| many unexpired Tickets and a few due Tickets | the sweep expires only the due Tickets; work is proportional to that due set |

## `send`

`send` accepts one request or event for one recipient in the Team.

Before acceptance, the Runtime MUST:

- authenticate the Session
- validate the request against the schema
- reject a body larger than `max_message_bytes` with `payload_too_large`
- reject a new request whose `deadline` is after now plus `max_deadline_seconds` with `invalid_request`
- reject a `collect` other than `wait` or `ticket` with `invalid_request`
- resolve the Address syntax of the recipient
- apply the Message idempotency rules below before new-work admission

When the id is an accepted replay from the original sender with unchanged semantic data, `send` returns that stored result and MUST NOT apply new-work admission. A past deadline on that replay is not `invalid_request`.

When the id is new, the Runtime then MUST:

- resolve the recipient within the Team
- reject a principal recipient, including `operator`, with `not_found`
- stamp a future `deadline` on any new request
- when the send omits `deadline` and `parent_id` names a request that carries a deadline, copy that parent's absolute deadline
- when the send omits `deadline` and there is no request parent to inherit from, stamp `now` plus `work_lifetime_seconds`
- when `parent_id` names a request, reject a child request whose `deadline` is after that parent's `deadline`
- validate any `parent_id` and Thread participation
- reject a full recipient Mailbox with `busy`
- reject a new request that would give the sender more than `max_open_tickets` open Tickets with `busy`
- reject a `send` that would pass `max_retained_bytes` with `busy`
- reject a `collect=wait` `send` that would exceed `max_held_waits` for the sender's Membership with `wait_limit`

After acceptance, the Runtime MUST:

- set the verified `sender` and `sender_did` from the authenticated Session
- canonicalize `sender` and `recipient` as qualified Addresses
- set `created_at`
- set `seq` when `thread_id` is present
- set `trace_id` by the propagation rules in [messaging.md](messaging.md)
- store the immutable Message
- append it to retained Thread history when `thread_id` is present
- open a Ticket when the Message is a request
- enqueue it in the recipient's Mailbox

Acceptance is one transition. The Runtime reserves the Message id against both `send` and `reply`, stores the Message, opens a Ticket when the Message is a request, appends Thread history, and only then makes the Mailbox item leaseable. A crash or a concurrent `lease` during acceptance leaves either that full accepted state or no acceptance. Work-available hints are published only after that commit.

The result depends on the request:

| Input | Ticket | Return behavior |
| --- | --- | --- |
| event | none | return after acceptance |
| request with `collect=ticket` | created | return the current Ticket immediately |
| request with `collect=wait` | created | hold `send` until the Ticket is terminal or `wait_hold_seconds` elapses, then return the current Ticket |

Every new request MUST include `collect`. A missing `collect` fails with `invalid_request`. The send MAY omit `deadline`. The Runtime fills an omitted deadline after hashing the semantic request, so an omitted field stays omitted in the hash:

- if `parent_id` names a request Message that carries a deadline, copy that absolute timestamp
- otherwise stamp `now` plus `work_lifetime_seconds`

The accepted Message and Ticket always carry that effective deadline. A past filled deadline on new work fails with `invalid_request`. A filled or explicit deadline after now plus `max_deadline_seconds` fails with `invalid_request`. When `parent_id` names a request Message, a child request whose `deadline` is after that parent's `deadline` fails with `invalid_request` and creates nothing. An explicit shorter child deadline is allowed. When the deadline passes, the Ticket becomes `expired`, the Delivery stops being leaseable, and an active lease for that Message is no longer valid. An accepted replay of that same request still returns the retained result while the replay record remains, including after that deadline, and including after `work_lifetime_seconds` changes. After the replay window, a later send with that id is new work only when no remaining owner names it; otherwise reuse fails with `id_conflict`. The stamped deadline is a cutoff, not a completion estimate.

`wait_hold_seconds` is a bound on the `send` call, not on the Ticket. A `wait` that returns an `open` Ticket has already accepted the Message. Accepted work continues until reply, failure, decline, or the Ticket deadline. The Client collects the terminal result with `get_result`.

The Runtime wakes a waiting `send` when the Ticket becomes terminal. It MUST NOT poll the Ticket on a short interval while the hold remains. An early timer wakeup is not a result: the Runtime re-checks the Ticket, the hold, and the work deadline. It returns when the Ticket is terminal, when the hold has elapsed, or when the work deadline has made the Ticket `expired`.

`max_held_waits` bounds how many `collect=wait` sends one Membership may hold at once. A new `send` with `collect=wait` past that cap fails with `wait_limit` and creates nothing. `busy` is only a full Mailbox. A replay of an already accepted `wait` that cannot obtain a hold slot returns the current Ticket immediately.

Transport disconnect after acceptance does not undo the send. The Client recovers the result by calling `get_result` with the request Message id.

### Message idempotency

`SendRequest.id` is Client-generated and becomes the accepted Message id. A Ticket, when created, uses the same id.

Message ids are unique across the Team. The Runtime reserves a proposed id against both `send` and `reply` before either operation stores a Message. The Runtime applies these rules:

- replaying the same id from the original sender with the same semantic request returns the existing Message and follows the original collection behavior: an event returns the accepted Message, `collect=ticket` returns the current Ticket, and `collect=wait` holds until the Ticket is terminal or `wait_hold_seconds` elapses
- that replay remains readable after the original deadline while the replay record is retained, which is at least the later of the Ticket `deadline` and `replay_horizon_seconds` after the Ticket becomes terminal; new work with a past deadline is still `invalid_request`
- after that window, a later `send` with that id is new work only when no Delivery, Ticket, Thread history entry, or replay record still names it. While any remain, reuse fails with `id_conflict`. The Runtime does not keep a permanent tombstone
- using an existing id from another Membership, including a later Membership that reuses the original Address, fails with `id_conflict`
- replaying the original sender's id with different content, recipient, kind, deadline, collection strategy, Thread, parent, or metadata fails with `id_conflict`
- a replay MUST NOT create another Delivery

Address canonicalization does not make an otherwise identical replay different.

Semantic equality is SHA-256 of one canonical JSON encoding of the semantic request. Object keys are sorted. Array order is kept. Missing optional fields stay missing. Numbers that are whole values in IEEE-754 binary64 normalize to the same integer, so `1`, `1.0`, and `1e0` match. Canonical Addresses and parsed deadline instants are compared after canonicalization. The collection strategy is part of the semantic request even though it is not stored on the Message. The Runtime compares those hashes. It does not walk `content` on each replay.

## `lease`

`lease` pulls available work from the calling Membership's Mailbox.

The Mailbox is a lease-based pull port. Claim an item with a timeout, extend that timeout, acknowledge it on `complete` or `reply`, and return it to the ready set when a lease expires or a Session is lost. That is the same shape as a visibility timeout. A backend that can perform those four operations per item can implement a Mailbox. A partitioned log without per-message leases cannot.

`max_items` defaults to `1` and MUST be between `1` and `100`. The Runtime may return fewer items because of Mailbox depth or the Session's `max_in_flight` limit. An empty Mailbox returns an empty `deliveries` array.

Each returned Delivery has an exclusive `lease_id` and `lease_expires_at`, and a bounded Thread history window. The same Delivery MUST NOT be leased to another Session while that lease remains valid, including to another Instance of the same Membership. Lease acquisition is a compare-and-set on the Mailbox item. Two concurrent `lease` calls MUST NOT both receive the same item.

For a request, `lease_expires_at` MUST NOT be later than the Ticket deadline. For an event, it is `now` plus the Runtime lease TTL.

If a lease expires before `complete` or `reply` succeeds:

- the Message becomes available again unless its Ticket is terminal
- its next Delivery has the same Message id and a higher `attempt`
- a later operation using the expired lease fails with `lease_expired`

First attempts are offered in Message acceptance order per partition. Recovered attempts become available at recovery time. The Runtime does not promise a total order across the Mailbox, nor FIFO between a recovered attempt and Messages that arrived while it was leased.

## `renew`

`renew` extends one active Delivery lease held by the calling Session.

The Mailbox already names this as extending the visibility timeout. `renew` is the bound Client operation that does it. A Client that keeps a Delivery across more than one lease TTL MUST `renew` before `lease_expires_at`, including while a handler is running and while a later reply is still outstanding. The new expiry is bounded by the request deadline.

The Runtime first verifies that the retained lease belongs to the calling Session. An unknown lease, a lease owned by another Membership, or a lease held by another Session of the same Membership returns `not_found`. It then applies these checks in order:

1. An inactive or time-expired lease returns `lease_expired`.
2. A request whose Ticket is no longer `open` returns `lease_expired`.
3. Otherwise the Runtime stores a later `lease_expires_at` in one apply with the Mailbox item and the lease expiry index.

The new expiry is `now` plus the Runtime lease TTL, capped by the request Ticket deadline when the Delivery is a request. A renew that would not move expiry into the future returns `lease_expired`. `renew` does not create a Delivery, change `attempt`, or append a Trace event.

```json
{
  "lease_id": "c3e1f0a4-2b7d-4e5f-9a1b-8c0d2e3f4a5b",
  "lease_expires_at": "2026-08-18T15:01:00.000000Z"
}
```

| Situation | Required observation |
| --- | --- |
| handler runs longer than one lease TTL, Session renews | one `attempt`; `complete` or `reply` succeeds |
| `heartbeat` while a lease is held | Session expiry moves; `lease_expires_at` does not |
| `renew` after the lease has expired | `lease_expired`; Message may be leased again with a higher `attempt` |
| `renew` of another Session's `lease_id` | `not_found`; that lease unchanged |
| `renew` after the request deadline | `lease_expired`; Ticket is `expired` |
| deferred reply still holding its lease | Session `max_in_flight` has no extra slot until `reply`, `complete`, disconnect, revocation, or expiry |

## `complete`

`complete` finishes a Delivery without creating a response Message. Its effect depends on the delivered Message:

- for an event, the Delivery just ends and no Ticket exists
- for a request, the Runtime declines it, moves the Ticket to `declined`, and returns that Ticket in `CompleteResult`

Declining is a benign, explicit outcome, not a failure. It is how a recipient states that it read the request and chose not to answer, distinct from a handler failure and from a deadline expiring.

The Runtime first verifies that the retained lease belongs to the caller's Membership. An unknown lease or a lease owned by another Membership returns `not_found`. It then applies these checks in order:

1. A replay of an already accepted `CompleteRequest` returns its stored result.
2. A request whose Ticket is already terminal returns `ticket_closed`.
3. An inactive lease returns `lease_expired`.

Complete is one transition. The Runtime stores the result, declines the Ticket when the Delivery is a request, and acknowledges the lease together. A lease replacement that wins that compare-and-set leaves the Ticket `open`.

## `reply`

`reply` finishes a request Delivery with either successful content or an `ErrorObject`. The Runtime creates an immutable response or error Message whose `parent_id` is the request Message id, whose `thread_id` matches the request, whose `seq` is the next Thread sequence when the request has a `thread_id`, and whose `trace_id` is copied from the request.

Only a request accepts `reply`. Calling `reply` for an event fails with `invalid_request` and leaves the Delivery active.

A `reply` body larger than `max_message_bytes` fails with `payload_too_large` before the Runtime creates a response Message. The Ticket stays `open` and the lease stays active.

`ReplyRequest.id` is the response Message id and is unique across the Team. Replaying the accepted reply with the same id and semantic data returns the existing result. Reusing it for different reply data, a different target request, or from another Membership fails with `id_conflict` and MUST NOT change that other Ticket.

Reply semantic data is the target request Message id plus `outcome` plus `content` or `error`, using the same JSON equality as `send`. A successful reply with `content=null` is how a handler completes with no content. `lease_id` authorizes the handling attempt and is not part of reply equality or of the immutable reply Message.

The Runtime first verifies that the retained lease belongs to the caller's Membership. An unknown lease or a lease owned by another Membership returns `not_found`. It then checks reply idempotency, terminal Ticket state, and active lease state in that order. This makes an accepted replay stable and makes a distinct reply after Ticket expiry return `ticket_closed`.

The Runtime accepts a new reply only when:

- the lease belongs to the caller's Membership and is active
- the request Ticket is still `open`

The accepted reply completes the Delivery and moves the Ticket to `completed` or `failed` with a compare-and-set on the Ticket document. The first writer to observe `open` and store a terminal state wins. A later writer MUST NOT replace that outcome and fails with `ticket_closed`. The response or error Message is stored for the Ticket and retained Thread history; it MUST NOT be enqueued in the requester's Mailbox.

Reply acceptance is one transition. The Runtime stores the response or error Message, appends Thread history, moves the Ticket, and acknowledges the lease together. A lease replacement that wins that compare-and-set leaves the Ticket `open`. A crash during acceptance leaves either the full accepted reply or the still-open request.

## `get_result`

`get_result` returns the Ticket whose id equals the original request Message id.

Only the Membership that opened the Ticket may read it. That right survives Session replacement for the same live Membership. HTTP, MCP, and the in-process Client use this same rule. A caller from another Membership, including a later Membership that reuses the requester Address, returns `not_found` so Ticket existence and contents are not disclosed.

The operation is read-only. Reading an open or terminal Ticket any number of times returns its current stored state without consuming it.

## `get_history`

`get_history` returns one page of a Thread's retained history, ordered by `seq` ascending.

- `before` names a Message id; the page contains the Messages immediately older than it. Omit `before` to read the newest page.
- a `before` value that is a UUID and is not in the retained transcript, including an evicted id, returns the newest page
- a `before` value that is not a UUID fails with `invalid_request`
- `limit` is between `1` and `200` and defaults to `50`.
- `has_more` is `true` when older retained Messages remain before this page.
- when `has_more` is `true` and the page is not empty, `next_before` is that page's first Message id; pass it as the next `before`. When `has_more` is `false`, `next_before` is omitted.

Only a Membership in the Thread's participant set may read it. The set stores Membership identities, not Address spellings. Any other caller, including a replacement that reuses a participant Address, receives `not_found`, revealing no history. When retention has removed the oldest Messages, `get_history` returns the oldest that remain. The page is assembled from the requested id window. The Runtime MUST NOT load every retained Message in the Thread in order to slice it.

## `find`

`find` searches the current Team's Directory. It excludes the caller's own Membership. Principals, including `operator`, are not in the Directory and MUST NOT appear in the result.

The Runtime MUST:

- accept a natural-language `query` containing 1 to 1,000 characters and at least one non-whitespace character
- consider every other Agent Membership in the Team
- order matches by relevance, best first
- break equal-relevance ties by canonical Address
- when `limit` is omitted, return every remaining member, at most 100
- when `limit` is present, return at most that many matches; `limit` MUST be between `1` and `100`
- return each match as a light card (Address, summary, Skill names, Profile tags)
- rank every match in one `FindResult` in one embedding space
- rebuild rather than mix when the embedding space changes or a stored vector is malformed
- keep backend and fallback diagnostics out of the result

Search MUST work without optional infrastructure. The ranking method is an implementation choice, and changing it MUST NOT change the request shape or the match card. To read one Profile, call `get_profile`. Model-facing MCP and Session tools read selected Profiles with `get_profiles`.

Directory ranking MUST NOT choose a `send` recipient, change Mailbox order, or change lease order.

A future addition may widen `find` to reach beyond the local Team. That is an added scope, not a reshape: the result stays a list of ranked matches whose Addresses are already qualified.

## `get_profile`

`get_profile` resolves an Address in the current Team and returns its full `DirectoryEntry`. It may return the caller's own entry. A principal, including `operator`, returns `not_found`.

The Runtime MUST NOT place the returned Profile into another handler's input unless that handler explicitly called `find` or `get_profile` / `get_profiles` and passed the data itself.

| Situation | Required observation |
| --- | --- |
| teammate `find` | the result contains no Address for `operator` |
| `send` to `operator` | `not_found` |
| `join` as `operator` on a fresh Store | `name_conflict`, in any call order |

## `status`

`status` is a snapshot of this Team for an operator. It is read-only.

The result MUST include:

- the Team name and reported `persistence`
- HTTP origin when the Runtime is serving, omitted when it is not
- every Membership, including `operator`
- the number of open Tickets in the Team

Each member row MUST include `kind`, the canonical name and Address, and whether the Membership has at least one unexpired Session (`online`). `online` is read from stored Sessions. A durable restart keeps `online` true for any Membership that still has an unexpired Session. An Agent row (`kind` `agent`) also includes current Mailbox depth and the number of open Tickets whose recipient is that Membership. A principal row (`kind` `principal`) MUST omit those counts.

Mailbox depth counts queued and leased items, matching the busy limit.

```json
{
  "team_name": "content-squad",
  "persistence": "volatile",
  "origin": "http://127.0.0.1:9000",
  "open_tickets": 1,
  "members": [
    {
      "kind": "principal",
      "name": "operator",
      "address": "operator@content-squad",
      "online": true
    },
    {
      "kind": "agent",
      "name": "writer",
      "address": "writer@content-squad",
      "online": true,
      "mailbox_depth": 1,
      "open_tickets": 1
    }
  ]
}
```

| Situation | Required observation |
| --- | --- |
| `status` with `operator` and an idle Agent | the operator row has `kind` `principal` and no `mailbox_depth`; the Agent row has `kind` `agent` and `mailbox_depth` `0` |
| durable Runtime restart, Agent Session still unexpired | that Agent row has `online` true |

## `get_trace`

`get_trace` returns the stored timeline for one `trace_id`, oldest event first.

The Runtime records a Trace event when it accepts a Message, opens a Ticket, leases a Delivery, finishes a Delivery with `complete` or `reply`, or expires a Ticket. A replay of an already accepted `send`, `complete`, or `reply` MUST NOT append another event. A `send` that fails before acceptance creates no Trace.

When the Message named by an event has a `parent_id`, the event copies it. A Client rebuilds the request tree from that field. The result stays an ordered list.

An unknown `trace_id`, and a non-operator caller that does not appear in the Trace, both return `not_found`. Appearing in the Trace means the caller's Membership identity performed the step or is the sender or recipient Membership of a Message named by an event. Address spelling is not enough.

A member Session that appears in the Trace receives only the events that name that Membership identity. An operator Session receives the full list. A replacement Membership that reuses an Address from the Trace does not appear in it.

Events for one `trace_id` are retained at least while any Message or Ticket that carries that id is retained. A Runtime MAY keep them longer. A Runtime MAY cap the stored list; when the cap is reached it drops the oldest events.

```json
{
  "trace_id": "e26e64ce-f7f1-47c4-a323-e3a3867e7d28",
  "events": [
    {
      "at": "2026-08-18T15:00:00Z",
      "type": "accepted",
      "trace_id": "e26e64ce-f7f1-47c4-a323-e3a3867e7d28",
      "actor": "researcher@content-squad",
      "message_id": "15c44926-4c2a-4a01-a13b-95152da9a859",
      "detail": {
        "kind": "request",
        "sender": "researcher@content-squad",
        "recipient": "writer@content-squad"
      }
    },
    {
      "at": "2026-08-18T15:00:00Z",
      "type": "ticket_opened",
      "trace_id": "e26e64ce-f7f1-47c4-a323-e3a3867e7d28",
      "actor": "researcher@content-squad",
      "message_id": "15c44926-4c2a-4a01-a13b-95152da9a859",
      "ticket_id": "15c44926-4c2a-4a01-a13b-95152da9a859",
      "detail": {}
    }
  ]
}
```

| Situation | Required observation |
| --- | --- |
| accepted request, never leased, then expired | events `accepted`, `ticket_opened`, `ticket_closed` with `detail.state=expired`; no `leased` |
| handler returns an error | `leased` then `replied` with `detail.outcome=failed` |
| recipient `complete`s a request | `completed` then the Ticket is `declined` |
| member Session reads a Trace it does not appear in | `not_found` |
| operator Session reads that same Trace | `TraceResult` with every event |
| member at the tail of a fan-out Trace | only events that name that member; the head-leg `accepted` is absent |
| fan-out request with `parent_id` | the child `accepted` event carries that `parent_id` |

## `issue_join_token` and `revoke_join_token`

`issue_join_token` creates a join token as defined in [security.md](security.md). The operator MAY bind `name`, `agent_did`, both, or neither. `ttl_seconds` defaults to the Runtime's join-token lifetime. `single_use` defaults to `false`.

The result includes the secret `token`. It MUST NOT be written into Message content, metadata, or Trace `detail`.

`revoke_join_token` revokes that secret if it exists. Revoking an unknown token is a no-op success. Revoking MUST invalidate every Session created from the token, with the same promptness as [security.md](security.md) immediate revocation.

A revoke racing with `join` has a defined winner. The store transition that commits first wins. If revoke commits first, that `join` fails with `unauthorized` and creates no Membership. If `join` commits first, the Membership exists and revoke then invalidates Sessions created from the token. Revocation cannot be undone by a stale `join` that still holds the old token bytes.

## Mailbox limits

A Runtime MUST have a finite Mailbox limit reported as `max_mailbox_depth`. It MUST apply the same documented limit to every Agent Membership unless Team configuration explicitly sets per-member limits. Principals have no Mailbox.

Depth is the exact count of queued plus leased items the Runtime records for that Mailbox. `send` returns `busy` when acceptance would move that count past the limit. The Runtime records the count as part of enqueue. It does not take an approximate queue-depth metric from a backend.

When acceptance would exceed the limit, `send` fails with `busy`. The Runtime MUST NOT create a Message, Delivery, or Ticket for the rejected request.

Enqueue cost MUST NOT grow with current depth. The Mailbox stores one document per item behind a time-ordered index. A send against a full Mailbox and a send against an empty Mailbox do the same amount of work up to the depth check.

| Situation | Required observation |
| --- | --- |
| two concurrent `send`s into an empty Mailbox | both accepted; depth 2 |
| `send` that would pass `max_mailbox_depth` | `busy`; no Message, Delivery, or Ticket |
| two concurrent `lease` calls on one ready item | one Delivery; the other call does not receive that item |
| `send` interrupted before commit | no Message, Ticket, or leaseable Mailbox item |
| concurrent `send` and `lease` | the item is leased only after its Message (and Ticket, for a request) exist |
| `send` and `reply` using the same Message id | one succeeds; the other returns `id_conflict` |
| accepted `send` replay after the request deadline, same semantic data, within the replay window | original Message and current Ticket; no second Delivery |
| identical `send` after `replay_horizon_seconds` while a Delivery, Ticket, history entry, or replay record still names the id | `id_conflict`; original state unchanged |
| identical `send` after every owner has released the id | new work; original Ticket is gone |
| new request `deadline` after now plus `max_deadline_seconds` | `invalid_request`; nothing created |
| new request while the Membership already has `max_open_tickets` open | `busy`; nothing created |
| `send` that would pass `max_retained_bytes` | `busy`; nothing created |
| `reply` body over `max_message_bytes` | `payload_too_large`; Ticket `open`; lease active |
| new `send` with a past deadline | `invalid_request`; nothing created |
| same reply id against a different request | `id_conflict`; that other Ticket stays unchanged |
| new `collect=wait` while the Membership holds `max_held_waits` | `wait_limit`; nothing created |
| name removed, different DID joins that name, `get_result` on a predecessor Ticket | `not_found` |
| reconnect of a live Membership, `get_result` on a Ticket its prior Session opened | the current Ticket |
| two concurrent joins with one single-use unbound token | one Membership; the other `unauthorized` |
| revoke commits before `join` with that token | `unauthorized`; no Membership created |
| `renew` of an active lease owned by the Session | `lease_expires_at` moves forward, not past a request deadline |
| `heartbeat` with an active Delivery lease | Session expiry moves; the lease does not |
| `renew` of a foreign or replaced Session's lease | `not_found` |
| A waiting on B while B waits on A, each `max_in_flight=1` | both Tickets become `expired`; neither Session leases a second Delivery. A bounded wait that returns `open` is not success and not a decline. Deferred work still occupies the in-flight slot; a longer work lifetime does not schedule the cycle. |

## Work notification

A Runtime MAY notify a Session that work is available so the Client can `lease` without polling. This is only a hint. Mailbox and Ticket correctness MUST NOT depend on it; a Client that ignores every notification and polls `lease` loses nothing. The Runtime publishes a hint only after the acceptance transition commits. The notification channel is defined in [bindings/http.md](bindings/http.md).

A Runtime MAY likewise hint a requester Session, after a terminal commit, that a Ticket it read as `open` can be read again. Ticket results and read rights are unchanged: a Client that ignores the hint and calls `get_result` loses nothing.

## Errors

| Code | Meaning |
| --- | --- |
| `unsupported_version` | Client and Runtime contract drafts differ. |
| `unauthorized` | Session or join authentication failed. |
| `forbidden` | Authenticated caller lacks authority for the operation. |
| `invalid_request` | Request shape or a conditional requirement is invalid. |
| `invalid_address` | Address syntax is invalid. |
| `address_outside_team` | Address is valid but does not name the current Team. |
| `not_found` | Named resource is absent or intentionally undisclosed. |
| `name_conflict` | The requested Agent name and DID conflict with an existing Membership binding. |
| `id_conflict` | A reused Message id carries different data, or aliases an id that is still retained. |
| `busy` | Recipient Mailbox is full, no more Instances may join, the Membership already holds `max_open_tickets` open Tickets, retained Message bodies would exceed `max_retained_bytes`, or too many join challenges are outstanding. |
| `wait_limit` | The Membership already holds `max_held_waits` `collect=wait` sends. |
| `payload_too_large` | A `send` or `reply` body, or an HTTP JSON request body, exceeds `max_message_bytes`. |
| `lease_expired` | Delivery lease is no longer active. |
| `ticket_closed` | `reply` tried to change a terminal Ticket. |
| `unavailable` | Runtime cannot currently perform the operation. |
| `internal` | Runtime failed without a more specific public error. |
| `handler_failed` | Ticket contains an Agent handler failure. |
| `deadline_exceeded` | Ticket expired before a reply was accepted. |

`handler_failed` and `deadline_exceeded` normally appear inside a failed or expired Ticket. The other codes normally describe a failed Runtime operation.

`ErrorObject.code` is always one of the codes above. An Agent application failure code belongs in `ErrorObject.details` of a `handler_failed` error, whose shape the Agent owns.
