/**
 * AgentConnect public structures.
 *
 * This file is the structural source of truth. The surrounding Markdown owns
 * behavior and state transitions. Generate schema.json with `npm run generate`.
 *
 * Only data that crosses a Runtime boundary belongs here. Runtime storage,
 * Agent implementation objects, and transport internals do not.
 *
 * Stability: this is a pre-1.0 draft. Any part of it may change without a
 * compatibility guarantee until the contract freezes at 1.0. A Runtime and its
 * Clients ship together and must implement the same draft.
 */

/** Exact AgentConnect specification version. */
export type SpecVersion = "1.0.0-draft";

/**
 * UTC RFC 3339 timestamp with a trailing `Z`.
 * Example: `2026-08-18T15:00:00Z`.
 * @format date-time
 * @pattern ^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$
 */
export type Timestamp = string;

/**
 * RFC 9562 UUID used for Messages, Threads, leases, traces, and Instances.
 * @format uuid
 * @pattern ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$
 */
export type Uuid = string;

/**
 * Agent name input. Length 1 to 63. The Runtime canonicalizes ASCII uppercase
 * to lowercase; `-` and `_` are allowed only between alphanumeric characters.
 * @pattern ^[A-Za-z0-9](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9])?$
 */
export type AgentName = string;

/**
 * Lowercase Team name and valid DNS label. Length 1 to 63.
 * @pattern ^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$
 */
export type TeamName = string;

/**
 * Agent Address accepted by the grammar in addressing.md. The location, when
 * present, is one or more dot-separated DNS labels. The Runtime canonicalizes
 * ASCII uppercase to lowercase.
 * Examples: `writer`, `writer@content-squad`, `writer@legal.acme.com`.
 * @maxLength 317
 * @pattern ^[A-Za-z0-9](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9])?(?:@(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*)?$
 */
export type Address = string;

/**
 * Canonical Address stored in Runtime-owned output. Both parts are lowercase
 * and the location is always present. The location is one or more
 * dot-separated DNS labels, so this type already represents a remote Address
 * such as `writer@legal.acme.com`. A single-Team Runtime only ever emits a
 * single-label location equal to its own Team name.
 * @maxLength 317
 * @pattern ^[a-z0-9](?:[a-z0-9_-]{0,61}[a-z0-9])?@(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$
 */
export type QualifiedAddress = string;

/**
 * Agent-owned `did:key` identity backed by an Ed25519 public key.
 * @format uri
 * @pattern ^did:key:z[1-9A-HJ-NP-Za-km-z]+$
 */
export type AgentDid = string;

/**
 * Opaque non-empty bearer credential returned by join.
 * @minLength 1
 */
export type SessionToken = string;

/** Any value representable in JSON. */
export type JsonValue =
  | string
  | number
  | boolean
  | null
  | JsonValue[]
  | { [key: string]: JsonValue };

/** JSON object with application-defined keys. */
export type JsonObject = { [key: string]: JsonValue };

/**
 * How a Runtime survives process exit. `durable` means a Runtime process
 * restart recovers retained store data. Redis server crash and replica
 * failover are deployment configuration, not this value.
 */
export type PersistenceMode = "volatile" | "durable";

/**
 * How a Session wants Thread history attached to each Delivery.
 *
 * - `bodies`: include earlier Message objects (the default).
 * - `ids`: include only earlier Message ids. The Agent pages bodies with
 *   `get_history`.
 */
export type DeliveryHistoryForm = "bodies" | "ids";

/**
 * How the sender collects the result of a request. It is a choice made on
 * the `send` call and is not stored on the immutable Message; the recipient
 * never observes it. Every request send carries `collect` and opens a
 * Ticket. The send may omit `deadline`; the accepted Request Message always
 * carries the effective cutoff the Runtime stamped. An event is the
 * fire-and-forget kind and names neither.
 *
 * - `wait`: keep `send` open until the Ticket is terminal or `wait_hold_seconds` elapses, then return the current Ticket. That Ticket may still be `open`.
 * - `ticket`: return the current Ticket immediately. That Ticket may be `open` or already terminal.
 */
export type CollectMode = "wait" | "ticket";

/** Membership kind reported by `status`. */
export type MembershipKind = "agent" | "principal";

/** Closed set of Ticket states. */
export type TicketState =
  | "open"
  | "completed"
  | "failed"
  | "expired"
  | "declined";

/**
 * Well-known public error codes. `ErrorObject.code` is this closed set. An
 * Agent application failure code belongs in `ErrorObject.details`.
 */
export type ErrorCode =
  | "unsupported_version"
  | "unauthorized"
  | "forbidden"
  | "invalid_request"
  | "invalid_address"
  | "address_outside_team"
  | "not_found"
  | "name_conflict"
  | "id_conflict"
  | "busy"
  | "wait_limit"
  | "payload_too_large"
  | "lease_expired"
  | "ticket_closed"
  | "unavailable"
  | "internal"
  | "handler_failed"
  | "deadline_exceeded";

/**
 * Lowercase discovery label.
 * @pattern ^[a-z0-9](?:[a-z0-9_-]{0,30}[a-z0-9])?$
 */
export type Tag = string;

/**
 * Short natural-language example of using a Skill. Examples are illustrative
 * text, not typed contracts, because a request to an Agent is free-form
 * `content`, not a call against a declared signature.
 * @minLength 1
 * @maxLength 500
 * @pattern \S
 */
export type SkillExample = string;

/**
 * One thing an Agent claims it can do, described in natural language.
 *
 * A Skill has no input or output schema. An Agent is addressed as one
 * conversational participant; a caller describes the work in `content` and does
 * not target a typed Skill signature. Skills exist to make discovery specific
 * and to render an Agent's abilities to a reader, not to define an RPC surface.
 */
export interface Skill {
  /**
   * Stable lowercase identifier, unique within the Profile. It is not an
   * Address or a Runtime operation name.
   * @pattern ^[a-z0-9](?:[a-z0-9_-]{0,61}[a-z0-9])?$
   */
  name: string;
  /**
   * Direct description of what the Skill does.
   * @minLength 1
   * @maxLength 1000
   * @pattern \S
   */
  description: string;
  /**
   * Concrete natural-language examples used for discovery and reader
   * understanding.
   * @maxItems 10
   */
  examples?: SkillExample[];
  /**
   * Optional lowercase labels scoped to this Skill. They appear only on the
   * full Profile, not on the light DirectoryMatch card.
   * @maxItems 20
   * @uniqueItems true
   */
  tags?: Tag[];
}

