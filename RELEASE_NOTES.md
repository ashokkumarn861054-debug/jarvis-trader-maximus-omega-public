# Release notes: APEX-QUANTUM TRADING SYSTEM 5.0.0

**State:** release candidate, not tagged, published, or deployed. Research and paper trading work from the first start.
Real orders exist and are switched off; they were tested against a pretend broker only.

[CHANGELOG.md](CHANGELOG.md) says what is new, [docs/VERIFICATION_REPORT.md](docs/VERIFICATION_REPORT.md) what was
checked, and [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md) what it cannot do.

## If you used JARVIS TRADER 4.4

- Close it, download and unpack this version, and double-click its `start.bat`. It finds your account, settings, and
  paper trades. The database is copied before it is changed.
- You sign in once more.
- In the Claude app, remove the old "jarvis-trader" connection and add the new file from the Settings page.
- Settings that begin with `JARVIS_` still work. New ones begin with `APEX_`.

## If you used a version before that

- Your old paper orders are kept and labelled simulated, because their prices were made up.
- API keys made then keep the permissions they were given, and the default included paper trading. Revoke any you no
  longer use.

## Going back

Install the older version and restore the copy `apex-before-…` from the `backups` folder
([steps](docs/OPERATIONS.md)). An older version cannot read a newer database.
