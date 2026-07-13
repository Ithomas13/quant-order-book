"""Real MCP client test: spawns mcp_server.py as a subprocess over stdio,
connects with an actual MCP ClientSession, lists tools, and calls them —
proving the server is a genuine, connectable MCP endpoint, not just Python
functions wearing an @mcp.tool() decorator that nothing ever calls over the
protocol.

Run: research/.venv/bin/python research/test_mcp_server.py
"""

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

REPO_ROOT = Path(__file__).parent.parent
SERVER_SCRIPT = str(REPO_ROOT / "research" / "mcp_server.py")
PYTHON = str(REPO_ROOT / "research" / ".venv" / "bin" / "python")


async def main() -> int:
    csv_path = sys.argv[1] if len(sys.argv) > 1 else str(REPO_ROOT / "data" / "ci_smoke_trades.csv")

    server_params = StdioServerParameters(command=PYTHON, args=[SERVER_SCRIPT])

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await session.list_tools()
            tool_names = {t.name for t in tools.tools}
            print(f"Connected. Tools exposed over MCP: {sorted(tool_names)}")
            assert {"run_replay", "backtest_signal", "list_replay_cache"} <= tool_names, \
                "expected tools missing from the live MCP server's tool list"

            def tool_text(result) -> str:
                return result.content[0].text if result.content else "[]"

            empty_cache = await session.call_tool("list_replay_cache", {})
            print(f"list_replay_cache (before): {tool_text(empty_cache)}")

            replay_result = await session.call_tool("run_replay", {"csv_path": csv_path})
            replay_data = json.loads(replay_result.content[0].text)
            print(f"run_replay: {replay_data}")
            assert replay_data["n"] > 0, "expected a non-empty replay over MCP"

            backtest_result = await session.call_tool(
                "backtest_signal", {"csv_path": csv_path, "window": 10, "horizon": 50})
            backtest_data = json.loads(backtest_result.content[0].text)
            print(f"backtest_signal: window={backtest_data['window']} "
                  f"test_n={backtest_data['test']['n']} "
                  f"hit_rate={backtest_data['test']['hit_rate']}")
            assert backtest_data["window"] == 10
            assert "test_economics" in backtest_data

            full_cache = await session.call_tool("list_replay_cache", {})
            full_cache_text = tool_text(full_cache)
            print(f"list_replay_cache (after): {full_cache_text}")
            assert csv_path in full_cache_text

    print("\nALL MCP SERVER TESTS PASSED (real stdio round trip, not a mock)")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
