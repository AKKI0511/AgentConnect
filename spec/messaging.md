# Messaging

AgentConnect moves immutable Messages through Runtime-owned Mailboxes. A Client handles a Message through a leased Delivery. Reply-expected work is tracked by a Ticket whose id is the request Message id.

Exact structures are in [schema/schema.ts](schema/schema.ts). Runtime operations are in [runtime.md](runtime.md).

## Message

A Message is created only after `send` or `reply` succeeds. The Client supplies the Message `id`; the Runtime sets the verified Addresses, `sender_did`, `created_at`, `trace_id`, and `seq` when `thread_id` is present, then stores the Message as immutable data. A `send` does not make that Message leaseable until that store step commits together with its Ticket, when the Message is a request.

A request or event created by `send` enters the recipient's Mailbox. A response or error created by `reply` resolves the requester's Ticket and enters retained Thread history when the request had a `thread_id`. It does not enter the requester's Mailbox.

Four Message kinds exist:

| Kind | Created by | Meaning |
| --- | --- | --- |
| `request` | `send` | asks the recipient to handle work and expects a reply |
| `event` | `send` | delivers information without a reply |
| `response` | successful `reply` | completes the parent request |
| `error` | failed `reply` | fails the parent request |

`kind` is a closed set. Application-level typing belongs in `content` or `metadata`, not in a custom kind.

A request always expects a reply. It opens a Ticket and ends in a terminal Ticket state. An accepted Request Message always carries a `deadline`. An event never expects a reply and creates no Ticket.

`RequestSendRequest` may omit `deadline`. The Runtime stamps the effective cutoff on the accepted Message and Ticket: a child with an omitted deadline inherits its request parent's absolute deadline; a root request receives `now` plus `work_lifetime_seconds`. A Request Message without a `deadline` is invalid. The stamped value is a cutoff, not a completion estimate.

`sender` and `recipient` on an accepted Message are canonical qualified Addresses. `sender_did` is the verified DID of the sending Membership, copied from the Session at acceptance. It stays on the Message after a later Directory change, Membership removal, or name reuse. A principal, including `operator`, has a DID and `sender_did` carries it. Clients do not set `sender`, `sender_did`, `created_at`, `trace_id`, or `seq` in `SendRequest`.

`content` is any JSON value. Message `metadata` is sender-controlled application data. The Runtime MUST NOT use `metadata` for authentication, routing, leases, Ticket state, or sender attribution.

### Request example

```json
{
  "id": "15c44926-4c2a-4a01-a13b-95152da9a859",
  "sender": "researcher@content-squad",
  "sender_did": "did:key:z6MkmEtU9Z7p7G6vbULDgMk8DXCVqW8rNyLMtd2RrAHjLD3m",
  "recipient": "writer@content-squad",
  "kind": "request",
  "content": {
    "task": "Draft a two-paragraph summary"
  },
  "created_at": "2026-08-18T15:00:00Z",
  "trace_id": "e26e64ce-f7f1-47c4-a323-e3a3867e7d28",
  "deadline": "2026-08-18T15:10:00Z",
  "thread_id": "4364a17f-80af-4db8-93e2-6ab85d174a20",
  "seq": 1
}
```

A Request Message without a `deadline` is invalid. The Runtime fills an omitted send `deadline` before the Message exists.

## Message identity and relationships

Every Message id is an RFC 9562 UUID and is unique within the Team. The Client proposes the id on `send` and on `reply`. The Runtime stores that value as the accepted Message id, or rejects the operation. It does not mint a different id. The id has three jobs:

- it identifies the immutable Message
- it is the idempotency key for `send` or `reply`
- for a request, it is also the Ticket id

`parent_id` names the Message this one replies to or continues. The field is singular, so the Message relation is a tree:

- a response or error MUST use the request Message id
- a follow-up in the same Thread MAY name a prior Message in that Thread
- a send that creates a new Thread MAY name an authorized parent from another Thread so the child copies that parent's `trace_id`

A Message produced from several answers names one of those Messages as `parent_id`. Other answers in the same operation share that `trace_id`. Trace membership groups the operation. It does not record which subset of answers a later Message consumed. The reconstructible relation is one parent plus operation-wide correlation.

