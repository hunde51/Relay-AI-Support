"""Operator command line (doc 20).

    python -m app.cli platform-admin create --email ops@example.com --name "Ops" --role superadmin

The password is read from an interactive prompt (asked twice) or, when stdin is not a terminal,
from the first line of stdin. It is never accepted as an argument, so it can't end up in shell
history or the process list. The admin is created through the same service as bootstrap and
the seed (password policy, normalised email) and the creation is written to the platform audit.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import sys

from app.core.platform_rbac import ROLES, PlatformRuleError


def _read_password() -> str:
    if sys.stdin.isatty():
        first = getpass.getpass("Password (12+ characters): ")
        second = getpass.getpass("Repeat password: ")
        if first != second:
            raise SystemExit("Passwords do not match.")
        return first
    return sys.stdin.readline().rstrip("\r\n")


async def _create(email: str, name: str, role: str, password: str) -> int:
    from app.db.database import SessionLocal
    from app.services import platform_admin_service as svc

    async with SessionLocal() as db:
        try:
            admin = await svc.create_admin(db, email, name, password, role=role, commit=False)
        except PlatformRuleError as exc:
            print(f"error: {exc.code}: {exc.message}", file=sys.stderr)
            return 1
        svc.stage_audit(db, {"ip": "cli", "user_agent": "app.cli"}, actor_admin_id=admin.id,
                        action="admin.created_cli", target_type="platform_admin", target_id=admin.id,
                        after={"role": admin.role, "email": admin.email})
        await db.commit()
        print(f"Created platform {admin.role}: {admin.email} (id={admin.id}). "
              "Sign in to enroll two-factor authentication.")
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    groups = parser.add_subparsers(dest="group", required=True)
    pa = groups.add_parser("platform-admin", help="Platform administrators")
    pa_cmds = pa.add_subparsers(dest="command", required=True)
    create = pa_cmds.add_parser("create", help="Create a platform admin (password from prompt or stdin)")
    create.add_argument("--email", required=True)
    create.add_argument("--name", required=True)
    create.add_argument("--role", choices=ROLES, default="superadmin")
    args = parser.parse_args(argv)

    if args.group == "platform-admin" and args.command == "create":
        password = _read_password()
        return asyncio.run(_create(args.email, args.name, args.role, password))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
