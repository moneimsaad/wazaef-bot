"""Finds the governorates an ad mentions (places.yaml)."""
import re
from pathlib import Path

import yaml

from .textnorm import normalize, strip_contacts

REMOTE = "remote"  # suits everyone, wherever they live


def _pattern(word: str) -> str:
    rest = r"\s+".join(re.escape(w) for w in word.split())
    if word.startswith("ال"):
        rest = rest[2:]
        return rf"(?<!\w)[وف]?(?:[بك]?ال|لل){rest}(?!\w)"
    prefix = r"[وف]?[بلك]?" if re.match("[\u0600-\u06ff]", word) else ""
    return rf"(?<!\w){prefix}{rest}(?!\w)"


def _strict_pattern(word: str) -> re.Pattern:
    """Only "in <word>", "<word> street" or a line of its own."""
    return re.compile(rf"(?<!\w)(?:في\s+|ب|شارع\s+){word}(?!\w)|^\W*{word}\W*$", re.MULTILINE)


class Places:
    def __init__(self, raw: dict):
        self.names = {key: p["name"] for key, p in raw.items()}
        words: dict[str, str] = {}
        for key, p in raw.items():
            for word in [p["name"], *p["words"]]:
                if words.setdefault(normalize(str(word)), key) != key:
                    raise ValueError(f"places.yaml: {word!r} belongs to two governorates")
        self._strict = [
            (key, _strict_pattern(normalize(word))) for key, p in raw.items() for word in p.get("strict", [])
        ]
        # Longest first: "شبرا الخيمة" is not "شبرا", "جسر السويس" is not "السويس".
        ordered = sorted(words, key=len, reverse=True)
        self._keys = [words[w] for w in ordered]
        self._regex = re.compile("|".join(f"(?P<p{i}>{_pattern(w)})" for i, w in enumerate(ordered)))

    def find(self, text: str) -> list[str]:
        text = normalize(strip_contacts(text))
        found = {self._keys[int(m.lastgroup[1:])] for m in self._regex.finditer(text)}
        found.update(key for key, regex in self._strict if regex.search(text))
        if "القاهره الكبري" in text:
            found.update(("cairo", "giza", "qalyubia"))
        if re.search(r"(?:شغل|عمل|العمل|تشتغل) من (?:ال)?(?:بيت|منزل)|عن بعد|\bremote\b|work from home", text):
            found.add(REMOTE)
        return [k for k in [*self.names, REMOTE] if k in found]

    def label(self, keys: list[str]) -> str:
        return "، ".join("من البيت" if k == REMOTE else self.names.get(k, k) for k in keys)


PLACES = Places(yaml.safe_load(Path(__file__).with_name("places.yaml").read_text(encoding="utf-8")))
