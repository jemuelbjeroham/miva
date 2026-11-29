"""Executor agent (small Gemini model): follows a `Plan` step by step via the MIVA MCP server (dispatcher).
If a step's result doesn't match `expected`, stop and hand back to the troubleshooting agent to re-plan."""

# TODO: implement. Load the system prompt from prompts/executor.md
