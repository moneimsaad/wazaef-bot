"""Keeps Arabic lines right-to-left.

Telegram takes the direction of a line from its first letter, so "Telesales بنات"
or "CV واحد" comes out reversed. An invisible mark at the start of the line fixes it.
"""
import re

RLM = "\u200f"
_NOT_TEXT = re.compile(r"<[^>]*>|&#?\w+;")
_LETTER = re.compile(r"[A-Za-z]|[\u0620-\u064a\u066e-\u06d3]")
_ARABIC = re.compile(r"[\u0620-\u064a\u066e-\u06d3]")


def right_to_left(text: str) -> str:
    """Mark the lines that hold Arabic but start with a Latin letter. All-English lines and links stay as they are."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        words = _NOT_TEXT.sub("", line)
        first = _LETTER.search(words)
        if first and first[0].isascii() and _ARABIC.search(words) and RLM not in line:
            lines[i] = RLM + line
    return "\n".join(lines)


async def right_to_left_messages(make_request, bot, method):
    """Session middleware: every text and caption the bot sends goes through right_to_left."""
    for name in ("text", "caption"):
        if isinstance(value := getattr(method, name, None), str):
            setattr(method, name, right_to_left(value))
    return await make_request(bot, method)