/**
 * Discovery information for an Agent.
 *
 * A Profile describes what one participant can do, the way a short bio
 * describes a person. Identity, name, Address, presence, and Session data do
 * not belong here; the DirectoryEntry owns identity and addressing.
 */
export interface AgentProfile {
  /**
   * Short description used on the light DirectoryMatch card.
   * @minLength 1
   * @maxLength 200
   * @pattern \S
   */
  summary: string;
  /**
   * Longer optional explanation of suitable work and boundaries. Present on
   * the full Profile from `get_profiles`, not on the light `find` card.
   * @minLength 1
   * @maxLength 2000
   * @pattern \S
   */
  description?: string;
  /**
   * One or more Skills. Names must be unique within this array.
   * @minItems 1
   * @maxItems 50
   */
  skills: Skill[];
  /**
   * Lowercase discovery labels for the Agent as a whole. They appear on the
   * light DirectoryMatch card. Duplicate tags are invalid.
   * @maxItems 20
   * @uniqueItems true
   */
  tags?: Tag[];
}

/**
 * Public failure data. Runtime errors and Agent handler failures share this
 * shape so Clients can handle them consistently.
 */
export interface ErrorObject {
  /**
   * Well-known ErrorCode. An Agent application failure code belongs in
   * `details` of a `handler_failed` error, whose shape the Agent owns.
   */
  code: ErrorCode;
  /**
   * Safe human-readable explanation.
   * @minLength 1
   * @maxLength 2000
   * @pattern \S
   */
  message: string;
  /** Optional structured data safe to reveal to the requester. */
  details?: JsonObject;
  /** Whether repeating the failed action may succeed without changing input. */
  retryable?: boolean;
}

/** Error stored by an expired Ticket. */
export interface DeadlineExceededError extends ErrorObject {
  /** Fixed code for deadline expiry. */
  code: "deadline_exceeded";
}

/**
 * Fields shared by every accepted Message.
 *
 * `id` is proposed by the Client on `send` and `reply`. After acceptance it
 * is the stored Message id and the idempotency key. The Runtime does not
 * mint a different id. It enforces uniqueness and replay equality, and it
 * sets the canonical Addresses, `sender_did`, `created_at`, `trace_id`, and
 * `seq` when `thread_id` is present. A Client cannot set those Runtime-owned
 * fields. MCP `ask` and `tell` generate the id in the Client-equivalent
 * binding, then send it the same way.
 */
export interface MessageBase {
  /**
   * Immutable Message id and idempotency key. Client-proposed on `send` or
   * `reply`, then stored unchanged when the Runtime accepts the Message.
   */
  id: Uuid;
  /** Canonical qualified Address set by the Runtime. */
  sender: QualifiedAddress;
  /**
   * Verified DID of the sending Membership, copied from the authenticated
   * Session at acceptance. It is not looked up later from the Directory. A
   * principal, including `operator`, has a DID and this field carries it.
   */
  sender_did: AgentDid;
  /** Canonical qualified Address set by the Runtime. */
  recipient: QualifiedAddress;
  /** Runtime acceptance time. */
  created_at: Timestamp;
  /**
   * Correlation id shared by every Message in one causal exchange. The Runtime
   * assigns a new value to a root Message and copies it onto every Message
   * caused by it, so one `trace_id` reconstructs a whole timeline.
   */
  trace_id: Uuid;
  /** Optional Thread grouping id. */
  thread_id?: Uuid;
  /**
   * Message this one replies to or continues. Singular: the Message relation
   * is a tree. A response or error MUST name the request. A follow-up in the
   * same Thread MAY name a prior Message in that Thread. A send that creates
   * a new Thread MAY name an authorized parent from another Thread so the
   * child copies `trace_id`. A result merged from several answers names one
   * parent. Shared `trace_id` correlates the operation; it does not record
   * which subset of answers were consumed.
   */
  parent_id?: Uuid;
  /**
   * Position of this Message in its Thread, assigned on acceptance. Present
   * exactly when `thread_id` is present. The first accepted Message in a
   * Thread is `1`. Each later Message, including a response or error,
   * receives the next integer. History, the delivered window, and `before`
   * cursors order by this value, not by `created_at`. A Message with
   * `thread_id` and no `seq`, or `seq` and no `thread_id`, is invalid. The
   * generated JSON Schema encodes that with a oneOf on each Message kind.
   * @minimum 1
   * @multipleOf 1
   */
  seq?: number;
}

/**
 * Request that always expects a reply. It carries a `deadline`, opens a
 * Ticket, and ends in a terminal Ticket state. Fire-and-forget work is an
 * `event`.
 */
export interface RequestMessage extends MessageBase {
  /** Identifies work sent to an Agent. */
  kind: "request";
  /** Sender-controlled work input. */
  content: JsonValue;
  /** Sender-controlled application data. Never used for Runtime decisions. */
  metadata?: JsonObject;
  /** Absolute time after which an open Ticket expires. */
  deadline: Timestamp;
}

/** Information sent without a reply or Ticket. */
export interface EventMessage extends MessageBase {
  /** Identifies information sent without a Ticket. */
  kind: "event";
  /** Sender-controlled event data. */
  content: JsonValue;
  /** Sender-controlled application data. Never used for Runtime decisions. */
  metadata?: JsonObject;
}

/** Message kind stored in a Membership Mailbox and eligible for Delivery. */
export type MailboxMessage = RequestMessage | EventMessage;

/** Successful reply created by the Runtime. */
export interface ResponseMessage extends MessageBase {
  /** Identifies a successful reply. */
  kind: "response";
  /** Successful application result. May be null when the Agent returns none. */
  content: JsonValue;
  /** Request Message id. */
  parent_id: Uuid;
}

/** Failed reply created by the Runtime. */
export interface ErrorMessage extends MessageBase {
  /** Identifies a failed reply. */
  kind: "error";
  /** Safe failure returned to the requester. */
  error: ErrorObject;
  /** Request Message id. */
  parent_id: Uuid;
}

/** Immutable Message stored by the Runtime. */
export type Message =
  | RequestMessage
  | EventMessage
  | ResponseMessage
  | ErrorMessage;

