# Installation

You need Python 3.11 or newer. For reading the text in chart screenshots you also need
[Tesseract](https://github.com/tesseract-ocr/tesseract); everything else works without it.

## Linux and macOS

```bash
git clone https://github.com/ashokkumarn861054-debug/jarvis-trader-maximus-omega-public.git
cd jarvis-trader-maximus-omega-public
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # optional, see CONFIGURATION.md
python -m apps.api
```

Tesseract: `sudo apt-get install tesseract-ocr tesseract-ocr-eng` or `brew install tesseract`.

## Windows (PowerShell)

```powershell
git clone https://github.com/ashokkumarn861054-debug/jarvis-trader-maximus-omega-public.git
cd jarvis-trader-maximus-omega-public
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
python -m apps.api
```

These Windows and macOS steps are the standard ones. They were built and tested on Linux only.

## First use

1. Open <http://127.0.0.1:8000> and register. The first account on the server is its administrator. The password needs
   12 characters; a few unrelated words work well.
2. For Indian shares and indices, set `JARVIS_UPSTOX_PRIVATE_USE_ACK=true` in `.env` and restart. It confirms that you
   hold an Upstox account and use its prices only for yourself. No Upstox login is needed for price history.
3. For other markets, add a free Twelve Data or Alpha Vantage key ([MARKETS.md](MARKETS.md)), or import your own
   price file on the System page.
4. Open an instrument, then try the assistant, the strategy lab, and a paper order.

To try the screens without any price source, set `JARVIS_SIMULATION_ENABLED=true`. Everything is then labelled
simulated, and no result says anything about a real market.

Your data lives in the `data` folder: the database, the keys, and encrypted uploads. Back it up with
`python -m scripts.backup create` ([OPERATIONS.md](OPERATIONS.md)).

## If it does not start

See [OPERATIONS.md](OPERATIONS.md#troubleshooting).
