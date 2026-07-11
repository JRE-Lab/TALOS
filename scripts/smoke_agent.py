"""Day-1 verification: Agents SDK end-to-end smoke — key, Runner, structured output.

Run: uv run python scripts/smoke_agent.py
Also produces one trace; check platform.openai.com/traces for visibility
(if invisible, set OPENAI_AGENTS_DISABLE_TRACING=1 per TALOS_BUILD.md §11).
"""
import asyncio
import os

from dotenv import load_dotenv

load_dotenv()

from agents import Agent, Runner  # noqa: E402
from pydantic import BaseModel  # noqa: E402


class Ping(BaseModel):
    ok: bool
    word: str


async def main() -> None:
    for tier in ("TALOS_MONITOR_MODEL", "TALOS_PLANNER_MODEL"):
        model = os.environ[tier]
        agent = Agent(
            name="smoke",
            instructions="Respond with ok=true and word='talos'.",
            model=model,
            output_type=Ping,
        )
        result = await Runner.run(agent, "ping")
        out: Ping = result.final_output
        status = "PASS" if (out.ok and out.word == "talos") else f"UNEXPECTED: {out!r}"
        print(f"{tier}={model}: {status}")


if __name__ == "__main__":
    asyncio.run(main())