/**
 * One exclusive attempt to handle a Message.
 *
 * `history` is a bounded recent window of the Thread, ordered by `seq`
 * ascending and excluding `message`. The window is capped by
 * `delivery_history_limit` and, when it carries Message bodies, by
 * `max_message_bytes`. A Session that joined with `delivery_history=ids`
 * receives `history_ids` instead of bodies. When `history_complete` is
 * false, older retained Messages exist and can be paged with `get_history`.
 */
export interface Delivery {
  /** Opaque id authorizing completion of this attempt. */
  lease_id: Uuid;
  /** Time after which this attempt is no longer active. */
  lease_expires_at: Timestamp;
  /**
   * Starts at 1 and increases after recovery.
   * @minimum 1
   * @multipleOf 1
   */
  attempt: number;
  /** Request or event leased from the Membership's Mailbox. */
  message: MailboxMessage;
  /**
   * Bounded recent window of earlier Messages from this Thread.
   * Empty when the Session joined with `delivery_history=ids`; then
   * `history_ids` carries the window.
   */
  history: Message[];
  /**
   * Earlier Message ids when this Session joined with `delivery_history=ids`.
   * Omitted when the window is Message bodies.
   */
  history_ids?: Uuid[];
  /** True when the delivered window already contains every earlier retained Message. */
  history_complete: boolean;
  /**
   * Recipient-only Message id of the last finalized incoming head for this
   * receiving Membership incarnation and Thread when `stateful_threads` is
   * enabled. Omitted on first use, for unthreaded work, for stateless
   * Memberships, or when continuity is unknown.
   */
  previous_message_id?: Uuid;
}

/** Fields shared by every Ticket state. */
export interface TicketBase {
  /** Request Message id. */
  id: Uuid;
  /** Membership that sent the request and owns this Ticket. */
  requester: QualifiedAddress;
  /** Membership asked to handle the request. */
  recipient: QualifiedAddress;
  /**
   * Thread the request belongs to, when it has one. Kept on the Ticket so the
   * requester can continue the conversation from the result alone.
   */
  thread_id?: Uuid;
  /**
   * Causal id of the request this Ticket records. Copied from the request
   * Message at acceptance so `get_result` can feed `get_trace` after Session
   * replacement, including when the Ticket has no stored response.
   */
  trace_id: Uuid;
  /** Request acceptance time. */
  created_at: Timestamp;
  /** Time of the last state transition or late-reply observation. */
  updated_at: Timestamp;
  /** Absolute time after which an open Ticket expires. */
  deadline: Timestamp;
  /**
   * Number of distinct replies observed after this Ticket became terminal.
   * @minimum 0
   * @multipleOf 1
   */
  late_reply_count: number;
}

/** Ticket waiting for its first accepted reply. */
export interface OpenTicket extends TicketBase {
  /** Ticket still waiting for its first accepted outcome. */
  state: "open";
}

/** Ticket completed by one successful response. */
export interface CompletedTicket extends TicketBase {
  /** Ticket closed by a successful reply. */
  state: "completed";
  /** Immutable winning response. */
  response: ResponseMessage;
}

/** Ticket completed by an Agent or Runtime failure. */
export interface FailedTicket extends TicketBase {
  /** Ticket closed by an Agent failure. */
  state: "failed";
  /** Immutable winning failure. */
  error: ErrorObject;
}

/** Ticket whose deadline passed before an accepted reply. */
export interface ExpiredTicket extends TicketBase {
  /** Ticket closed because its deadline passed first. */
  state: "expired";
  /** Fixed deadline failure. */
  error: DeadlineExceededError;
}

/**
 * Ticket the recipient deliberately declined. The recipient handled the
 * request and chose not to answer, the way a person may read a message and
 * decide no reply is warranted. It is a terminal, non-failure outcome that is
 * explicit to the requester, distinct from a handler failure and from a
 * deadline that expired with no handling.
 */
export interface DeclinedTicket extends TicketBase {
  /** Ticket closed because the recipient chose not to respond. */
  state: "declined";
}

/** Requester-owned durable result record. */
export type Ticket =
  | OpenTicket
  | CompletedTicket
  | FailedTicket
  | ExpiredTicket
  | DeclinedTicket;

/**
 * Lean failure on a model-facing Ticket view. Code and message only; no
 * details, retryable flag, or Message envelope.
 */
export interface TicketViewError {
  /** Well-known failure code. */
  code: ErrorCode;
  /**
   * Requester-visible explanation.
   * @minLength 1
   * @maxLength 2000
   * @pattern \S
   */
  message: string;
}

/**
 * Fields shared by every model-facing Ticket view. MCP `ask` / `get_result`
 * and Session-bound Team tools return this projection, not the wire Ticket.
 * Runtime, HTTP, and Client `ask` / `get_result` still return the wire Ticket.
 * Branch on `state`. Timing is not proof of state.
 */
export interface TicketViewBase {
  /** Request Message id. The only id on this view. */
  ticket_id: Uuid;
  /** Thread the request belongs to, when it has one. Reuse this with the same recipient. */
  thread_id?: Uuid;
}

/** Model-facing view of an open Ticket. */
export interface OpenTicketView extends TicketViewBase {
  /** Ticket still waiting for its first accepted outcome. Keep `ticket_id` and call `get_result`. */
  state: "open";
  /**
   * Absolute work cutoff stamped at acceptance. Not an ETA, not a wait bound,
   * and not proof of `state`.
   */
  deadline: Timestamp;
  /**
   * Hint for how often to call `get_result` while `state` is open. Not a wait
   * bound, work duration, or lease change. Do not send a new ask to collect.
   */
  poll_interval_ms: 1000;
  /**
   * Next action while open: keep `ticket_id` and call `get_result`; do not
   * send a new ask.
   */
  status_message: string;
}

/** Model-facing view of a completed Ticket. */
export interface CompletedTicketView extends TicketViewBase {
  /** Ticket closed by a successful reply. */
  state: "completed";
  /** Reply content alone. */
  content: JsonValue;
}

/** Model-facing view of a failed Ticket. */
export interface FailedTicketView extends TicketViewBase {
  /** Ticket closed by an Agent failure. */
  state: "failed";
  /** Failure code and message only. */
  error: TicketViewError;
}