`thread_id` groups related Messages. It does not replace `parent_id`:

- `thread_id` answers which conversation contains this Message
- `parent_id` answers which Message this one replies to or continues

`trace_id` correlates one causal operation. The Runtime assigns it:

- a Message with a `parent_id` copies the parent Message's `trace_id`
- a `reply` copies the request Message's `trace_id`
- any other Message receives a fresh `trace_id`

### Thread versus trace

A Message carries both a `thread_id` and a `trace_id` because they group it along different axes, and both are useful to a handler.

- `thread_id` is the **conversation**: an id shared by a fixed participant set across every turn. It decides retained history and what a handler sees, and one conversation lasts across many separate exchanges over time.
- `trace_id` is one **causal operation**: a root Message and everything it causes, even across different conversations and different Agents. It answers "show me everything that happened because of this one request," which is what `get_trace` reconstructs.

They coincide in the simple case and diverge the moment work fans out:

> `researcher` asks `writer` in conversation `T1`; that request opens trace `X`. To answer, `writer` asks `editor` in a new conversation `T2`; because that request is caused by the first, it copies trace `X` while living in thread `T2`, so trace `X` now spans `T1` and `T2`. Later `researcher` asks `writer` something unrelated in `T1`, opening trace `Y`. One Thread holds several traces, and one trace spans several Threads.

So `thread_id` groups history for the participants, `trace_id` groups a debugging timeline for one operation, and `parent_id` is the reply or continuation target. A Delivery's Message carries `thread_id` and `trace_id` so a handler knows both which conversation it is in and which operation it serves. A Ticket carries both: `thread_id` so the requester can continue the conversation from the result alone, and the request's `trace_id` so `get_result` can feed `get_trace` after Session replacement, including when the Ticket has no stored response.

`get_trace` reconstructs that timeline as `TraceEvent` values, in the order the Runtime recorded them. Event `type` is one of `accepted`, `ticket_opened`, `leased`, `completed`, `replied`, and `ticket_closed`. `completed` is a `complete` that finished the Delivery. `ticket_closed` is recorded when a Ticket expires without a `reply` or `complete`. When the Message named by an event has a `parent_id`, the event copies it so a Client can draw the request tree from the list.

The Runtime assigns a per-Thread sequence on acceptance. That sequence is not a global order. It is scoped to one Thread, which already has a fixed participant set and is already a serialization point. There is no total order across a Mailbox, which is what lets a Mailbox be partitioned for scale.

## Message size

The Runtime reports `max_message_bytes` in `JoinResult`. That budget applies to every Message-producing request body, measured as UTF-8 JSON:

- `send` of a request or event
- `reply` with `outcome=completed` or `outcome=failed`, including error content

A body over that size fails with `payload_too_large` and creates no Message. An oversized `send` also creates no Delivery or Ticket. An oversized `reply` leaves the request Ticket `open` and the Delivery lease active, so the Client can retry with a smaller body.

HTTP bindings MUST reject a request whose `Content-Length` exceeds `max_message_bytes` before reading the rest of the body. When `Content-Length` is absent, the Runtime stops reading after `max_message_bytes` bytes. That ingress bound applies to every JSON request body, not only `send`.

## Sending and collecting

A request always expects a reply. How the sender collects that reply is a property of the `send` call and is not stored on the Message; the recipient never observes it.

A request selects one `collect` strategy:

| `collect` | Ticket | Result of `send` |
| --- | --- | --- |
| `wait` | yes | accepted Message plus current Ticket; `send` stays open until the Ticket is terminal or `wait_hold_seconds` elapses |
| `ticket` | yes | accepted Message plus current Ticket, returned immediately |

An event creates no Ticket and returns the accepted Message. Any other `collect` value is `invalid_request` and creates nothing.

`wait` changes how long `send` stays open. It does not change the underlying Message, Delivery, or Ticket. Runtime `send`, Client `ask`, and MCP `ask` share this hold. None of them polls past `wait_hold_seconds` to force a terminal Ticket.

The Runtime reports `wait_hold_seconds` in `JoinResult`. `send` with `collect=wait` stays open until the first of:

- the Ticket becomes terminal
- `wait_hold_seconds` elapses after this `send` call

