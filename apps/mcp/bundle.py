"""The file that adds the connection to the Claude app: an MCP Bundle, which Claude installs after a double-click.

It is made for one computer, because it names the Python and the folder that this application runs from. It holds no
key: Claude asks for the key while installing and keeps it in the computer's own password store.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from core.configuration.settings import APP_VERSION

ROOT = Path(__file__).resolve().parents[2]
_ICON = ROOT / "apps" / "web" / "assets" / "icon-512.png"
#: Zip files hold a date. A fixed one makes the same settings give the same file.
_DATE = (2026, 1, 1, 0, 0, 0)

_START = '''"""Starts the connection from the folder where JARVIS TRADER is installed."""

import os
import runpy
import sys

home = os.environ["JARVIS_MCP_HOME"]
if not os.path.isfile(os.path.join(home, "apps", "mcp", "__main__.py")):
    sys.exit(f"JARVIS TRADER is no longer in {home}. Download the connection file again from its Settings page.")
sys.path.insert(0, home)
runpy.run_module("apps.mcp", run_name="__main__")
'''


def manifest(url: str, tools: Mapping[str, str], *, python: str, platform: str, root: Path = ROOT) -> dict[str, Any]:
    """See https://github.com/modelcontextprotocol/mcpb/blob/main/MANIFEST.md."""
    return {
        "manifest_version": "0.3",
        "name": "jarvis-trader",
        "display_name": "JARVIS TRADER",
        "version": APP_VERSION,
        "description": "Prices, analysis agents, back-tests, and your paper account from JARVIS TRADER.",
        "long_description": (
            "Start JARVIS TRADER first and keep it running. Claude can then read prices with their source, run the "
            "agents and back-tests, and see your paper account. It cannot place, change, or close an order. What it "
            "reads becomes part of your conversation with Claude."
        ),
        "author": {"name": "JARVIS TRADER"},
        "icon": "icon.png",
        "server": {
            "type": "python",
            "entry_point": "server/main.py",
            "mcp_config": {
                "command": python,
                "args": ["${__dirname}/server/main.py"],
                "env": {
                    "JARVIS_MCP_HOME": str(root),
                    "JARVIS_MCP_URL": url,
                    "JARVIS_MCP_API_KEY": "${user_config.api_key}",
                },
            },
        },
        "tools": [{"name": name, "description": text} for name, text in tools.items()],
        "user_config": {
            "api_key": {
                "type": "string",
                "title": "JARVIS TRADER key",
                "description": 'Choose "Create its key" on the Settings page of JARVIS TRADER, and paste the key here.',
                "sensitive": True,
                "required": True,
            }
        },
        "compatibility": {"platforms": [platform]},
    }


def build_bundle(details: Mapping[str, Any]) -> bytes:
    """The finished ``.mcpb`` file for a manifest."""
    parts = {
        "manifest.json": json.dumps(details, indent=2).encode(),
        "server/main.py": _START.encode(),
        "icon.png": _ICON.read_bytes(),
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, content in parts.items():
            bundle.writestr(zipfile.ZipInfo(name, _DATE), content, zipfile.ZIP_DEFLATED)
    return out.getvalue()
