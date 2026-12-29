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

## Windows

1. Install Python 3.11 or newer from <https://www.python.org/downloads/> and tick "Add python.exe to PATH".
2. Unpack the downloaded zip. Do not start it from inside the zip.
3. Double-click `start.bat`. If Windows warns about an unknown publisher, that is because the file is not signed.

The first start takes a few minutes and asks whether you have an Upstox account. The browser opens by itself. Closing
the black window stops the application; your data stays in the `data` folder.

`start.bat` keeps the installed packages in `%LOCALAPPDATA%\JarvisTrader\venv`, because Windows refuses paths over 260
characters and a long download folder name reaches that. To install by hand, use a short folder such as `C:\jarvis`:

```powershell
py -3 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m apps.api
```

On macOS and Linux, `python3 start.py` does the same as `start.bat`, with the packages in `.venv`.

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

## Open it on your phone

The phone must be on the same Wi-Fi as the computer.

1. Register your account on the computer first: the first account is the administrator.
2. Put `JARVIS_HOST=0.0.0.0` and `JARVIS_REGISTRATION_OPEN=false` in `.env` and restart. If the computer's firewall
   asks, allow private networks only.
3. Find the computer's address: `ipconfig` on Windows (the IPv4 address), `ipconfig getifaddr en0` on macOS, or
   `hostname -I` on Linux.
4. On the phone, open that address with `http://` in front and `:8000` behind, for example
   `http://192.168.1.20:8000`.

This connection is not encrypted. Use it only on a home network you trust, and remove the first line from `.env` when
you no longer need it. Installing the page as an app needs HTTPS ([DEPLOYMENT.md](DEPLOYMENT.md)). These steps were
tried over a network address in a browser set to a phone's screen, not on a real phone.

## If it does not start

See [OPERATIONS.md](OPERATIONS.md#troubleshooting).