The work `deadline` is separate. Ending the hold returns the current Ticket and does not end accepted work.

The Runtime wakes that `send` when the Ticket becomes terminal. It does not poll the Ticket while the hold remains. An early timer wakeup is not a result; the Runtime re-checks and returns only when the Ticket is terminal, the hold has elapsed, or the work deadline has expired the Ticket.

When the hold elapses and the Ticket is still `open`, `send` returns that Ticket. The caller then uses `get_result` with the request Message id. A caller that loses its connection during `wait` does the same. A Client MAY wait longer by reading that Ticket again until it is terminal. Such a wait is local to the Client: it sends nothing new, holds no `max_held_waits` slot, and neither extends nor shortens the work deadline. A `ticket_ready` hint on the Session event stream may tell it when to read; `get_result` remains the only source of the result.

`JoinResult.limits.max_held_waits` caps how many `collect=wait` sends one Membership may hold at once. A new `send` with `collect=wait` past that cap fails with `wait_limit` and creates nothing. `busy` remains the Mailbox-full error.

`ticket` returns immediately even if the recipient has already replied. The returned Ticket may therefore be `open` or terminal. That is the same `TicketedSendResult` wrapper as an elapsed `wait` hold. Read completion from `ticket.state`, not from the wrapper.

## Delivery

A Delivery is one attempt to handle a Message. It contains:

- the immutable Message
- an exclusive `lease_id`
- the lease expiry
- the attempt number
- a bounded recent window of the Message's Thread history, as Message bodies by default, or as Message ids when the Session joined with `delivery_history=ids`
- a flag stating whether that window is the complete history
- for `stateful_threads` Memberships, an optional `previous_message_id` naming the last finalized incoming head for this receiving Membership incarnation and Thread (omitted on first use, unthreaded Deliveries, stateless Memberships, or when continuity is unknown)

The first attempt is `1`. Every recovery after lease release or expiry increments it. The Message id never changes across attempts.

### Delivery example

```json
{
  "lease_id": "f5f3ae7a-45a2-420d-992f-45812cf3018a",
  "lease_expires_at": "2026-08-18T15:02:00Z",
  "attempt": 1,
  "message": {
    "id": "15c44926-4c2a-4a01-a13b-95152da9a859",
    "sender": "researcher@content-squad",
    "sender_did": "did:key:z6MkmEtU9Z7p7G6vbULDgMk8DXCVqW8rNyLMtd2RrAHjLD3m",
    "recipient": "writer@content-squad",
    "kind": "request",
    "content": {
      "task": "Draft a two-paragraph summary"
    },
    "created_at": "2026-08-18T15:00:00Z",
    "trace_id": "e26e64ce-f7f1-47c4-a323-e3a3867e7d28",
    "deadline": "2026-08-18T15:10:00Z",
    "thread_id": "4364a17f-80af-4db8-93e2-6ab85d174a20",
    "seq": 1
  },
  "history": [],
  "history_complete": true
}
```

### Delivery guarantee

Within the Runtime's reported persistence boundary, an accepted Message is offered for handling at least once unless its reply deadline expires first. A `volatile` Runtime may lose pending work only when its process exits. Delivery is pull-based and lease-protected:

- one active lease grants one Session exclusive handling rights
- another Session cannot receive the same Delivery while the lease is valid
- expiry or Session loss may create another attempt
- Clients MUST treat repeated attempts with the same Message id as the same work

When several Instances share a Membership, they pull from one Mailbox and each Delivery is leased to exactly one Instance. Consecutive turns of one Thread MAY land on different Instances. Conversation state belongs to the retained Thread transcript, not to an Instance. A handler that needs earlier turns reads `history` on the Delivery and pages the rest with `get_history`. Working memory that lives only in one running copy is lost if another Instance handles the next turn.

When a Membership joins with `stateful_threads: true`, the Runtime schedules ordered incoming work before leasing:

