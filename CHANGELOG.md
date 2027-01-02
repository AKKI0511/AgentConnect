# Changelog

All notable changes to AgentConnect will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- `BaseAgent.get_result(ticket_id, wait_seconds=...)` waits for a Ticket to finish, across reconnects, without a polling loop. The default of zero still reads once. The Session event stream gains the optional `ticket_ready` hint, which carries only the Ticket id.
- Team Runtime with store-backed mailboxes, Tickets, and Thread history. `Team("name").start()` serves join, send, lease, complete, reply, get_result, get_history, find, and get_profile. Memory is the default store; Redis keeps open Tickets across a Runtime restart.
- Agent Session and handler contract. Subclass `BaseAgent`, implement `handle(msg, ctx)`, and `join` a Team in-process or by URL. The Session pulls work, maps return / None / raise / `ctx.defer()` onto Runtime reply and complete, retries while the Team is coming up, and reconnects after a restart. `Team.serve()` exposes the HTTP binding (POST + SSE) on loopback.
- Join authentication. Every Agent has an Ed25519 `did:key`. `Team.issue_join_token` issues a scoped, expiring, revocable token. Network joins (`require_join_auth=True`) require that token plus an EdDSA identity proof. Revoking a token or removing a Membership drops the Session immediately. The Runtime mints a membership attestation JWT at join; inbound verification of that statement is later work.
- Ticket and Thread contract. Open Tickets (and Thread Messages they still need) are kept until at least the deadline. `collect=wait` holds `send` until the Ticket is terminal or `wait_hold_seconds` (default 25) elapses, then returns the current Ticket without ending accepted work. Client `ask` and MCP `ask` share that hold. A Delivery history window is capped by count and by `max_message_bytes`. `get_history(before=...)` with a missing UUID returns the newest page. `collect` is `wait` or `ticket`; any other value is `invalid_request`.
- A request always expects a reply, opens a Ticket, and carries a `deadline` on the accepted Message. The send may omit `deadline`; the Runtime stamps a finite work cutoff (`work_lifetime_seconds`, default 3600) or copies a request parent's absolute deadline. Fire-and-forget work is an `event`. Thread history, the delivered window, and `get_history` order by a per-Thread `seq` assigned on acceptance. `parent_id` names the Message this one replies to or continues.
- Public `renew` extends one Delivery lease up to the request deadline. Heartbeat keeps the Session only. The Session renews running and deferred work, counts each distinct in-flight obligation once, and does not cancel a handler that is awaiting its own recovery.
- Member `get_trace` returns only events that name that Membership. The operator still receives the full list. `TraceEvent.parent_id` copies the named Message's parent. MCP `ask` and `tell` mint a fresh Message id unless the caller supplies `idempotency_key`.
- Team Directory with store-backed embeddings. `find` ranks every other member from a natural-language query in one embedding space. Omit `limit` to receive the whole Team, ordered, up to 100. A failed backend rebuilds that space with hashed n-grams; the result does not name the backend. Hosted embeddings require an explicit `openai` or `litellm` selection. `auto` uses a local ONNX model when the embeddings extra is installed, otherwise hashed n-grams, and does not transmit Profiles or queries because an API key is present. Profiles are embedded on join and again when they change. Neural backends split a complete input on the selected model's token limit, including hosted per-input and per-request budgets, instead of truncating or guessing from character counts. Hosted OpenAI embeddings require the `embeddings` extra (tiktoken) and send token ids; a missing extra is a setup error before indexing, not hashed fallback. LiteLLM hosted embeddings require `embeddings` plus `prebuilt` and are limited to OpenAI and Azure embedding models, whose tokenizer is tiktoken; other LiteLLM embedding providers are refused because LiteLLM's generic counter is not model-exact.
- Team file (`agentconnect.toml` or `[tool.agentconnect]` in `pyproject.toml`) generated from `TeamConfig`. `agentconnect up` starts the Runtime and hosted Agents. A YAML path is rejected. The CLI includes init, up, down, status, token, find, ask, trace, watch, and doctor.
- Trace timeline stored with the Team. `get_trace` returns accept, lease, reply, and expiry events for one `trace_id`. `agentconnect trace` prints that timeline. Loopback HTTP with no Authorization header is the operator, the same Membership MCP uses.
- LiteLLM tool loop for prebuilt helpers. `AIAgent(name=..., model="gpt-4o-mini")` runs a short call-model / run-tools cycle. Conversation state for Team work comes from `ctx.history`. Team tools attach from the Session. Tests inject `complete=` (a recorded model) so they never call a live API.
- Store insert-if-absent and compare-and-set. Mailboxes are per-item documents behind a time-ordered index. `max_mailbox_depth` is an exact count of queued plus leased items. `Team(..., max_held_waits=16)` caps concurrent `collect=wait` sends per Membership; past the cap `send` fails with `wait_limit`. `BaseAgent(..., delivery_history="ids")` puts earlier Message ids on each Delivery instead of bodies.
- Time-indexed expiry. The Runtime sweep pops due Sessions, leases, Tickets, and join credentials. `status` reads `online` from stored Sessions, so a durable Runtime still reports a live member after a restart.
- Public README and `examples/` collection for this branch. `examples/quickstart` is a uv project that resolves AgentConnect from the checkout. Deterministic mode uses a stub harness. `--live` calls OpenAI Chat Completions from `handle`. Recipes cover discovery, deferred collection, Thread history, HTTP, MCP, and a Team file. Ticket collection in the quickstart and recipes follows the work deadline rather than a helper timeout. Child failed, declined, and expired work map onto matching parent outcomes. The README restores the original logo and uses the architecture diagrams in `assets/`.

