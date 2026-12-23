"""Exit 0 when the bot's heartbeat is fresh. Used by the Docker health check."""
import asyncio
import os
import sys

import asyncpg


async def check() -> bool:
    con = await asyncpg.connect(os.environ["DATABASE_URL"], timeout=5)
    try:
        return bool(await con.fetchval("SELECT at > now() - interval '3 minutes' FROM heartbeat"))
    finally:
        await con.close()


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(check()) else 1)