- Serialization is scoped to one receiving Membership incarnation and one Thread. Different Threads for the same Membership, different recipients in the same Thread, and unthreaded Messages remain independently eligible for concurrent leasing up to each Session's `max_in_flight`.
- Only the oldest unfinished incoming Message per Thread (in accepted `seq` order) competes for a lease. At most one active lease exists per `(receiving Membership incarnation, Thread)` across all Instances.
- A deferred reply keeps the Thread head and its Session capacity obligation until a terminal outcome or lost lease.
- A retry of an unfinished head keeps its place ahead of later Messages in that Thread. A terminal outcome (`reply`, `complete`, or Ticket expiry) promotes the next pending Message in that Thread to the ready tail and records the finalized incoming head as `previous_message_id` for the recipient's next Delivery in that Thread (omitted on first use, unthreaded work, or gaps/uncertainty).
- Total Mailbox depth (`max_mailbox_depth`) continues to count queued, blocked, deferred, and leased items alike.

At-least-once handling means side effects inside an Agent can repeat. An Agent that performs external side effects SHOULD make them idempotent using the Message id.

## Handler outcome

A Client maps a handler outcome according to the delivered Message:

| Delivered Message and outcome | Runtime operation | Ticket effect |
| --- | --- | --- |
| request returns content | `reply` with `outcome=completed` | `completed` |
| request is declined | `complete` | `declined` |
| request raises a safe error | `reply` with `outcome=failed` | `failed` |
| event finishes | `complete` | no Ticket exists |

Declining is a first-class, benign outcome. A recipient may read a request and choose not to answer, the way a person ignores a message that does not warrant a reply. The Ticket becomes `declined`, which is explicit to the requester and is not a failure. A Client declines by calling `complete` on a request Delivery, so an SDK that maps a handler returning nothing to `complete` produces `declined`. This draft does not carry a decline reason. A recipient that wants the requester to see why SHOULD reply with that explanation or fail with a safe message. To answer with deliberately empty content instead, the Client replies with `outcome=completed` and `content=null`.

A handler failure becomes an `ErrorObject` with `code=handler_failed`. The default Client mapping MUST use a short generic message. It MUST NOT copy an exception string, stack trace, or secret into the requester's Ticket. Diagnostic text MAY be written to a local log. An Agent that wants the requester to see a specific phrase uses an explicit fail with that phrase. An Agent application failure code belongs in that object's `details`, not in `code`.

## Ticket

A Ticket is the requester's durable result record. Its `id` equals the request Message id. The recipient does not own or read it.

Ticket states are closed and exhaustive:

| State | Required data | Terminal |
| --- | --- | --- |
| `open` | no response or error | no |
| `completed` | one response Message | yes |
| `failed` | one `ErrorObject` | yes |
| `expired` | `ErrorObject` with `code=deadline_exceeded` | yes |
| `declined` | none; the recipient chose not to answer | yes |

The only state transitions are:

```text
open -> completed
open -> failed
open -> expired
open -> declined
```

`declined` and `expired` both mean no answer, and they differ in intent: `declined` is the recipient's deliberate choice not to respond, while `expired` is the deadline passing, whether or not anyone handled the request.

A terminal Ticket MUST NOT reopen or replace its stored result.

`updated_at` initially equals `created_at`. It changes when the Ticket becomes terminal and whenever `late_reply_count` changes. A terminal outcome is immutable even though those observation fields may change.

The first accepted reply wins. Idempotent replay of that same reply returns the stored result and does not count as another reply. A distinct later reply tied to a retained Delivery for the same recipient, or such a reply racing with expiry:

- does not change the Ticket
- increments `late_reply_count`
- fails the `reply` operation with `ticket_closed`

`get_result` is repeatable. Reads with no intervening state transition or late reply return identical data while the Ticket is retained.

### Ticket retention and replay horizon

An open Ticket, the request Message it names, the send replay record for that id, and any Thread Messages needed to resolve it MUST remain readable until at least the Ticket `deadline`. A Runtime MUST NOT evict that data because a generic retention interval elapsed while the Ticket is still `open`.

`JoinResult.limits.replay_horizon_seconds` is the documented interval after an obligation ends during which an identical retry returns the original result:

- for a request, the obligation ends when the Ticket becomes terminal. The Runtime retains the Ticket, request Message, response or error Message, and send/reply/complete replay records until the later of the Ticket `deadline` and that interval after the terminal transition
- for an event, the obligation ends at acceptance. The Runtime retains the send replay record for that interval after `created_at`

