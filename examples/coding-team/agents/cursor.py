"""A Cursor teammate that explores the project and proposes changes."""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from cursor_sdk import AgentOptions, AsyncClient, HttpMcpServerConfig, LocalAgentOptions

from agentconnect import AgentProfile, BaseAgent, Context, MailboxMessage, Skill

ROOT = str(Path(__file__).resolve().parents[1])


class CursorAgent(BaseAgent):
    stateful_threads = True
    profile = AgentProfile(
        summary="Explores the project and proposes implementations.",
        skills=[
            Skill(
                name="implementation",
                description="Read source and propose code changes.",
            )
        ],
    )

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        async with await AsyncClient.launch_bridge(workspace=ROOT) as client:
            self.client = client
            yield

    async def handle(self, message: MailboxMessage, ctx: Context) -> str | None:
        if message.kind != "request":
            return None

        team = self.team_mcp()
        options = AgentOptions(
            api_key=os.environ["CURSOR_API_KEY"],
            model=os.getenv("CURSOR_MODEL", "composer-2.5"),
            tools=["read", "grep", "glob", "ls", "mcp"],
            local=LocalAgentOptions(cwd=ROOT, setting_sources=[]),
            mcp_servers={
                "team": HttpMcpServerConfig(url=team.url, headers=team.headers())
            },
        )
        agents = self.client.agents
        previous = ctx.thread_state.get("cursor")
        if previous:
            agent = await agents.resume(previous, options)
        else:
            agent = await agents.create(options)

        async with agent:
            prompt = f"Request from {ctx.sender}:\n{message.content}"
            if not previous and (message.seq or 0) > 1:
                prompt += f"\nRecover context with Team get_history for thread_id {ctx.thread_id}."
            run = await agent.send(prompt)
            try:
                result = await run.wait()
            finally:
                if run.status == "running":
                    with suppress(Exception):
                        await asyncio.wait_for(run.cancel(), timeout=5)

            if result.status != "finished" or not result.result:
                raise RuntimeError(f"Cursor ended with {result.status}")
            ctx.thread_state["cursor"] = agent.agent_id
            return result.result
