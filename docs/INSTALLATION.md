# Installation

You need Python 3.11 or newer. For reading the text in chart screenshots you also need
[Tesseract](https://github.com/tesseract-ocr/tesseract); everything else works without it.

An ordinary computer is enough: no graphics card is used, and with two processor cores the server starts in about 2
seconds and takes 240 to 400 MB of memory, besides the browser. The installed packages take about 600 MB of disk, and
those of the desktop companion 250 MB. To measure your own computer, run `python scripts/measure_pc.py`.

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

1. Install Python from <https://www.python.org/downloads/>. Any version from 3.11 works.
2. Unpack the downloaded zip: right-click it and choose "Extract All". Keep the folder inside your own user folder,
   such as Downloads or Documents, where other people who use the computer cannot read it.
3. Double-click `start.bat`. Windows may warn about an unknown publisher, because the file is not signed: choose
   **More info**, then **Run anyway**. If it offers no such choice, see [If Windows blocks it](#if-windows-blocks-it).

The first start takes a few minutes and asks whether you have an Upstox account. The browser opens by itself. Closing
the black window stops the application.

The start file keeps your data in `.apex-quantum\data` in your user folder and your settings in `.apex-quantum\.env`,
so both stay when you delete the downloaded folder. The installed packages are there too, because Windows refuses paths
over 260 characters and a long download folder name reaches that.

**A newer version:** close the black window, download and unpack it, and double-click its `start.bat`. It finds your
account and settings. If you use the connection to the Claude app, get its file again on the Settings page.

**From JARVIS TRADER 4.4:** the same. If your user folder has `.jarvis-trader`, the start file goes on using that folder
and the database in it, so nothing has to be copied. You sign in once more. In the Claude app, remove the old
"jarvis-trader" connection before you add the new one.

To install by hand, unpack to a short folder first, such as `apex` in your user folder:

```powershell
cd $HOME\apex
py -3 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m apps.api
```

To read text in chart screenshots, also install Tesseract with the
[installer for Windows](https://github.com/UB-Mannheim/tesseract/wiki). The application finds it in its usual folder.

### If Windows blocks it

Smart App Control, a protection of Windows 11, runs only programs that are signed or that Microsoft knows. It
[allows no exceptions](https://support.microsoft.com/windows/smart-app-control-faq-285ea03d-fa88-4d56-882e-6698afdb7003)
for single programs. Nothing in this application is signed, and it could not be tried on such a computer.

- **It blocks `start.bat`.** Right-click the downloaded zip, choose **Properties**, tick **Unblock**, choose **OK**,
  and unpack it again. Windows then no longer treats the files as a download. Do this only with files you trust.
- **It blocks one of the packages.** The black window then speaks of a "control policy". The only way around it is to
  turn Smart App Control off (Windows Security, then App & browser control). That takes a protection away from the
  whole computer, so weigh it first. Windows with recent updates lets you turn it on again.

### Other systems

On macOS and Linux, `python3 start.py` does the same as `start.bat`, with the packages in `.venv`. macOS 15 or newer
is needed, because the picture library has no build for older ones. GitHub installs and tests the application on
Windows and Linux; macOS has not been tried.

## First use

1. Open <http://127.0.0.1:8000> and register. The first account on the server is its administrator. The password needs
   12 characters; a few unrelated words work well.
2. For Indian shares and indices, answer yes at the first start, or set `APEX_UPSTOX_PRIVATE_USE_ACK=true` in `.env`
   and restart. It confirms that you hold an Upstox account and use its prices only for yourself. No Upstox login is
   needed for price history.
3. For other markets, add a free Twelve Data or Alpha Vantage key ([MARKETS.md](MARKETS.md)), or import your own
   price file on the System page.
4. Open an instrument, then try the assistant, the strategy lab, and a paper order.
5. For the hologram on your desktop, double-click `companion.bat` while the application runs, press **Connect**, and
   allow the code that both show ([DESKTOP_COMPANION.md](desktop/DESKTOP_COMPANION.md)).

To try the screens without any price source, set `APEX_SIMULATION_ENABLED=true`. Everything is then labelled
simulated, and no result says anything about a real market.

Your data is the database, the keys, and encrypted uploads. The start file keeps it in `.apex-quantum/data` in your
user folder; an installation by hand uses the `data` folder it was started in. Back it up with
`python -m scripts.backup create` ([OPERATIONS.md](OPERATIONS.md)).

## Open it on your phone

The phone must be on the same Wi-Fi as the computer.

1. Register your account on the computer first. The first account is the administrator, so another device cannot make
   it.
2. Put `APEX_HOST=0.0.0.0` and `APEX_REGISTRATION_OPEN=false` in `.env` and restart. If the computer's firewall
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
