"""Reads the groups the bot is posted in: "name - link of the Facebook group", one on a line."""
import re
from pathlib import Path

_GROUP = re.compile(r"(?:https?://)?(?:[\w-]+\.)?facebook\.com/groups/([A-Za-z0-9._-]+)\S*", re.IGNORECASE)


def read_groups(text: str) -> list[tuple[str, str]]:
    """[(name, code)]. The code is the group's id, so the link says where it belongs."""
    found = []
    for line in text.splitlines():
        if m := _GROUP.search(line):
            code = re.sub(r"[^a-z0-9_-]", "_", m[1].lower())[:32]
            name = re.sub(r"^\s*[0-9٠-٩]+\s*[.)-]\s*", "", line[:m.start()]).replace("✅", "")
            found.append((" ".join(name.split()).strip(" -–:|")[:60] or code, code))
    return found


GROUPS = read_groups((Path(__file__).with_name("groups.txt")).read_text(encoding="utf-8"))