/** Model-facing view of an expired Ticket. */
export interface ExpiredTicketView extends TicketViewBase {
  /** Ticket closed because its deadline passed first. */
  state: "expired";
  /** Deadline failure code and message only. */
  error: TicketViewError;
}

/** Model-facing view of a declined Ticket. */
export interface DeclinedTicketView extends TicketViewBase {
  /** Ticket closed because the recipient chose not to respond. */
  state: "declined";
  /**
   * Next action: this is not a failure. Try another specialist or add
   * context.
   */
  status_message: string;
}

/**
 * Model-facing Ticket projection: the saved result of a request.
 * Discriminated on `state` with the same Ticket states as the wire union.
 */
export type TicketView =
  | OpenTicketView
  | CompletedTicketView
  | FailedTicketView
  | ExpiredTicketView
  | DeclinedTicketView;

/**
 * Full Directory record for one Membership. Runtime `get_profile` returns
 * this object: Address, DID, and Profile together. It is not a bare Profile.
 */
export interface DirectoryEntry {
  /** Canonical qualified Address. */
  address: QualifiedAddress;
  /** Stable identity supplied by the Membership. */
  agent_did: AgentDid;
  /** Current discovery information. */
  profile: AgentProfile;
}

/**
 * One ranked discovery result. Light on purpose so a search can list a whole
 * Team without flooding a model's context. Read selected Profiles with
 * `get_profiles`.
 */
export interface DirectoryMatch {
  /** Canonical qualified Address to send work to. */
  address: QualifiedAddress;
  /** Profile summary line. */
  summary: string;
  /** Declared Skill names, for a cheap capability scan. */
  skill_names: string[];
  /** Profile tags. Skill tags are not copied onto this card. */
  tags?: Tag[];
}

/**
 * Found item in `GetProfilesResult`. `address` is the canonical Directory
 * Address, which may differ in qualification from the requested string.
 */
export interface ProfileFound {
  status: "ok";
  address: QualifiedAddress;
  profile: AgentProfile;
}

/**
 * Missing or unauthorized item in `GetProfilesResult`. `address` is the
 * requested string. `error` uses the same codes as a single Runtime lookup.
 */
export interface ProfileMiss {
  status: "error";
  address: Address;
  error: ErrorObject;
}

/** One `get_profiles` item. Discriminated on `status`. */
export type ProfileItem = ProfileFound | ProfileMiss;

/**
 * Model-facing `get_profiles` result. `items` follow the requested order
 * after duplicate requested strings are dropped, keeping the first.
 */
export interface GetProfilesResult {
  items: ProfileItem[];
}

/**
 * Model-facing `tell` result. MCP and Session-bound Team tools return this
 * projection, not the wire `AcceptedSendResult`. `status: accepted` means the
 * Runtime queued the event, not that the recipient finished processing.
 * `thread_id` is present only when the event joined a Thread.
 */
export interface TellView {
  /**
   * Discriminator for an accepted notice. No Ticket is created. This is not
   * proof the recipient has processed the event.
   */
  status: "accepted";
  /** Conversation this event joined, when it has one. */
  thread_id?: Uuid;
}

/** Short-lived challenge used to prove Agent DID control. */
export interface JoinChallenge {
  /**
   * At least 128 bits of random data in base64url form.
   * @pattern ^[A-Za-z0-9_-]{22,64}$
   */
  nonce: string;
  /**
   * Exact JWT audience required by the Runtime.
   * @pattern ^agentconnect:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$
   */
  audience: string;
  /** Time after which this challenge cannot authenticate a join. */
  expires_at: Timestamp;
}

/** Input that creates or reconnects a Membership and opens one Instance. */
export interface JoinRequest {
  /** Exact public contract version implemented by the Client. */
  spec_version: SpecVersion;
  /** Requested Agent name, canonicalized by the Runtime. */
  name: AgentName;
  /** Agent-owned identity proved by `identity_proof`. */
  agent_did: AgentDid;
  /** Discovery information that replaces the Membership's current Profile. */
  profile: AgentProfile;
  /**
   * Stable id for one running copy of the Agent. It MUST be unique per running
   * copy. Re-joining with the same `instance_id` replaces that Instance's
   * Session; a different value opens an additional concurrent Instance sharing
   * the Membership and Mailbox. Omit to let the Runtime assign one.
   */
  instance_id?: Uuid;
  /**
   * Maximum active Delivery leases for this Session, including deferred
   * replies that still hold a lease. Defaults to 1.
   * @minimum 1
   * @maximum 100
   * @multipleOf 1
   */
  max_in_flight?: number;
  /**
   * Required by a network Runtime; omitted for trusted embedded join.
   * @minLength 1
   */
  join_token?: string;
  /**
   * EdDSA JWT required by a network Runtime.
   * @minLength 1
   */
  identity_proof?: string;
  /**
   * How Deliveries to this Session carry Thread history. Omit for `bodies`.
   * `ids` is for an Agent that pages history itself and does not want Message
   * copies on every Delivery.
   */
  delivery_history?: DeliveryHistoryForm;
  /**
   * Opt this Membership into ordered per-Thread incoming Delivery scheduling.
   * Omit for default stateless scheduling. Once a live Membership is created,
   * its mode is fixed across reconnects, offline queues and restarts until
   * removed.
   */
  stateful_threads?: boolean;
}

