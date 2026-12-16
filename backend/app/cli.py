"""Operator command line (doc 20).

    python -m app.cli platform-admin create --email ops@example.com --name "Ops" --role superadmin
    python -m app.cli knowledge stale-report
    python -m app.cli knowledge reindex-stale [--organization ORG] [--limit N] [--include-failed]
    python -m app.cli knowledge drop-collection NAME --confirm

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


# ── Knowledge base operations (doc 21, stage 8) ─────────────────────────────

async def _stale_report() -> int:
    import json

    from app.db.database import SessionLocal
    from app.services import knowledge_service as ks

    async with SessionLocal() as db:
        report = await ks.stale_build_report(db)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


async def _reindex_stale(organization: str | None, limit: int, include_failed: bool) -> int:
    from app.db.database import SessionLocal
    from app.services import knowledge_service as ks

    async with SessionLocal() as db:
        result = await ks.queue_stale_rebuilds(
            db, limit, organization, include_failed=include_failed, run_inline=True,
        )
        report = await ks.stale_build_report(db, organization)
    print(f"Queued {result['queued']} rebuild(s) of {result['candidates']} stale document(s). "
          f"Now: {report['totals']}")
    return 0


async def drop_collection_problem(db, client, name: str) -> str | None:
    """Why a knowledge collection may not be dropped yet (None when it may)."""
    from sqlalchemy import func, select

    from app.ai_engine import vector_store
    from app.core import knowledge_policy as kp
    from app.models.knowledge import (
        KnowledgeDocumentORM, KnowledgeDocumentVersionORM, KnowledgeIngestionJobORM,
    )

    if not vector_store.is_knowledge_collection(name):
        return f"{name!r} is not a knowledge collection"
    if name == vector_store.collection_name():
        return f"{name!r} is the current collection"
    if not client.collection_exists(name):
        return f"collection {name!r} does not exist"
    J, V, D = KnowledgeIngestionJobORM, KnowledgeDocumentVersionORM, KnowledgeDocumentORM
    active = (await db.execute(select(func.count()).select_from(J).where(J.status.in_(kp.JOB_ACTIVE)))).scalar_one()
    if active:
        return f"{active} ingestion job(s) are queued or processing"
    rows = (await db.execute(
        select(J.embedding_config, V.indexed_job_id)
        .select_from(D)
        .join(V, V.id == D.active_version_id)
        .outerjoin(J, J.id == V.indexed_job_id)
        .where(D.status.in_((kp.DOC_INGESTED,)), V.indexed_job_id.is_not(None))
    )).all()
    for config, index_id in rows:
        if config:
            live_name = vector_store.collection_name(config)
        else:  # legacy or unsigned build: its vectors are in the legacy collection
            live_name = vector_store.LEGACY_COLLECTION
        if live_name == name:
            return f"a live build ({index_id}) still uses {name!r}"
    return None


async def _drop_collection(name: str, confirm: bool) -> int:
    from app.ai_engine.vector_store import get_qdrant_client
    from app.db.database import SessionLocal

    client = get_qdrant_client()
    async with SessionLocal() as db:
        problem = await drop_collection_problem(db, client, name)
    if problem:
        print(f"refused: {problem}", file=sys.stderr)
        return 1
    if not confirm:
        print(f"refused: dropping {name!r} deletes its vectors; pass --confirm", file=sys.stderr)
        return 1
    client.delete_collection(name)
    print(f"Dropped collection {name!r}.")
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
    kb = groups.add_parser("knowledge", help="Knowledge base operations (doc 21)")
    kb_cmds = kb.add_subparsers(dest="command", required=True)
    kb_cmds.add_parser("stale-report", help="Documents whose live build uses an old configuration")
    rs = kb_cmds.add_parser("reindex-stale", help="Queue rebuilds of stale documents")
    rs.add_argument("--organization", default=None)
    rs.add_argument("--limit", type=int, default=20)
    rs.add_argument("--include-failed", action="store_true",
                    help="Also retry documents whose last rebuild with the current configuration failed")
    dc = kb_cmds.add_parser("drop-collection", help="Delete an old Qdrant knowledge collection")
    dc.add_argument("name")
    dc.add_argument("--confirm", action="store_true")
    args = parser.parse_args(argv)

    if args.group == "knowledge":
        if args.command == "stale-report":
            return asyncio.run(_stale_report())
        if args.command == "reindex-stale":
            return asyncio.run(_reindex_stale(args.organization, args.limit, args.include_failed))
        if args.command == "drop-collection":
            return asyncio.run(_drop_collection(args.name, args.confirm))

    if args.group == "platform-admin" and args.command == "create":
        password = _read_password()
        return asyncio.run(_create(args.email, args.name, args.role, password))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
