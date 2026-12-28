# Release notes: JARVIS TRADER MAXIMUS OMEGA 4.4.0

**State:** a research and paper-trading application. Real-money trading is off, and there is no code that can send a
real order. Nothing has been tagged, published, or deployed.

This build replaces the earlier 4.4.0 code. See [CHANGELOG.md](CHANGELOG.md) for what changed,
[KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md) for what it cannot do, and
[docs/READINESS.md](docs/READINESS.md) for what has been checked.

## If you used the earlier version

- Back up your database first, then follow the upgrade steps in [docs/OPERATIONS.md](docs/OPERATIONS.md).
- Your old paper orders are kept and labelled simulated, because their prices were made up.
- You need to sign in again. API keys made with the earlier version keep working with the permissions they were
  given, and the default then included paper trading, so revoke any you no longer use.
