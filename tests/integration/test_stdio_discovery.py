# ABOUTME: Exercises MCP initialization and tool discovery through the real stdio server.
# ABOUTME: Detects SDK compatibility failures without a Substack account or external calls.

import sys
import tempfile
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@pytest.mark.integration
async def test_stdio_server_initializes_and_discovers_tools():
    root = Path(__file__).resolve().parents[2]
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "src.server"],
        cwd=str(root),
    )
    with tempfile.TemporaryFile(mode="w+") as errors:
        with anyio.fail_after(15):
            async with stdio_client(params, errlog=errors) as (read, write):
                async with ClientSession(read, write) as session:
                    initialized = await session.initialize()
                    tools = await session.list_tools()

    assert initialized.serverInfo.name == "substack-mcp"
    assert len(tools.tools) == 29
    assert "create_formatted_post" in {tool.name for tool in tools.tools}