### Changed
- `ask` returns a Ticket. Read a completed reply as `ticket.response.content` when `ticket.state` is `completed`. Session-bound tools and MCP `ask` use the same argument names (`deadline_seconds`, `collect`) and dump JSON through `dump_public`. Omit `deadline_seconds` to inherit a request parent or the Runtime work lifetime; there is no implicit 30-second SDK or tool cutoff. `collect=wait` shares the Runtime hold and may return `open`; call `get_result` for the rest. Keyed `ask`/`tell` recover the original Thread and stamped deadline; changed keyed arguments fail with `id_conflict`. HTTP `send` retries the same body after a dropped connection and does not invent a Message. Ordinary HTTP calls keep the configured timeout; a timeout is `unavailable` and does not claim the send was never accepted. Foreground reconnect while retrying is bounded. A `busy` Mailbox does not reconnect the Session. Directory lookup on the Client is `get_entry`; Runtime `get_profile` still returns a `DirectoryEntry`. MCP and Session-bound tools use `get_profiles` and return `GetProfilesResult`. HistoryView replies include `parent_id`. `tell` `accepted` means queued, not processed. Every Ticket carries the request `trace_id`, so `get_result` after Session replacement still feeds `get_trace`.
- Handler method is `handle(msg, ctx)` with a required `MailboxMessage` and `Context`. `join`/`leave` and `connected` are the Client lifecycle names. `status` member rows are discriminated on `kind`; a principal omits Mailbox and Ticket counts.
- Replaced the in-process communication hub and Future-backed response tracker. The Runtime never holds Agent objects and never calls a method on an Agent.
- Replaced `BaseAgent.run()`, the per-agent queue, and the 100ms poll loop with a pull Session. `join_network` / `register_agent` are gone. `handle` takes `(msg, ctx)`.
- Switched Agent and Team key generation from RSA to Ed25519 `did:key`. Join identity proofs are EdDSA JWTs.
- Renamed ready-made agents from `agentconnect.agents` to `agentconnect.prebuilt`.
- Optional extras are `redis`, `embeddings` (FastEmbed plus tiktoken), and `prebuilt` (LiteLLM, Telegram, HumanAgent). Payments, overlapping serve/mcp/cli/index extras, unused `python-jose`, and the demo/research groups are removed. Team MCP uses `mcp` without the upstream CLI extra. The MCP server uses the SDK low-level `Server` so `tools/list` advertises public argument and result schemas directly.
- Replaced the Qdrant/sentence-transformers Team registry with a local Directory. The optional Index uses a private in-memory roster. `Team.find` is semantic ranking over store-backed vectors, not a lexical stub.
- Replaced standalone discovery and communication MCP servers with one Team MCP server. `agentconnect mcp start` is gone. MCP access tokens are the member Session token, not a separate JWT. Extra MCP tools use the SDK `Tool.from_function` / `Tool.run` path. Duplicate extra names are rejected. The unused subscription listener is omitted so `listChanged` matches the static catalog. Model-facing Team-tool copy uses ordinary language instead of type names, including advertised argument schema descriptions.
- Moved qualitative Team MCP judging from `examples/tool_experience` to `experiments/team_tools`. It is a contributor research environment, not a user example. Generated reports stay local and untracked.
- Replaced SDK-wide `AgentConnectSettings` and the old `config`, `serve registry`, and `registry ping` commands with a Team file plus the operator CLI. Embedded `Team("name").start()` still needs no file.
- Laid out the Team-based package tree: `core/` (nouns), `agent/` (client SDK), `team/` (runtime), `transport/`, and `index/`. `BaseAgent` lives in `agent/`. Message `kind` is the closed set `request`, `response`, `error`, `event`.
- Import boundaries are checked by tests under `tests/imports`: `core/` imports no siblings, `agent/` and `team/` do not import each other, `agent/` and `mcp/` do not import each other, and nothing imports `prebuilt/`.
- Supported CPython is 3.11–3.14 (`requires-python = ">=3.11,<4"`). Contributor checks use Ruff for lint and format.
- Rebuilt `AIAgent`, `HumanAgent`, and `TelegramAIAgent` on LiteLLM. Model choice is a string. Custom tools use `agentconnect.prebuilt.Tool`. All three need `agentconnect[prebuilt]`.
- Index embeddings default to hashed n-grams. `fastembed` stays behind `agentconnect[embeddings]`. The Index keeps records in memory for the life of the process.

