# Use it from Claude and other AI apps

The [Model Context Protocol](https://modelcontextprotocol.io) (MCP) lets an AI app use other programs as tools. With
this connection you can ask the Claude app "What does JARVIS say about Reliance?" and it runs the agents on your
computer and explains the result. It needs no API key from Anthropic; your Claude plan's own limits apply.

What the tools return, including your paper account, is sent to the AI app's provider as part of your conversation.

## Set it up with Claude Desktop

1. Start JARVIS TRADER and leave it running.
2. On its Settings page choose **Create a key** with the permissions `read` and `analyze`. Copy the key.
3. In the JARVIS TRADER folder, print the settings with the Python that has the packages:

   ```powershell
   & "$env:LOCALAPPDATA\JarvisTrader\venv\Scripts\python.exe" -m apps.mcp --config
   ```

   On macOS and Linux: `.venv/bin/python -m apps.mcp --config`
4. Open `%APPDATA%\Claude\claude_desktop_config.json` on Windows, or
   `~/Library/Application Support/Claude/claude_desktop_config.json` on macOS. Make the file if it is missing. Paste the
   printed text and put your key in place of `PASTE-YOUR-KEY-HERE`. If the file already has text, add only the
   `jarvis-trader` part inside its `mcpServers`.
5. Quit Claude completely and open it again.

Other apps that start MCP servers over standard input and output take the same command, arguments, and variables.

## Tools

| Tool | What it does |
|---|---|
| `find_instruments` | Finds a symbol by name |
| `get_price`, `get_price_history` | Prices with their source and age |
| `technical_analysis` | Indicators, trend, levels, and patterns |
| `ask_jarvis` | Asks the supervisor, which runs several agents and checks them against each other |
| `list_agents`, `run_agents` | The 130 agents, one by one |
| `list_strategies`, `backtest_strategy` | Back-tests with costs and checks for luck |
| `paper_account`, `risk_report` | Your paper account and its risk |

## What it cannot do

- It has no tool that places, changes, or closes an order, even in the paper account and whatever the key allows.
- It works through an API key, so the key's permissions, the request limits, and the audit log apply. Revoke the key
  on the Settings page to end the connection.
- The key is sent without encryption only inside this computer. Any other address must begin with `https://`.

## Settings

| Name | Default | Meaning |
|---|---|---|
| `JARVIS_MCP_API_KEY` | none | The key from the Settings page |
| `JARVIS_MCP_URL` | `http://127.0.0.1:8000` | Where JARVIS TRADER runs |

It was tested with the official MCP client on real prices. It has not been tried inside the Claude app itself.
