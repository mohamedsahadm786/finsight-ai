"""
One-time script to create the platform superadmin account.

Run after the database is set up (re-running resets the password):
    SUPERADMIN_EMAIL=you@example.com SUPERADMIN_PASSWORD='...' python scripts/create_superadmin.py

On the server, deploy/server_deploy.sh asks for these and runs it for you.
"""

import asyncio
import sys
from pathlib import Path

# Add project root to Python path so imports work
sys.path.insert(0, str(Path(__file__).parent.parent))

from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from backend.app.config import get_settings
from backend.app.core.security import hash_password
from backend.app.models.superadmin import SuperAdmin


import os


def _credentials() -> tuple[str, str]:
    """Read the superadmin login from the environment (never hardcoded)."""
    email = os.environ.get("SUPERADMIN_EMAIL", "").strip()
    password = os.environ.get("SUPERADMIN_PASSWORD", "")
    if not email or "@" not in email:
        sys.exit("Set SUPERADMIN_EMAIL to a valid email address.")
    if len(password) < 8:
        sys.exit("Set SUPERADMIN_PASSWORD (at least 8 characters).")
    return email, password


async def create_superadmin():
    settings = get_settings()

    # Connect to database
    engine = create_async_engine(settings.DATABASE_URL, echo=False)
    async_session = async_sessionmaker(engine, expire_on_commit=False)

    email, password = _credentials()

    async with async_session() as db:
        # Check if superadmin already exists
        result = await db.execute(
            select(SuperAdmin).where(SuperAdmin.email == email)
        )
        existing = result.scalar_one_or_none()

        if existing:
            # Re-running the script resets the password (handy if forgotten)
            existing.password_hash = hash_password(password)
            await db.commit()
            print(f"✓ Superadmin already existed; password updated: {email}")
            await engine.dispose()
            return

        # Create superadmin
        sa = SuperAdmin(
            id=uuid4(),
            email=email,
            password_hash=hash_password(password),
        )
        db.add(sa)
        await db.commit()

        print(f"✓ Superadmin created: {email}")

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(create_superadmin())