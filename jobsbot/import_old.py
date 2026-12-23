"""Bring subscribers over from the old bot: python -m jobsbot.import_old state.json"""
import asyncio
import json
import os
import re
import sys
from pathlib import Path

from .db import Database
from .taxonomy import Taxonomy


def new_key(code: str) -> str:
    """f9s3c1 -> f9.s3.c1"""
    return re.sub(r"(?<=\d)(?=[sc])", ".", code)


def choices(sub: dict, taxonomy: Taxonomy) -> tuple[set[str], list[str]]:
    """The subscriber's choices in the new tree, and the ones that have no place in it."""
    keys, lost = set(), []
    for x in sub.get("subs") or []:
        if x.get("field") == "custom":
            wanted = taxonomy.classify(x.get("label") or "")
        else:
            wanted = {new_key(c) for c in x.get("specs") or [x["field"]]}
        known = {k for k in wanted if k in taxonomy.by_key}
        if not known or known != wanted:
            lost.append(x.get("label") or x.get("field_label") or x.get("field"))
        keys |= known
    # An item covered by a wider choice is redundant.
    return {k for k in keys if not any(k.startswith(o + ".") for o in keys)}, lost


async def import_state(state: dict, db: Database, taxonomy: Taxonomy) -> list[str]:
    report = []
    for raw_id, sub in state["subscribers"].items():
        user_id = int(raw_id)
        if user_id <= 0:
            report.append(f"{raw_id}: skipped, a group and not a person")
            continue
        keys, lost = choices(sub, taxonomy)
        is_new = await db.pool.fetchval(
            "INSERT INTO users (id, state) VALUES ($1, $2) ON CONFLICT DO NOTHING RETURNING true",
            user_id, "active" if sub.get("active") else "stopped",
        )
        if not is_new:
            report.append(f"{user_id}: skipped, already in the new bot")
            continue
        await db.change_topics(user_id, lambda _: keys)
        report.append(f"{user_id}: {len(keys)} choices" + (f", NOT moved: {lost}" if lost else ""))
    return report


async def main(path: str) -> None:
    state = json.loads(Path(path).read_text(encoding="utf-8"))
    db = await Database.connect(os.environ["DATABASE_URL"])
    try:
        await db.migrate()
        print("\n".join(await import_state(state, db, Taxonomy.load())))
    finally:
        await db.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1]))
