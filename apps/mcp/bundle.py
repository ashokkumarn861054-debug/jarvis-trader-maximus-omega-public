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

_START = '''"""Starts the connection from the folder where APEX-QUANTUM is installed."""

import os
import runpy
import sys

home = os.environ["APEX_MCP_HOME"]
if not os.path.isfile(os.path.join(home, "apps", "mcp", "__main__.py")):
    sys.exit(f"APEX-QUANTUM is no longer in {home}. Download the connection file again from its Settings page.")
sys.path.insert(0, home)
runpy.run_module("apps.mcp", run_name="__main__")
'''


def manifest(url: str, tools: Mapping[str, str], *, python: str, platform: str, root: Path = ROOT) -> dict[str, Any]:
    """See https://github.com/modelcontextprotocol/mcpb/blob/main/MANIFEST.md."""
    return {
        "manifest_version": "0.3",
        "name": "apex-quantum",
        "display_name": "APEX-QUANTUM",
        "version": APP_VERSION,
        "description": "Prices, analysis agents, back-tests, and your paper account from APEX-QUANTUM.",
        "long_description": (
            "Start APEX-QUANTUM first and keep it running. Claude can then read prices with their source, run the "
            "agents and back-tests, and see your paper account. It cannot place, change, or close an order. What it "
            "reads becomes part of your conversation with Claude."
        ),
        "author": {"name": "APEX-QUANTUM"},
        "icon": "icon.png",
        "server": {
            "type": "python",
            "entry_point": "server/main.py",
            "mcp_config": {
                "command": python,
                "args": ["${__dirname}/server/main.py"],
                "env": {
                    "APEX_MCP_HOME": str(root),
                    "APEX_MCP_URL": url,
                    "APEX_MCP_API_KEY": "${user_config.api_key}",
                },
            },
        },
        "tools": [{"name": name, "description": text} for name, text in tools.items()],
        "user_config": {
            "api_key": {
                "type": "string",
                "title": "APEX-QUANTUM key",
                "description": 'Choose "Create its key" on the Settings page of APEX-QUANTUM, and paste the key here.',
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
