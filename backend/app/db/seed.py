"""Seed script for development and initial deployment.

Runs idempotently — safe to call on every startup or manually.

What it seeds
─────────────
1. Platform admin account (credentials from .env)
   • PLATFORM_ADMIN_EMAIL
   • PLATFORM_ADMIN_NAME
   • PLATFORM_ADMIN_PASSWORD

The old default-org seed has been removed. Production organizations are
created through the signup flow, never from a shared seed record.

DEFAULT_ORG_ID is kept as a module-level constant so existing tests that
import it continue to compile. It is NOT inserted into any database.

Usage
─────
  python -m app.db.seed          # run directly
  Called automatically at startup via main.py lifespan
"""
import asyncio
import sys

from sqlalchemy import select

from app.core.config import settings
from app.db.database import SessionLocal
from app.models.platform_admin import PlatformAdminORM
from app.services import platform_admin_service as svc
from app.services.platform_admin_service import create_admin, get_admin_by_email

# Kept as a constant for backward compatibility with existing tests.
# Not inserted into any database — production organizations come from signup.
DEFAULT_ORG_ID = "ORG-DEFAULT-LEGACY"


async def seed_platform_admin() -> None:
    email = (settings.PLATFORM_ADMIN_EMAIL or "").strip()
    name = (settings.PLATFORM_ADMIN_NAME or "Platform Admin").strip()
    password = (settings.PLATFORM_ADMIN_PASSWORD or "").strip()

    if not email or not password:
        print(
            "[seed] PLATFORM_ADMIN_EMAIL or PLATFORM_ADMIN_PASSWORD not set — "
            "skipping platform admin seed."
        )
        return

    async with SessionLocal() as db:
        existing = await get_admin_by_email(db, email)
        if existing:
            print(f"[seed] Platform admin already exists ({email}) — skipping.")
            return

        # Doc 20: the same service as the CLI and bootstrap; the seeded admin is a superadmin
        # and must satisfy the password policy (12+ characters).
        from app.core.platform_rbac import PlatformRuleError

        try:
            admin = await create_admin(db, email=email, name=name, password=password, role="superadmin")
        except PlatformRuleError as exc:
            print(f"[seed] Platform admin not created: {exc.message}")
            return
        svc.stage_audit(db, None, actor_admin_id=admin.id, action="admin.seeded", target_type="platform_admin",
                        target_id=admin.id, after={"role": admin.role})
        await db.commit()
        print(f"[seed] Created platform superadmin: {admin.email} (id={admin.id})")


async def run() -> None:
    await seed_platform_admin()


if __name__ == "__main__":
    asyncio.run(run())