`get_result` returns `not_found` only after that retention ends. An identical `send`, `reply`, or `complete` retry within the window returns the original result even after the request deadline.

After the window the Runtime MAY delete replay records. Duplicate protection is guaranteed for that finite window. A later `send` with that id is new work only when no Delivery, Ticket, Thread history entry, or replay record still names it. While any of those remain, reuse fails with `id_conflict`. Once every owner has released the id, the Runtime does not keep a tombstone. Ordinary Clients use a fresh id for new work.

Count and age limits on Thread history apply only to Messages that are not queued or leased, that no Ticket still needs, and that are not required by a live replay record.

Removing an id from a Thread's id list is not enough. The Runtime MUST delete the Message body once no live Delivery, Ticket, replay record, or remaining Thread entry owns it. A failed cleanup write MUST NOT be treated as success; the Runtime retries or leaves the index entries so a later sweep can finish the reclaim.

### Completed Ticket example

```json
{
  "id": "15c44926-4c2a-4a01-a13b-95152da9a859",
  "requester": "researcher@content-squad",
  "recipient": "writer@content-squad",
  "thread_id": "4364a17f-80af-4db8-93e2-6ab85d174a20",
  "state": "completed",
  "created_at": "2026-08-18T15:00:00Z",
  "updated_at": "2026-08-18T15:00:08Z",
  "deadline": "2026-08-18T15:10:00Z",
  "late_reply_count": 0,
  "trace_id": "e26e64ce-f7f1-47c4-a323-e3a3867e7d28",
  "response": {
    "id": "2f45a4a6-9bbf-4f7b-bb8a-451a7285bf22",
    "sender": "writer@content-squad",
    "sender_did": "did:key:z6MkhaXgBZDvotDkL5257faiztiGiC2QtKLGpbnnEGta2doK",
    "recipient": "researcher@content-squad",
    "kind": "response",
    "content": "Draft complete.",
    "created_at": "2026-08-18T15:00:08Z",
    "trace_id": "e26e64ce-f7f1-47c4-a323-e3a3867e7d28",
    "parent_id": "15c44926-4c2a-4a01-a13b-95152da9a859",
    "thread_id": "4364a17f-80af-4db8-93e2-6ab85d174a20",
    "seq": 2
  }
}
```

## Thread and history

A Thread is an opaque UUID shared by related Messages among a fixed participant set. The set contains one or more Membership identities. The first accepted Message using a `thread_id` creates the Thread and seeds the set from the sending and receiving Memberships. Later Messages may travel only among those Memberships. A send that names a sender or recipient outside the set fails with `forbidden` and reveals no history.

This draft never adds a Membership after creation. A two-party Thread stays two-party because it is seeded from two Memberships. A later Membership that reuses a participant Address is not in the set.

A sender may name only a parent Message it was authorized to receive or created itself. A missing or unauthorized parent returns `not_found`.

When `parent_id` and `thread_id` are both present:

- if the parent already belongs to that Thread, the send continues the Thread
- if the parent belongs to another Thread, the send is allowed only when this `thread_id` does not yet exist. The new Thread is seeded from this send's sender and recipient. The parent's participants are not added. Naming that parent does not grant `get_history` on the parent's Thread
- if the parent belongs to another Thread and this `thread_id` already exists, the send returns `invalid_request`

An unthreaded send MAY still name an authorized parent. It copies `trace_id` and does not join the parent's Thread.

A child request MUST NOT use a `deadline` later than a request parent. The Runtime rejects that send with `invalid_request`. An event parent has no deadline to copy.

```json
{
  "id": "9a1b2c3d-4e5f-4678-9abc-def012345678",
  "recipient": "editor",
  "kind": "request",
  "content": "tighten the draft",
  "collect": "ticket",
  "deadline": "2026-08-18T15:10:00Z",
  "thread_id": "7b8c9d0e-1f2a-4b3c-8d4e-5f6a7b8c9d0e",
  "parent_id": "15c44926-4c2a-4a01-a13b-95152da9a859"
}
```

That send is the `writer` → `editor` hop in the T1/T2 example above. `editor` cannot `get_history` on T1.