### Removed
- Deleted unused `agentconnect.communication.protocols`.
- Removed the previous examples collection (scattered agents, research and data-analysis assistants, multi-agent, autonomous workflow, appointment scheduler, fundraising, and the communication demo layout). Replaced by `examples/quickstart` and `examples/recipes`.
- Removed `BaseAgent` names the Session never called (`hub`, `registry`, cooldown, `send_message`, `verify_identity`, `agent_id`, `stop`, `is_running`) and the payment constructor arguments. MCP `ask` no longer has `wait_seconds`.
- Removed `pylint` and the PyPI `asyncio` backport from runtime dependencies.
- Removed the `communication/`, `servers/`, `clients/`, and `gateway/` packages after moving supported code into `team/`, `transport/`, `index/`, and `config/`.
- Removed the unpublished Inbox server, its deployment examples, and the obsolete demos that depended on it.
- Removed `communication_mcp_server`, `registry_mcp_server`, `token_verifier`, `BaseAgent.mint_mcp_access_token`, and the `agentconnect mcp` CLI group.
- Removed `agentconnect.providers` and `agentconnect.prompts`. Model access goes through LiteLLM. Prompt templates existed only to drive LangChain.
- Removed `openai`, `anthropic`, `groq`, `google-generativeai`, all `langchain*` packages, `langgraph`, `langsmith`, `sentence-transformers`, `accelerate`, `huggingface-hub`, `pandas`, `python-dateutil`, and `colorama` from runtime extras. `litellm` is `agentconnect[prebuilt]`.
- Removed `agentconnect.utils.metrics`. Trace events are the store-backed timeline from M8.
- Removed `agentconnect.utils`, `agentconnect.core.types`, `agentconnect.core.exceptions`, the unused Index `AgentMetadata` type, and `agentconnect.compat`. v0.5 has no v0.4 name shim and no YAML Team-file fallback.

## A2A Communication Hardening

- Message verification now uses the sender's identity (resolved via registry) in `agentconnect/agent/base.py`; hub-verified messages continue to bypass re-verification.
- HTTP transport defaults applied across hub and MCP using `communication.http_defaults` (verify_ssl, timeouts, retries, backoff, jitter, idempotency header).
- MCP check tool now supports Redis-backed route context; rehydrates `TransportTarget` and `RouteContext` when stored as JSON.
- Replaced busy-wait spin in `CommunicationHub.send_message_and_wait_response` with `asyncio.wait_for`, preserving late-response correlation.
- Implemented persistent `httpx.AsyncClient` pooling in `HTTPOutboundTransport` with `.close()`; hub and MCP lifespan close transports to avoid leaks.
- Added tests: inbox allowed senders, MCP local/remote flows (pending→completed), wait_for timeout semantics with late-response retrieval, and Redis route context rehydration.
- Updated example YAML to surface safe HTTP defaults and README to document starting inbox/communication MCP servers and defaults.

### Planned
- A2A communication hardening: ResponseTracker, HTTP transport SPI, Inbox server, metrics, remote A2A support.
- Unified AgentIdentity with registry-verified connect flows (DID-JWT/challenge) and route grants.
- Message v2 (payload, correlation_id, conversation_id), reply()/ignore() helpers.
- Hub-owned queue service and agent pull workers.
- Per-hub MCP communication server and hub-owned auth.
- Protocol adapters: Google A2A, IBM ACP, Google AP2 (outbound adapters and inbound gateways).
- Composite runtime (single ASGI) and improved CLI UX (serve runtime, human chat/send, register/unregister).

