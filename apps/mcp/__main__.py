"""``python -m apps.mcp`` connects an AI application, such as Claude, to a running JARVIS TRADER.

The AI application starts this program itself and talks to it over standard input and output, so nothing else may be
printed there. ``python -m apps.mcp --config`` prints the settings to paste into the AI application.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from apps.mcp.address import check_address
from core.configuration.envfile import environment
from core.exceptions import ConfigurationError

ROOT = Path(__file__).resolve().parents[2]


def client_config(url: str, api_key: str) -> dict[str, object]:
    """What Claude Desktop and most other MCP clients expect. It holds this computer's own paths."""
    entry = {
        "command": sys.executable,
        "args": ["-m", "apps.mcp"],
        "env": {"PYTHONPATH": str(ROOT), "JARVIS_MCP_URL": url, "JARVIS_MCP_API_KEY": api_key},
    }
    return {"mcpServers": {"jarvis-trader": entry}}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Connect an AI application to a running JARVIS TRADER.")
    parser.add_argument("--config", action="store_true", help="print the settings for the AI application, then exit")
    args = parser.parse_args(argv)
    try:
        from apps.mcp.server import Application, build_server
    except ImportError:
        print("The 'mcp' package is missing. Run: pip install -r requirements.txt", file=sys.stderr)
        return 2
    values = environment()
    try:
        url = check_address(
            values.get("JARVIS_MCP_URL", "").strip()
            or f"http://127.0.0.1:{values.get('JARVIS_PORT', '').strip() or 8000}"
        )
        if args.config:
            print(json.dumps(client_config(url, "PASTE-YOUR-KEY-HERE"), indent=2))
            return 0
        server = build_server(Application(url, values.get("JARVIS_MCP_API_KEY", "")))
    except ConfigurationError as exc:
        print(f"The connection cannot start: {exc.message}", file=sys.stderr)
        return 2
    server.run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
