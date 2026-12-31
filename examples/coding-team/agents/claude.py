"""A Claude teammate that reviews proposals and designs tests."""

from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, ResultMessage

from agentconnect import AgentProfile, BaseAgent, Context, MailboxMessage, Skill

ROOT = str(Path(__file__).resolve().parents[1])


class ClaudeAgent(BaseAgent):
    stateful_threads = True
    profile = AgentProfile(
        summary="Reviews proposed changes and checks edge cases.",
        skills=[
            Skill(
                name="testing", description="Design tests and review code for defects."
            )
        ],
    )

    async def handle(self, message: MailboxMessage, ctx: Context) -> str | None:
        if message.kind != "request":
            return None

        team = self.team_mcp()
        previous = ctx.thread_state.get("claude")
        options = ClaudeAgentOptions(
            cwd=ROOT,
            resume=previous,
            tools=["Read", "Glob", "Grep"],
            allowed_tools=["Read", "Glob", "Grep", "mcp__team__*"],
            permission_mode="dontAsk",
            setting_sources=[],
            strict_mcp_config=True,
            mcp_servers={
                "team": {
                    "type": "http",
                    "url": team.url,
                    "headers": team.headers(),
                }
            },
            max_turns=12,
            max_budget_usd=1.0,
        )
        prompt = f"Request from {ctx.sender}:\n{message.content}"
        if not previous and (message.seq or 0) > 1:
            prompt += f"\nRecover context with Team get_history for thread_id {ctx.thread_id}."
        async with ClaudeSDKClient(options=options) as client:
            await client.query(prompt)
            async for result in client.receive_response():
                if isinstance(result, ResultMessage):
                    if result.is_error or not result.result:
                        raise RuntimeError(f"Claude ended with {result.subtype}")
                    ctx.thread_state["claude"] = result.session_id
                    return result.result
        raise RuntimeError("Claude returned no result")
