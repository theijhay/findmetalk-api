"""Apply real revisions before integration fixtures use durable tables."""

import asyncio
import sys
from collections.abc import AsyncIterator

import pytest

from api.v1.services.calls.requests import cancel_all_expiry_tasks


@pytest.fixture(autouse=True)
async def _cleanup_call_expiry_tasks() -> AsyncIterator[None]:
    yield
    await cancel_all_expiry_tasks()


@pytest.fixture(scope="session")
async def migrated_database() -> None:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "alembic",
        "upgrade",
        "head",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    assert process.returncode == 0, (stdout + stderr).decode()
