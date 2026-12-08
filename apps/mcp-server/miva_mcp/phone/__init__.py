"""miva-phone-mcp: the paired phone's tools (the Linux phone edge, apps/phone-edge) as their own MCP server.

Same guardrails as every other tool: each call goes through the shared `Dispatcher` (tool_access.yaml, actions.yaml,
kill switch, per-incident limit, approvals, audit). Only the MCP endpoint is separate: `/phone/agents/<agent>/mcp`.
"""

from .bindings import PHONE_TOOLS, bind_phone_tools
from .tools import SERVER_NAME, register_phone_tools

__all__ = ["PHONE_TOOLS", "SERVER_NAME", "bind_phone_tools", "register_phone_tools"]