## [0.4.0] - 2026-07-02

### Added
- New `AgentProfile`, `Skill` classes in `types.py` for comprehensive agent configuration
- Enhanced capability discovery service using Qdrant vector database
- Improved agent search tool with filtering options and customizable result detail levels
- New folder structure for capability discovery implementation
- Dedicated folder for collaboration tools with improved organization
- MCP (Model Context Protocol) server (`agentconnect.mcp`) implementation for agent discovery and search tool
- Registry API server (`agentconnect.servers`) with FastAPI-based REST endpoints for agent operations
- Registry API client (`agentconnect.clients`) with async HTTP interface and retry logic
- Centralized search module (`agentconnect.core.registry.search`) with unified schemas and utilities
- Centralized SDK configuration system (`agentconnect.config`) with a single global settings object, YAML-based overrides, and helper utilities to generate, inspect, and validate configuration files
- New configuration CLI: `agentconnect config {init, show, validate}`
- Standalone server configuration via environment variables with production-friendly defaults and vector store options
- Comprehensive test suite for clients, servers, config, and MCP integration

### Changed
- refactor(cli): new CLI with config, serve, mcp, ping, and doctor commands. Legacy `agentconnect/cli.py` removed; CLI now lives under `agentconnect/cli/` and console script remains `agentconnect`.
- Simplified constructor for `BaseAgent` with focus on profile-based configuration
- Updated `AIAgent`, `HumanAgent`, `TelegramAgent` constructor to support both profile-based and parameter-based initialization
- Enhanced `AgentRegistration` class with additional fields for advanced searches
- Refactored examples to use the new profile-based agent configuration
- Reorganized package dependencies in pyproject.toml
- `AgentRegistration` converted from dataclass to Pydantic BaseModel
- `CommunicationHub` to support both local and remote registry clients
- Agent search tool to use centralized search schemas
- Project dependencies updated with MCP protocol and FastAPI support
- Adopted centralized settings across clients, agents, registry, communication hub, MCP, and utils
- Unified vector store configuration with in-memory, local-file, and remote modes
- Environment example files reorganized for clarity: root `example.env` for SDK-level variables; new `demos/.env.example` for demo-local secrets

### Deprecated
- Logging policy finalized: library uses NullHandler only; no handlers are added. MCP logs via Context; registry logs use uvicorn logger; CLI/examples control logging level per run. Experimental logging helpers removed.

### Removed
- SDK logging helpers and related config. Library no longer adds handlers or changes third-party loggers.
- Legacy core configuration module, replaced by centralized settings
- Temporary payment constants, consolidated into configuration

### Fixed
- Corrected release dates in CHANGELOG.md from 2024 to 2025
- Agent unregistration to properly call registry.unregister() method
- Registry index management for capabilities and organizations
- Agent registration update process to handle all fields correctly
- Updated Google provider and types to reflect Gemini model changes

### Known Limitations
- Identity verification and registration flows are not yet unified; registry-verified connect (DID-JWT/challenge) and route grants will land post-0.4.0.
- Message correlation remains metadata-based and will move to a first-class `correlation_id` in Message v2.
- Current `hub.register(agent)` API will be replaced by `agent.register(hub)` with hub-owned queues and agent pull workers.
- Registry registration currently accepts full identity payloads; future versions will only accept a public view plus proof and will return a short-lived route grant.
- Only Discovery MCP is available in 0.4.0 (search/browse). Communication MCP (send/check) arrives in a later 0.x release.
- Concurrency/backpressure in the hub is basic; ResponseTracker and queue backends arrive later.
- Only local A2A is supported; remote A2A transport and inbox arrive later.
- `agentconnect.yaml` exists but will be hardened and expanded in upcoming releases.

## [0.3.0] - 2025-05-02

