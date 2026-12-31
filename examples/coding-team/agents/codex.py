"""A Codex teammate that can ask other Team members for help."""

import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from openai_codex import ApprovalMode, AsyncCodex, CodexConfig, Sandbox

from agentconnect import AgentProfile, BaseAgent, Context, MailboxMessage, Skill

ROOT = str(Path(__file__).resolve().parents[1])


class CodexAgent(BaseAgent):
    stateful_threads = True
    profile = AgentProfile(
        summary="Plans changes and consults teammates about implementation and tests.",
        skills=[
            Skill(
                name="design", description="Design interfaces and compare approaches."
            )
        ],
    )

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        team = self.team_mcp()
        # Override the desktop's project server on launch and on every thread.
        self.server = {
            "url": team.url,
            "bearer_token_env_var": "TEAM_MCP_TOKEN",
            "enabled": True,
            "required": True,
        }
        overrides = [
            f"mcp_servers.team.{key}={json.dumps(value)}"
            for key, value in self.server.items()
        ]
        api_key = os.getenv("OPENAI_API_KEY")
        if api_key:
            overrides.append('cli_auth_credentials_store="ephemeral"')
        config = CodexConfig(
            cwd=ROOT,
            env=team.bearer_env("TEAM_MCP_TOKEN"),
            config_overrides=tuple(overrides),
        )
        async with AsyncCodex(config) as client:
            if api_key:
                await client.login_api_key(api_key)
            self.client = client
            yield

    async def handle(self, message: MailboxMessage, ctx: Context) -> str | None:
        if message.kind != "request":
            return None

        options: dict[str, Any] = {
            "cwd": ROOT,
            "sandbox": Sandbox.read_only,
            "approval_mode": ApprovalMode.deny_all,
            "config": {"mcp_servers": {"team": self.server}},
        }
        previous = ctx.thread_state.get("codex")
        if previous:
            thread = await self.client.thread_resume(previous, **options)
        else:
            thread = await self.client.thread_start(**options)

        prompt = f"Request from {ctx.sender}:\n{message.content}"
        if not previous and (message.seq or 0) > 1:
            prompt += f"\nRecover context with Team get_history for thread_id {ctx.thread_id}."
        turn = await thread.turn(prompt)
        try:
            result = await turn.run()
        except BaseException:
            with suppress(Exception):
                await asyncio.wait_for(turn.interrupt(), timeout=5)
            raise

        if result.status.value != "completed" or not result.final_response:
            raise RuntimeError(f"Codex ended with {result.status.value}")
        ctx.thread_state["codex"] = thread.id
        return result.final_response