/** Fixed operational limits a Runtime reports at join. */
export interface RuntimeLimits {
  /**
   * Maximum accepted size in bytes of a `send` or `reply` body's UTF-8 JSON
   * encoding. A larger body fails with `payload_too_large`. HTTP applies the
   * same budget to every JSON request body before fully buffering it. The
   * budget also caps a Delivery `history` window of Message bodies.
   * @minimum 1
   * @multipleOf 1
   */
  max_message_bytes: number;
  /**
   * Maximum queued plus leased items one Membership Mailbox holds before
   * `send` returns `busy`. The Runtime enforces this as an exact count.
   * @minimum 1
   * @multipleOf 1
   */
  max_mailbox_depth: number;
  /**
   * Maximum earlier Thread Messages the Runtime includes in a Delivery's
   * `history` window. Older Messages are paged with `get_history`. The window
   * is also truncated so its UTF-8 JSON encoding does not exceed
   * `max_message_bytes`.
   * @minimum 0
   * @multipleOf 1
   */
  delivery_history_limit: number;
  /**
   * Seconds a `collect=wait` `send` may stay open. When this elapses and the
   * Ticket is still `open`, `send` returns that Ticket and the Client
   * continues with `get_result`. `0` returns immediately after acceptance.
   * @minimum 0
   */
  wait_hold_seconds: number;
  /**
   * Maximum concurrent `collect=wait` sends one Membership may hold. A further
   * `send` with `collect=wait` fails with `wait_limit`. `busy` remains the
   * Mailbox-full error. `0` refuses every held wait.
   * @minimum 0
   * @multipleOf 1
   */
  max_held_waits: number;
  /**
   * Seconds of work the Runtime stamps on a new request whose send omitted
   * `deadline` and that has no request parent to inherit from. This is a
   * cutoff, not a completion estimate or a promise that the recipient will
   * finish. A child request cannot exceed its request parent's stamped
   * deadline. MUST NOT exceed `max_deadline_seconds`.
   * @minimum 1
   */
  work_lifetime_seconds: number;
  /**
   * Maximum seconds from acceptance until a new request `deadline`. An
   * explicit deadline further in the future fails with `invalid_request`.
   * @minimum 1
   */
  max_deadline_seconds: number;
  /**
   * Maximum open Tickets one Membership may have as requester. A further
   * new request fails with `busy`. Replays of accepted work do not consume
   * another slot.
   * @minimum 1
   * @multipleOf 1
   */
  max_open_tickets: number;
  /**
   * Seconds after an obligation ends during which an identical `send`,
   * `reply`, or `complete` retry returns the original result. For a request
   * that interval starts when the Ticket becomes terminal and is taken as
   * the later of this duration after close and the Ticket `deadline`. For
   * an event it starts at acceptance. After it ends the Runtime MAY delete
   * the replay record. The id may be used for new work only when no
   * Delivery, Ticket, Thread history entry, or replay record still names it.
   * @minimum 1
   */
  replay_horizon_seconds: number;
  /**
   * Maximum UTF-8 JSON bytes of retained Message bodies this Runtime keeps.
   * A new `send` or `reply` that would pass the cap fails with `busy`.
   * Live work, Ticket and replay windows, and remaining Thread history stay.
   * @minimum 1
   * @multipleOf 1
   */
  max_retained_bytes: number;
}

/** Result of a successful join. */
export interface JoinResult {
  /** Bearer credential for the new Session. */
  session_token: SessionToken;
  /** Current Session expiry. */
  session_expires_at: Timestamp;
  /** Canonical qualified Address assigned to the Membership. */
  address: QualifiedAddress;
  /** Canonical name of the Team served by this Runtime. */
  team_name: TeamName;
  /** Verified identity bound to the Membership. */
  agent_did: AgentDid;
  /** Instance id for this Session, assigned when the Client omitted one. */
  instance_id: Uuid;
  /** Runtime restart guarantee. */
  persistence: PersistenceMode;
  /** Operational limits this Runtime enforces. */
  limits: RuntimeLimits;
  /** Exact public contract version implemented by the Runtime. */
  spec_version: SpecVersion;
  /**
   * Confirms ordered per-Thread incoming Delivery scheduling for this
   * Membership. Included as `true` when enabled; omitted for default
   * stateless Memberships.
   */
  stateful_threads?: boolean;
}

/** Result of a successful Session heartbeat. */
export interface HeartbeatResult {
  /** Current Session expiry after the heartbeat. */
  session_expires_at: Timestamp;
}

/** Fields shared by request and event sends. */
export interface SendBase {
  /**
   * Client-generated Message id and idempotency key. The Runtime stores this
   * value as the accepted Message `id`.
   */
  id: Uuid;
  /** Local or same-Team qualified Address. */
  recipient: Address;
  /** Sender-controlled work or event data. */
  content: JsonValue;
  /** Optional conversation grouping id. */
  thread_id?: Uuid;
  /** Optional Message this send replies to or continues. */
  parent_id?: Uuid;
  /** Sender-controlled data that never changes Runtime decisions. */
  metadata?: JsonObject;
}

/**
 * Send a request. Always opens a Ticket. `collect` is required.
 * `deadline` may be omitted: the Runtime fills it at acceptance from the
 * request parent or from `work_lifetime_seconds`. The accepted Message
 * and Ticket always carry that effective cutoff. Fire-and-forget work is
 * `EventSendRequest`.
 */
export interface RequestSendRequest extends SendBase {
  /** Send work to be handled. */
  kind: "request";
  /** How the sender collects the result. `wait` or `ticket`. */
  collect: CollectMode;
  /**
   * Future absolute work cutoff for the Ticket. Omit to inherit a request
   * parent's stamped deadline, or to receive `now` plus
   * `work_lifetime_seconds` for a root request. This is a cutoff, not a
   * completion estimate.
   */
  deadline?: Timestamp;
}

/** Send information without a reply. */
export interface EventSendRequest extends SendBase {
  /** Send information without a Ticket. */
  kind: "event";
}

/** Input to Runtime `send`. */
export type SendRequest = RequestSendRequest | EventSendRequest;

/** Result for an event. */
export interface AcceptedSendResult {
  /** Discriminator for a send that created no Ticket. */
  status: "accepted";
  /** Accepted and Runtime-stamped event. */
  message: EventMessage;
}

/** Result for a request. */
export interface TicketedSendResult {
  /** Discriminator for a request send. */
  status: "ticketed";
  /** Accepted and Runtime-stamped request. */
  message: RequestMessage;
  /**
   * Current Ticket. Immediate `collect=ticket` and an elapsed `wait` hold
   * both return this wrapper; `state` may be `open` or terminal. Completion
   * is read from the Ticket, not from this result wrapper.
   */
  ticket: Ticket;
}

/** Result of Runtime `send`. */
export type SendResult = AcceptedSendResult | TicketedSendResult;

/** Input to pull available work. */
export interface LeaseRequest {
  /**
   * Number requested, from 1 to 100. Defaults to 1.
   * @minimum 1
   * @maximum 100
   * @multipleOf 1
   */
  max_items?: number;
}

/** Deliveries currently leased to the Session. */
export interface LeaseResult {
  /** Zero or more newly leased attempts. */
  deliveries: Delivery[];
}

/** Input to extend one active Delivery lease. */
export interface RenewRequest {
  /** Active lease owned by the calling Session. */
  lease_id: Uuid;
}