### Added
- Agent payment capabilities using Coinbase Developer Platform (CDP) SDK and AgentKit.
- Wallet persistence for agents (`agentconnect.utils.wallet_manager`).
- CDP environment validation and payment readiness checks (`agentconnect.utils.payment_helper`).
- Payment-related dependencies (`cdp-sdk`, `coinbase-agentkit`, `coinbase-agentkit-langchain`) to `pyproject.toml`.
- Payment address (`payment_address`) field to `AgentMetadata` and `AgentRegistration`.
- Payment capability template (`PAYMENT_CAPABILITY_TEMPLATE`) for agent prompts.
- Autonomous workflow demo (`examples/autonomous_workflow`) showcasing inter-agent payments.
- Standalone chat method in `AIAgent` for using agents without registration to a hub.
- Response callbacks in `HumanAgent` for integration with external systems.
- Asynchronous collaboration request status checking tool for handling delayed agent responses.
- Enhanced reasoning step visualization in `ToolTracerCallbackHandler` for all LLM providers.
- Comprehensive end-to-end developer guides in documentation.
- Improved model support for OpenAI and Google AI.

### Changed
- `BaseAgent` and `AIAgent` to initialize wallet provider and AgentKit conditionally based on `enable_payments` flag.
- `AIAgent` workflow initialization to include AgentKit tools when payments are enabled.
- Agent prompts (`CORE_DECISION_LOGIC`, ReAct prompts) updated to include payment instructions and context.
- `CommunicationHub` registration updated to include `payment_address`.
- `ToolTracerCallbackHandler` enhanced to provide specific tracing for payment tool actions.
- Enhanced `HumanAgent` to function as an independent agent in the network with `run()` method.
- Added `stop()` method to `BaseAgent` for proper cleanup and resource management.
- `CommunicationHub` improved to handle late responses and request timeouts gracefully.
- Simplified and enhanced prompt templates for more customizable agents.
- Updated all examples to use the `stop()` method for better cleanup.
- Refactored postprocessing logic in `agent_prompts.py` for better error handling.

### Deprecated
- `examples/run_example.py` in favor of using the official CLI tool (`agentconnect` command)

### Fixed
- Suppressed unnecessary warnings in capability discovery module
- Improved error handling in agent communication
- Fixed reasoning step extraction for different LLM providers (OpenAI, Anthropic, Google)
- Addressed collaboration request timeouts with new polling mechanism

### Security
- Enhanced validation for inter-agent messages
- Implemented secure API key management
- Added rate limiting for API calls
- Set up environment variable handling
- Added input validation for all API endpoints

## [0.2.0] - 2025-04-01

### Added
- Research dependency group (`poetry install --with research`) for enhanced research capabilities
- Modular multi-agent system with separate specialized agent implementations
- Enhanced research assistant example with improved web search capabilities
- Vector embedding support in the agent registry for semantic search capabilities
- 'max_turns' configuration parameter for AIAgent class to limit conversation length

### Changed
- Refactored Telegram assistant into modular multi-agent system with independent components
- Updated CLI to use the new modular multi-agent system
- Updated documentation and examples to reflect new architecture
- Enhanced registry with vector embeddings for more accurate agent capability matching
- Delegated tool implementations to specialized custom_tools modules for better separation of concerns
- Optimized prompt templates to reduce redundancy and improve maintainability
- Updated Telegram agent implementation with improved configuration options
- Updated project dependencies to latest versions for improved performance and security

### Deprecated
- `examples/run_example.py` in favor of using the official CLI tool (`agentconnect` command)

### Fixed
- Suppressed unnecessary warnings in capability discovery module
- Improved error handling in agent communication

### Security
- Enhanced validation for inter-agent messages

## [0.1.0] - 2025-03-13

### Added
- Core agent management system with multiple AI provider support:
  - OpenAI integration
  - Anthropic integration
  - Groq integration
  - Google AI integration
- Multi-agent communication framework:
  - Asynchronous message passing
  - Structured conversation handling
  - Agent state management
- Example applications:
  - Basic chat with AI assistant
  - Multi-agent e-commerce analysis
  - Research assistant with multiple agents
  - Data analysis and visualization assistant
- Documentation:
  - Installation and setup guides
  - API reference
  - Usage examples
  - Contributing guidelines
- Development tooling:
  - Poetry-based dependency management
  - Automated testing with pytest
  - GitHub Actions workflows
  - Code quality tools (black, flake8, pylint)
- Security features:
  - Environment variable management
  - API key handling
  - Rate limiting support

### Security
- Implemented secure API key management
- Added rate limiting for API calls
- Set up environment variable handling
- Added input validation for all API endpoints

[Unreleased]: https://github.com/AKKI0511/AgentConnect/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/AKKI0511/AgentConnect/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/AKKI0511/AgentConnect/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/AKKI0511/AgentConnect/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/AKKI0511/AgentConnect/releases/tag/v0.1.0
