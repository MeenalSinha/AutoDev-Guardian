"""
RepoTask Forge management CLI.

Usage:
    python manage.py bootstrap-admin --username admin --email admin@example.com
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core.bootstrap import BootstrapError, bootstrap_admin_user  # noqa: E402
from core.config import get_settings  # noqa: E402
from core.database import configure_database, create_tables, get_db  # noqa: E402
from core.logging_config import setup_logging  # noqa: E402


def _resolve_password(password_env: str | None) -> str:
    if password_env:
        value = os.environ.get(password_env, "")
        if not value:
            raise BootstrapError(f"Environment variable '{password_env}' is empty or unset.")
        return value
    pw1 = getpass.getpass("Enter administrator password: ")
    pw2 = getpass.getpass("Confirm administrator password: ")
    if pw1 != pw2:
        raise BootstrapError("Entered passwords do not match.")
    return pw1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="RepoTask Forge management CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    boot = sub.add_parser("bootstrap-admin", help="Create initial administrator account")
    boot.add_argument("--username", required=True, help="Admin username (3-32 chars)")
    boot.add_argument("--email", required=True, help="Admin email address")
    boot.add_argument(
        "--password-env",
        default=None,
        help="Optional environment variable holding the password (otherwise prompts securely)",
    )

    args = parser.parse_args(argv)
    settings = get_settings()
    setup_logging(settings)
    configure_database(settings)
    if settings.app_env != "production":
        create_tables()

    if args.command == "bootstrap-admin":
        try:
            password = _resolve_password(args.password_env)
            with get_db() as db:
                admin = bootstrap_admin_user(
                    db,
                    username=args.username,
                    email=args.email,
                    password=password,
                    settings=settings,
                )
            print(f"Bootstrapped admin user '{admin.username}' (id={admin.id}).")
            return 0
        except Exception as exc:
            print(f"Bootstrap failed: {exc}", file=sys.stderr)
            return 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
