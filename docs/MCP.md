# Use it from Claude and other AI apps

The [Model Context Protocol](https://modelcontextprotocol.io) (MCP) lets an AI app use other programs as tools. With
this connection you can ask the Claude app "What does JARVIS say about Reliance?" and it runs the agents on your
computer and explains the result. It needs no API key from Anthropic; your Claude plan's own limits apply.

What the tools return, including your paper account, is sent to the AI app's provider as part of your conversation.

## Set it up with the Claude app

On the computer where JARVIS TRADER runs, open its **Settings** page and find "Use it from the Claude app".

1. Choose **Get the connection file**. It is called `jarvis-trader.mcpb`.
2. Choose **Create its key** and copy the key. It can read and run analyses, and it cannot trade.
3. Double-click the file. Claude opens, shows what it will install, and asks for the key. It keeps the key in the
   password store of the computer.

If a double-click does nothing, open Claude's settings, then Extensions, Advanced settings, and Install Extension, and
choose the file. JARVIS TRADER must be running while you use it. If you move its folder or
start a newer version from another one, get the file again.

## Set it up with another AI app

Print the settings and paste them into the app's own MCP configuration, with a key from the Settings page:

```powershell
& "$HOME\.jarvis-trader\venv\Scripts\python.exe" -m apps.mcp --config
```

On macOS and Linux: `.venv/bin/python -m apps.mcp --config`

## Tools

| Tool | What it does |
|---|---|
| `find_instruments` | Finds a symbol by name |
| `get_price`, `get_price_history` | Prices with their source and age |
| `technical_analysis` | Indicators, trend, levels, and patterns |
| `price_range` | How far the price could move, and how often such a range held before |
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

It was tested with the official MCP client on real prices, and the connection file with the official MCP Bundle tool. It
has not been tried inside the Claude app itself.
