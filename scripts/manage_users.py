"""Accounts from the server's command line, which works even when registration is closed.

python -m scripts.manage_users list
python -m scripts.manage_users create EMAIL [--role admin|trader|viewer]
python -m scripts.manage_users reset-password EMAIL
python -m scripts.manage_users set-role EMAIL ROLE
python -m scripts.manage_users disable EMAIL   (or enable)
python -m scripts.manage_users clear-authenticator EMAIL   (when someone has lost the app)

A new password is asked for at the terminal, or read from APEX_NEW_PASSWORD. It is never taken as an argument,
because arguments are visible to other users of the machine.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from collections.abc import Sequence

from core.configuration.envfile import environment
from core.configuration.settings import Settings
from core.exceptions import ApexError
from infrastructure.database.migrate import upgrade_database
from infrastructure.database.session import DatabaseManager
from services.accounts.permissions import ROLES
from services.accounts.service import AccountService


def _password() -> str:
    supplied = os.environ.get("APEX_NEW_PASSWORD")
    if supplied:
        return supplied
    first = getpass.getpass("New password: ")
    if getpass.getpass("Again: ") != first:
        raise SystemExit("The passwords differ.")
    return first


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage APEX-QUANTUM accounts.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    create = commands.add_parser("create")
    create.add_argument("email")
    create.add_argument("--role", choices=sorted(ROLES))
    for name in ("reset-password", "disable", "enable", "clear-authenticator"):
        commands.add_parser(name).add_argument("email")
    role = commands.add_parser("set-role")
    role.add_argument("email")
    role.add_argument("role", choices=sorted(ROLES))
    args = parser.parse_args(argv)

    try:
        settings = Settings.from_env(environment())
        if settings.auto_create_schema:
            upgrade_database(settings.database_url)
        db = DatabaseManager(settings.database_url, audit_secret=settings.secret_key)
        accounts = AccountService(db, settings)
        if args.command == "list":
            for entry in accounts.users():
                state = "" if entry["active"] else " (disabled)"
                print(f"{entry['email']}  {entry['role']}{state}")
        elif args.command == "create":
            made = accounts.register(args.email, _password(), role=args.role, force=True)
            print(f"Created {made.email} as {made.role}.")
        else:
            user = accounts.user_by_email(args.email)
            if args.command == "reset-password":
                accounts.set_password(user.id, _password())
                print("Password changed. Existing sessions are signed out.")
            elif args.command == "clear-authenticator":
                gone = accounts.clear_second_factor(user.id)
                print("Authenticator removed. Real orders are blocked until a new one is set up." if gone
                      else "This account has no authenticator.")  # fmt: skip
            else:
                changes = {"role": args.role} if args.command == "set-role" else {"active": args.command == "enable"}
                result = accounts.update_user("operator", user.id, **changes)
                print(f"{args.email}: {result['role']}, {'active' if result['active'] else 'disabled'}.")
        db.dispose()
        return 0
    except ApexError as exc:
        print(f"Not done: {exc.message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