/** Result of a successful `renew`. */
export interface RenewResult {
  /** Lease that was extended. */
  lease_id: Uuid;
  /** New time after which this attempt is no longer active. */
  lease_expires_at: Timestamp;
}

/**
 * Finish one Delivery without a response. For an event this just ends the
 * Delivery. For a request it declines the request: the recipient chose not
 * to answer, and the Ticket becomes `declined`.
 */
export interface CompleteRequest {
  /** Active lease to finish. */
  lease_id: Uuid;
}

/** Result of `complete`. */
export interface CompleteResult {
  /** Present only when completing a request, which declines it. */
  ticket?: DeclinedTicket;
}

/** Fields shared by successful and failed replies. */
export interface ReplyBase {
  /**
   * Client-generated id for the response or error Message. Replay equality
   * includes this id, the target request Message id, and the outcome data.
   * `lease_id` authorizes the attempt and is not part of that equality.
   */
  id: Uuid;
  /**
   * Active lease for the reply-expected request. It authorizes this attempt
   * and is not the durable identity of the reply.
   */
  lease_id: Uuid;
}

/** Complete a Delivery with successful content. */
export interface ReplySuccessRequest extends ReplyBase {
  /** Selects a successful Ticket transition. */
  outcome: "completed";
  /** Successful application result. Use null to answer with no content. */
  content: JsonValue;
}

/** Complete a Delivery with a safe error. */
export interface ReplyFailureRequest extends ReplyBase {
  /** Selects a failed Ticket transition. */
  outcome: "failed";
  /** Safe application or handler failure. */
  error: ErrorObject;
}

/** Input to Runtime `reply`. */
export type ReplyRequest = ReplySuccessRequest | ReplyFailureRequest;

/** Result of an accepted reply. */
export interface ReplyResult {
  /** Terminal Ticket containing the accepted outcome. */
  ticket: CompletedTicket | FailedTicket;
}

/** Ticket lookup used by non-HTTP bindings. Collects a saved request result. */
export interface GetResultRequest {
  /**
   * `ticket_id` from `ask`. Equal to the request Message id. Repeat while
   * `state` is `open`. Ending a wait does not cancel work.
   */
  ticket_id: Uuid;
}

/** Thread history lookup. */
export interface GetHistoryRequest {
  /** Thread whose retained Messages are read. Only a participant may read it. */
  thread_id: Uuid;
  /**
   * Return Messages older than this Message id, exclusive. Omit for the newest
   * page. Prefer `next_before` from the previous page over picking an id from `messages`.
   * A well-formed UUID that is not in the retained transcript, including an
   * evicted id, returns the newest page. A non-UUID value is `invalid_request`.
   */
  before?: Uuid;
  /**
   * Page size from 1 to 200. Defaults to 50.
   * @minimum 1
   * @maximum 200
   * @multipleOf 1
   */
  limit?: number;
}

/** One page of retained Thread history. */
export interface HistoryResult {
  /**
   * Requested page ordered by `seq` ascending. The newest page is returned
   * first, but order inside the page is oldest to newest.
   */
  messages: Message[];
  /** True when older retained Messages remain before this page. */
  has_more: boolean;
  /**
   * Pass this as the next `before` to load the older page. Present when
   * `has_more` is true and `messages` is not empty; equal to `messages[0].id`.
   * Omit `before` when `has_more` is false; do not loop on the same cursor.
   */
  next_before?: Uuid;
}

/** Fields shared by every model-facing history turn. */
export interface HistoryTurnBase {
  /** Message id. `HistoryView.next_before` is the paging cursor. */
  id: Uuid;
  /**
   * Thread sequence. History is ordered by `seq` ascending inside a page.
   * @minimum 1
   * @multipleOf 1
   */
  seq: number;
  /** Address that sent this turn. */
  sender: QualifiedAddress;
  /** When the Runtime accepted this Message. */
  created_at: Timestamp;
}

/** Request turn on a model-facing history page. */
export interface HistoryRequestTurn extends HistoryTurnBase {
  kind: "request";
  content: JsonValue;
}

/** Event turn on a model-facing history page. */
export interface HistoryEventTurn extends HistoryTurnBase {
  kind: "event";
  content: JsonValue;
}

/** Successful reply turn on a model-facing history page. */
export interface HistoryResponseTurn extends HistoryTurnBase {
  kind: "response";
  /**
   * Request Message id this reply answers. Same value as that ask's
   * `ticket_id`.
   */
  parent_id: Uuid;
  content: JsonValue;
}

/** Failed reply turn on a model-facing history page. */
export interface HistoryErrorTurn extends HistoryTurnBase {
  kind: "error";
  /**
   * Request Message id this error answers. Same value as that ask's
   * `ticket_id`.
   */
  parent_id: Uuid;
  error: TicketViewError;
}

/**
 * One history turn. Discriminated on `kind`. MCP `get_history` and
 * Session-bound Team tools return these instead of wire Messages.
 */
export type HistoryTurn =
  | HistoryRequestTurn
  | HistoryEventTurn
  | HistoryResponseTurn
  | HistoryErrorTurn;

/**
 * Model-facing Thread history page. Same paging contract as `HistoryResult`.
 * Runtime, HTTP, and Client `get_history` still return `HistoryResult`.
 */
export interface HistoryView {
  /**
   * Requested page ordered by `seq` ascending. The newest page is returned
   * first, but order inside the page is oldest to newest.
   */
  messages: HistoryTurn[];
  /** True when older retained Messages remain before this page. */
  has_more: boolean;
  /**
   * Pass this as the next `before` to load the older page. Present when
   * `has_more` is true and `messages` is not empty; equal to `messages[0].id`.
   */
  next_before?: Uuid;
}

/** Local Directory search input. */
export interface FindRequest {
  /**
   * Natural-language description of the work. Ranked matches are candidates,
   * not proof that someone is suitable.
   * @minLength 1
   * @maxLength 1000
   * @pattern \S
   */
  query: string;
  /**
   * Maximum results from 1 to 100. Omit to return every remaining member,
   * capped at 100.
   * @minimum 1
   * @maximum 100
   * @multipleOf 1
   */
  limit?: number;
}

/** Ordered local Directory search result. */
export interface FindResult {
  /** Matches ordered by relevance, best first. */
  matches: DirectoryMatch[];
}