On acceptance the Runtime assigns `seq`, an integer that starts at `1` for the first Message in the Thread and increases by one for each later Message, including a response or error. `seq` is present exactly when `thread_id` is present. Two Messages accepted in the same tick still receive distinct values in acceptance order.

### Delivered history window

A Delivery carries a bounded recent window of its Thread, not the whole transcript:

- `history` contains Messages accepted before the delivered Message, or is empty when the Session asked for ids
- when the Session joined with `delivery_history=ids`, `history_ids` contains those earlier Message ids in the same order and `history` is `[]`
- it is ordered by `seq` ascending
- it excludes the currently delivered Message
- it holds at most `delivery_history_limit` Messages, reported in `JoinResult`
- a window of Message bodies MUST NOT exceed `max_message_bytes` in UTF-8 JSON; the Runtime drops oldest Messages from the window until both caps hold
- an ids window is capped by count only
- `history_complete` is `true` when the window already contains every earlier retained Message
- an empty complete history is `[]` with `history_complete=true`, and `history_ids` omitted or `[]`

Whichever cap is hit first truncates a bodies window. `history_complete` is `false` when either cap dropped earlier Messages. An ids window is truncated only by `delivery_history_limit`.

`delivery_history` is declared at `join` and defaults to `bodies`. A Session that pages history itself can set `ids` and avoid copying Message bodies it will discard.

This keeps every Delivery bounded no matter how long a Thread grows.

### Reading older history

`get_history` pages the retained Thread transcript. A participant reads a page of Messages older than a cursor, ordered by `seq` ascending, and `has_more` states whether older retained Messages remain. When `has_more` is true, `next_before` is the Message id to pass as the next `before`; it equals the first Message id on this page. When `has_more` is false, `next_before` is omitted. Only a Membership in the Thread's participant set may read its history; a non-participant, including a replacement that reuses a participant Address, receives `not_found`.

`before` is a Message id. Omit it to read the newest page.

- a well-formed UUID that is missing from the retained transcript, including one retention has removed, is treated as "return the newest page"
- a value that is not a UUID fails with `invalid_request`

The Runtime MAY limit Thread retention by age or Message count. It MUST document the limit. It MUST NOT drop a Message that an open Ticket, a live Delivery, or a live replay record still needs. When retention has removed the oldest Messages, `get_history` returns the oldest that remain and MUST NOT fabricate the missing ones. Dropping an id from the Thread also deletes that Message body unless another owner still holds it.

`get_history` reads only the requested page. It MUST NOT load the whole transcript in order to slice it. A Delivery that joined with `delivery_history=ids` MUST NOT load Message bodies to build `history_ids`. Thread append MUST NOT enumerate every retained Message in the Team.

The current draft defines grouping, the delivered window, and paged retrieval. It does not define an explicit Thread object or a close operation; a Thread ends by retention.

## Behavioral vectors

These vectors are normative summaries. An implementation test may express them in any test framework.

| Situation | Required observation |
| --- | --- |
| same `send` id, same request | original Message and current Ticket; one Delivery only |
| same `send` id, changed content | `id_conflict`; original state unchanged |
| same `send` id after the original deadline, same semantic data, within the replay window | original Message and current Ticket |
| new `send` with a past deadline | `invalid_request`; no Message, Delivery, or Ticket |
| same reply id, same target request and outcome | original reply result; Ticket unchanged |
| same reply id against a different request | `id_conflict`; that other Ticket stays unchanged |
| `send` body over `max_message_bytes` | `payload_too_large`; no Message, Delivery, or Ticket |
| `reply` body over `max_message_bytes` | `payload_too_large`; Ticket stays `open`; lease stays active |
| HTTP JSON body with `Content-Length` over `max_message_bytes` | `413` / `payload_too_large` before the rest of the body is read |
| default handler exception | Ticket `failed` with `handler_failed`; message is generic; exception text is not on the Ticket |
| identical `send` after `replay_horizon_seconds` while a Delivery, Ticket, history entry, or replay record still names the id | `id_conflict`; original Thread and bodies unchanged |
| identical `send` after every owner has released the id | new work; original Ticket is `not_found` |
| new request `deadline` after now plus `max_deadline_seconds` | `invalid_request`; nothing created |
| new request while the Membership already has `max_open_tickets` open | `busy`; nothing created |
| Session disconnect with open Ticket | Ticket remains readable; Message becomes leaseable again if unfinished |
| lease expires | next attempt has the same Message id and a higher `attempt` |
| reply copies request `trace_id` | response and request share one `trace_id` |
| two replies race | one terminal result; loser receives `ticket_closed`; `late_reply_count` increases |
| `1` / `1.0` / `1e0` in `content` on replay | same Message; not `id_conflict` |
| `collect=wait` while the Membership already holds `max_held_waits` | `wait_limit`; no Message, Delivery, or Ticket |
| Session joined with `delivery_history=ids` | Delivery `history` is `[]`; `history_ids` lists earlier Message ids |
| `collect=ticket` while the recipient has not replied | `send` returns `status=ticketed` with an `open` Ticket |
| `collect=wait` hold elapses while the Ticket is `open` | `send` returns `status=ticketed` with that Ticket; `get_result` still reads it |
| deadline wins a race | Ticket is `expired`; later reply cannot replace it |
| `get_result` twice with no intervening write | identical stored Ticket |
| request declined via `complete` | Ticket `declined`; not a failure |
| reply with `content=null` | Ticket `completed` with null content |
| `complete` for an event | Delivery finished; no Ticket |
| request without `deadline` or `collect` | `invalid_request`; no Message, Delivery, or Ticket |
| Client includes `seq` on send | `invalid_request` |
| unthreaded Message | `seq` is absent |
| Message with `thread_id` and no `seq` | invalid |
| Message with `seq` and no `thread_id` | invalid |
| two Messages in one Thread with the same `created_at` | ordered by `seq`; the earlier accepted Message has the smaller `seq` |
| a follow-up produced from several answers | one `parent_id`; those answers share the follow-up's `trace_id`; trace membership does not identify which answers were consumed |
| new Thread with an authorized parent from another Thread | child copies `trace_id`; child participants cannot `get_history` the parent Thread |
| existing Thread with a parent from another Thread | `invalid_request` |
| unauthorized `parent_id` | `not_found`; no history revealed |
| child request `deadline` after a request parent's `deadline` | `invalid_request`; nothing created |
| Thread longer than the window | Delivery `history_complete=false`; `get_history` pages the remainder |
| Thread window exceeds `max_message_bytes` | Delivery `history` truncated by size; `history_complete=false` |
| `get_history` for a non-participant | `not_found`; no history revealed |
| `get_history` page with `has_more` true | `next_before` equals the first Message id on that page |
| `get_history` page with `has_more` false | `next_before` omitted |
| `get_history` `before` a well-formed UUID not in the retained transcript | newest page; same shape as omitting `before` |
| `get_history` `before` a non-UUID | `invalid_request` |
| open Ticket whose deadline has not passed | `get_result` returns the Ticket after `replay_horizon_seconds` would have elapsed |
| Thread count trim with queued or leased Messages over the limit | those bodies stay; later `lease` still delivers them |
| Thread count trim of ids no Delivery, Ticket, or replay record still needs | those Message bodies are gone; `get_history` does not return them |
| `send` that would pass `max_retained_bytes` | `busy`; nothing created |
| `complete` retry after `replay_horizon_seconds` while the Ticket `deadline` has not passed | original declined Ticket |
| failed reply after Ticket retention ends | the error Message, reply replay, and byte reservation are gone |
| unthreaded event completed after its send replay ended | Message body and byte charge are gone |
| unthreaded event completed while send replay remains | body stays until that replay ends |
| threaded event after send replay ends and complete | body stays; `get_history` still returns it |
| two Instances handle consecutive turns of one Thread | each Delivery is leased to one Instance; the later Delivery's `history` contains the earlier turn |
| another Membership submits a retained `lease_id` | `not_found`; no Delivery or Ticket state changes |
| unknown `collect` | `invalid_request`; nothing created |
| send that would add a third Membership to an existing Thread | `forbidden` |
| name removed, different DID joins that name, `get_history` on a predecessor Thread | `not_found` |
| operator `send`, delivered `sender_did` | the operator Membership DID |