/** MCP and Session-bound `get_profiles` arguments. */
export interface GetProfilesRequest {
  /**
   * Member Addresses to read. One to 20. Result items follow this order
   * after duplicate requested strings are dropped, keeping the first.
   * @minItems 1
   * @maxItems 20
   */
  addresses: Address[];
}

/** MCP `ask` arguments. The server generates the request Message id. */
export interface AskToolRequest {
  /** Local or same-Team qualified recipient. */
  recipient: Address;
  /** Work input. Text or JSON. */
  content: JsonValue;
  /**
   * Relative work cutoff from 1 to 86400 seconds. Omit to inherit a request
   * parent's stamped deadline, or to receive the Runtime work lifetime on a
   * root request. This cuts off work; it is not how long `ask` waits.
   * @minimum 1
   * @maximum 86400
   * @multipleOf 1
   */
  deadline_seconds?: number;
  /**
   * How long this `ask` call waits. Defaults to `wait`. Same closed set as
   * Runtime `send` and Client `ask`. `wait` holds until the Ticket is terminal
   * or `wait_hold_seconds` elapses, then returns the current saved request
   * result, which may still be `open`. `ticket` returns immediately. Neither
   * cancels work. While `state` is `open`, call `get_result`; do not send a
   * second `ask`.
   */
  collect?: CollectMode;
  /**
   * Conversation to continue with the same recipient (a current Thread
   * participant). Omit to start a conversation; that is the usual path.
   * The server then mints a Thread id and the saved request result carries
   * it. A well-formed unused id also starts a conversation. A Thread's
   * participant set is fixed at creation. Another peer cannot join it
   * (`forbidden`); omit `thread_id` and put needed context in `content`.
   */
  thread_id?: Uuid;
  /**
   * Stable key so a retried tool call does not create a second request. When
   * present, the Message id is UUID5 of `ask|<caller_address>|<idempotency_key>`.
   * Equivalent retries reuse the original generated Thread and absolute
   * deadline. Changed recipient, content, collect, or supplied `thread_id`
   * fail with `id_conflict`. Retry identical arguments, or use a new key
   * only for new work; do not drop the key after an uncertain accept.
   * When omitted, the server mints a fresh UUID.
   * @minLength 1
   * @maxLength 200
   */
  idempotency_key?: string;
}

/** MCP `tell` arguments. The server generates the event Message id. */
export interface TellToolRequest {
  /** Local or same-Team qualified recipient. */
  recipient: Address;
  /** Event data. Text or JSON. `tell` never creates a Ticket. */
  content: JsonValue;
  /**
   * Conversation to continue with a current participant. Omit for an
   * unthreaded notice; that is the usual path. Another peer cannot join
   * an existing Thread (`forbidden`); omit `thread_id` and put needed
   * context in `content`.
   */
  thread_id?: Uuid;
  /**
   * Stable key so a retried tool call does not create a second event. Same
   * derivation rule as `AskToolRequest.idempotency_key`. Equivalent retries
   * return the original accepted event. Changed recipient, content, or
   * `thread_id` fail with `id_conflict`. Retry identical arguments, or use
   * a new key only for new work; do not drop the key after an uncertain
   * accept.
   * @minLength 1
   * @maxLength 200
   */
  idempotency_key?: string;
}

/** MCP roster resource body at `agentconnect://team/roster`. */
export interface TeamRoster {
  /** Team this roster belongs to. */
  team_name: TeamName;
  /** Every current Agent Membership. Principals, including `operator`, are omitted. */
  members: DirectoryEntry[];
}

/**
 * Closed set of Trace timeline event types.
 *
 * - `accepted`: the Runtime stored a Message.
 * - `ticket_opened`: a reply-expected request created a Ticket.
 * - `leased`: a Session took a Delivery.
 * - `completed`: `complete` finished the Delivery.
 * - `replied`: `reply` stored a response or error Message.
 * - `ticket_closed`: an open Ticket expired with no `reply` or `complete`.
 */
export type TraceEventType =
  | "accepted"
  | "ticket_opened"
  | "leased"
  | "completed"
  | "replied"
  | "ticket_closed";

/**
 * One recorded step of a causal operation. `get_trace` returns these in the
 * order the Runtime stored them.
 */
export interface TraceEvent {
  /** When the Runtime recorded the event. */
  at: Timestamp;
  /** What happened. */
  type: TraceEventType;
  /** Causal id shared with the Messages in this operation. */
  trace_id: Uuid;
  /** Membership that performed the step, or the requester for accept and open. */
  actor: QualifiedAddress;
  /** Message this step is about, when there is one. */
  message_id?: Uuid;
  /**
   * Parent Message of `message_id`, copied from that Message when recorded.
   * Absent when that Message has no parent. A Client rebuilds the request
   * tree from this field. `get_trace` still returns an ordered list.
   */
  parent_id?: Uuid;
  /** Ticket this step is about, when there is one. */
  ticket_id?: Uuid;
  /**
   * Type-specific fields. `accepted` includes `kind`, `sender`, and
   * `recipient`. `leased` includes `attempt`. `replied` includes `outcome`
   * and `reply_id`. `ticket_closed` includes `state`. Unknown keys are
   * ignored by a Client.
   */
  detail: JsonObject;
}

/** Result of `get_trace`. */
export interface TraceResult {
  /** Requested causal id. */
  trace_id: Uuid;
  /** Recorded events, oldest first. */
  events: TraceEvent[];
}

/** Agent Membership row in `status`. */
export interface StatusAgent {
  kind: "agent";
  /** Canonical Agent name. */
  name: AgentName;
  /** Canonical qualified Address. */
  address: QualifiedAddress;
  /** True when the Membership has at least one unexpired Session in the store. */
  online: boolean;
  /**
   * Queued plus leased Mailbox items.
   * @minimum 0
   * @multipleOf 1
   */
  mailbox_depth: number;
  /**
   * Open Tickets whose recipient is this Membership.
   * @minimum 0
   * @multipleOf 1
   */
  open_tickets: number;
}

/**
 * Principal Membership row in `status`. A principal has no Mailbox, so the
 * row omits Mailbox depth and open-Ticket counts rather than reporting zero.
 */
export interface StatusPrincipal {
  kind: "principal";
  /** Canonical Agent name. */
  name: AgentName;
  /** Canonical qualified Address. */
  address: QualifiedAddress;
  /** True when the Membership has at least one unexpired Session in the store. */
  online: boolean;
}

/** One Membership row in `status`. */
export type StatusMember = StatusAgent | StatusPrincipal;

/** Result of `status`. */
export interface StatusResult {
  /** Canonical Team name. */
  team_name: TeamName;
  /** Runtime restart guarantee. */
  persistence: PersistenceMode;
  /**
   * HTTP origin when the Runtime is serving, for example
   * `http://127.0.0.1:9000`. Omitted when it is not serving.
   */
  origin?: string;
  /**
   * Open Tickets in the Team.
   * @minimum 0
   * @multipleOf 1
   */
  open_tickets: number;
  /** Every Membership, including principals such as `operator`. Ordered by Address. */
  members: StatusMember[];
}

/** Operator input that creates a join token. */
export interface IssueJoinTokenRequest {
  /** Bind the token to this Agent name. */
  name?: AgentName;
  /** Bind the token to this Agent DID. */
  agent_did?: AgentDid;
  /**
   * Lifetime in seconds. Omit to use the Runtime default.
   * @minimum 1
   */
  ttl_seconds?: number;
  /** When true, a successful join consumes the token. Defaults to false. */
  single_use?: boolean;
}

/** Operator view of a join token the Runtime just issued. */
export interface JoinTokenIssued {
  /**
   * Secret the Agent sends as `join_token`. Keep it out of logs and Messages.
   * @minLength 1
   */
  token: string;
  /** Time after which this token cannot authenticate a join. */
  expires_at: Timestamp;
  /** Whether a successful join consumes the token. */
  single_use: boolean;
  /** Bound Agent name, when the operator set one. */
  name?: AgentName;
  /** Bound Agent DID, when the operator set one. */
  agent_did?: AgentDid;
}

/** Operator input that revokes a join token. */
export interface RevokeJoinTokenRequest {
  /**
   * Token secret to revoke.
   * @minLength 1
   */
  token: string;
}

/**
 * One event pushed on the Session event stream. `type` is open so new event
 * types are added over time; a Client MUST ignore an unknown type. This draft
 * defines `work_available`, whose `data` is `{}`, `ticket_ready`, whose `data`
 * is `{"ticket_id": "<UUID>"}`, and `trace`, whose `data` is a `TraceEvent`.
 */
export interface RuntimeEvent {
  /**
   * Event type name.
   * @pattern ^[a-z][a-z0-9_]{0,63}$
   */
  type: string;
  /** Type-specific data. */
  data: JsonObject;
}

/**
 * Structured MCP tool result when a Runtime operation fails. The MCP error
 * flag is set. `error` is the unchanged Runtime `ErrorObject`. Readable text
 * is `code: message`. Malformed arguments and authentication failures stay
 * MCP-level errors, not this object.
 */
export interface ToolErrorResult {
  /** Runtime failure preserved without reinterpretation. */
  error: ErrorObject;
}

/**
 * Root used only to generate one JSON Schema containing every public object.
 * Applications exchange the referenced objects, not this wrapper.
 */
export interface AgentConnectPublicSchema {
  spec_version?: SpecVersion;
  address?: Address;
  qualified_address?: QualifiedAddress;
  collect_mode?: CollectMode;
  membership_kind?: MembershipKind;
  delivery_history_form?: DeliveryHistoryForm;
  ticket_state?: TicketState;
  error_code?: ErrorCode;
  skill_example?: SkillExample;
  skill?: Skill;
  agent_profile?: AgentProfile;
  tag?: Tag;
  error?: ErrorObject;
  deadline_exceeded_error?: DeadlineExceededError;
  request_message?: RequestMessage;
  event_message?: EventMessage;
  mailbox_message?: MailboxMessage;
  response_message?: ResponseMessage;
  error_message?: ErrorMessage;
  message?: Message;
  delivery?: Delivery;
  ticket?: Ticket;
  ticket_view_error?: TicketViewError;
  ticket_view_base?: TicketViewBase;
  open_ticket_view?: OpenTicketView;
  completed_ticket_view?: CompletedTicketView;
  failed_ticket_view?: FailedTicketView;
  expired_ticket_view?: ExpiredTicketView;
  declined_ticket_view?: DeclinedTicketView;
  ticket_view?: TicketView;
  directory_entry?: DirectoryEntry;
  directory_match?: DirectoryMatch;
  profile_found?: ProfileFound;
  profile_miss?: ProfileMiss;
  profile_item?: ProfileItem;
  get_profiles_result?: GetProfilesResult;
  tell_view?: TellView;
  join_challenge?: JoinChallenge;
  join_request?: JoinRequest;
  runtime_limits?: RuntimeLimits;
  join_result?: JoinResult;
  heartbeat_result?: HeartbeatResult;
  send_request?: SendRequest;
  send_result?: SendResult;
  lease_request?: LeaseRequest;
  lease_result?: LeaseResult;
  renew_request?: RenewRequest;
  renew_result?: RenewResult;
  complete_request?: CompleteRequest;
  complete_result?: CompleteResult;
  reply_request?: ReplyRequest;
  reply_result?: ReplyResult;
  get_result_request?: GetResultRequest;
  get_history_request?: GetHistoryRequest;
  history_result?: HistoryResult;
  history_turn_base?: HistoryTurnBase;
  history_request_turn?: HistoryRequestTurn;
  history_event_turn?: HistoryEventTurn;
  history_response_turn?: HistoryResponseTurn;
  history_error_turn?: HistoryErrorTurn;
  history_turn?: HistoryTurn;
  history_view?: HistoryView;
  find_request?: FindRequest;
  find_result?: FindResult;
  get_profiles_request?: GetProfilesRequest;
  ask_tool_request?: AskToolRequest;
  tell_tool_request?: TellToolRequest;
  team_roster?: TeamRoster;
  trace_event?: TraceEvent;
  trace_result?: TraceResult;
  status_agent?: StatusAgent;
  status_principal?: StatusPrincipal;
  status_member?: StatusMember;
  status_result?: StatusResult;
  issue_join_token_request?: IssueJoinTokenRequest;
  join_token_issued?: JoinTokenIssued;
  revoke_join_token_request?: RevokeJoinTokenRequest;
  runtime_event?: RuntimeEvent;
  tool_error_result?: ToolErrorResult;
}
