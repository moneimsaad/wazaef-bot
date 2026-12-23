"""The specialty tree (taxonomy.yaml, sectors.yaml) and the classifier (keywords.yaml).

A key is a path: "f9" (domain), "f9.s1" (specialty), "f9.s1.c1" (branch).
"""
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .find import Finder
from .textnorm import normalize, strip_contacts

_HERE = Path(__file__).parent
_PREFIX = r"(?:[وف])?(?:ال|لل|بال|كال|[بلك])?"
_SUFFIX = r"(?:ه|ين|ون|ات|يه|و|ي)?"
_GAP = r"[\s\-/_]+"


def parent(key: str) -> str:
    return key.rpartition(".")[0]


@dataclass
class Node:
    key: str
    name: str
    short: str
    children: list["Node"] = field(default_factory=list)


def _pattern(keyword: str) -> str:
    """Whole words. A leading "=" turns off plural and feminine endings."""
    words = keyword.lstrip("=").split()
    exact = keyword.startswith("=")
    out = []
    for i, word in enumerate(words):
        edge = not exact and i in (0, len(words) - 1)
        if re.match(r"[\u0600-\u06ff]", word):
            out.append((_PREFIX if i == 0 else r"(?:و?ال|لل|و)?") + re.escape(word) + (_SUFFIX if edge else ""))
        else:
            out.append(re.escape(word) + ("s?" if edge and word.isalpha() else ""))
    return r"(?<![\w.])" + _GAP.join(out) + r"(?!\w)"


@dataclass
class Sector:
    """A button of the first screen. It only organises the menus and is never stored as a choice."""
    key: str
    name: str
    domains: list[Node]

    @property
    def only(self) -> Node | None:
        """The domain, when there is just one: its own list is then skipped."""
        return self.domains[0] if len(self.domains) == 1 else None


class Taxonomy:
    def __init__(self, tree: dict, keywords: dict, sectors: dict, merged: dict | None = None):
        self.domains: list[Node] = []
        self.by_key: dict[str, Node] = {}
        self._paths: dict[str, str] = {}
        for key, d in tree.items():
            self.domains.append(self._node(key, d["name"], d["name"], d.get("specialties"), d.get("short")))
        self._compile(keywords)
        self.merged = merged or {}
        for old, new in self.merged.items():
            if old in self.by_key or new not in self.by_key:
                raise ValueError(f"merged.yaml: {old} must be gone from the tree and {new} must be in it")
        listed = [k for s in sectors.values() for k in s["domains"]]
        if sorted(listed) != sorted(tree):
            wrong = set(listed) ^ set(tree) or {k for k in listed if listed.count(k) > 1}
            raise ValueError(f"sectors.yaml: every domain must appear exactly once, check {sorted(wrong)}")
        self.sectors = {k: Sector(k, s["name"], [self.by_key[d] for d in s["domains"]]) for k, s in sectors.items()}
        self._sector_of = {d.key: s for s in self.sectors.values() for d in s.domains}

    @classmethod
    def load(cls) -> "Taxonomy":
        def read(name):
            return yaml.safe_load((_HERE / name).read_text(encoding="utf-8"))
        return cls(read("taxonomy.yaml"), read("keywords.yaml"), read("sectors.yaml"), read("merged.yaml"))

    def _node(self, key, name, path, children, short=None) -> Node:
        if not re.fullmatch(r"f\d+(\.s\d+(\.c\d+)?)?", key):
            raise ValueError(f"bad key in taxonomy.yaml: {key}")
        node = Node(key, name, short or name)
        self.by_key[key], self._paths[path] = node, key
        for code, child in (children or {}).items():
            child = child if isinstance(child, dict) else {"name": child}
            node.children.append(
                self._node(f"{key}.{code}", child["name"], f"{path}/{child['name']}", child.get("branches"))
            )
        return node

    def _compile(self, keywords: dict) -> None:
        words: dict[str, tuple[str, ...]] = {}
        for paths, listed in keywords.items():
            try:
                topics = () if paths == "-" else tuple(self._paths[p.strip()] for p in paths.split(","))
            except KeyError as e:
                raise ValueError(f"keywords.yaml: no such path in the tree: {e}") from None
            for word in listed:
                word = normalize(str(word))
                if word in words:
                    raise ValueError(f"keywords.yaml: {word!r} is listed twice")
                words[word] = topics
        # A name works as its own keyword when it is distinctive: used once in
        # the tree, and either several words or a Latin term such as "Flutter".
        names: dict[str, list[str]] = {}
        for node in self.by_key.values():
            names.setdefault(normalize(node.name), []).append(node.key)
        for name, keys in names.items():
            if name not in words and len(keys) == 1 and (" " in name or (name.isascii() and len(name) > 2)):
                words[name] = tuple(keys)
        # One pass, longest keyword first, so "network engineer" is never also "engineer".
        ordered = sorted(words, key=lambda w: (-len(w.lstrip("=")), w))
        self._topics = [words[w] for w in ordered]
        self._finder = Finder([(w, t) for w, t in words.items() if t] + [(n.name, (k,)) for k, n in self.by_key.items()])
        self._by_path = {self.path(k): k for k in self.by_key}
        self._regex = re.compile("|".join(f"(?P<k{i}>{_pattern(w)})" for i, w in enumerate(ordered)))

    # ---- reading the tree ----

    def domain(self, key: str) -> Node:
        return self.by_key[key.split(".")[0]]

    def sector(self, key: str) -> Sector:
        return self._sector_of[key.split(".")[0]]

    def label(self, key: str) -> str:
        """"محاسبة › ضرائب": many specialty names mean nothing without their domain."""
        node = self.by_key.get(key)
        if node is None:
            return key
        up = parent(key)
        return f"{self.domain(key).short} › {node.name}" if up else node.name

    def path(self, key: str) -> str:
        """The full name, different for every key: "برمجة › فرونت إند › React"."""
        parts = key.split(".")
        return " › ".join(self.by_key[".".join(parts[:i])].name for i in range(1, len(parts) + 1))

    def by_path(self, path: str) -> str | None:
        return self._by_path.get(path.strip())

    def modernize(self, selected: set[str]) -> set[str]:
        """A stored selection with merged specialties replaced by the ones that remain."""
        keys = {self.merged.get(k, k) for k in selected}
        return {k for k in keys if not any(k.startswith(o + ".") for o in keys)}

    def toggle(self, selected: set[str], key: str) -> set[str]:
        """Selection after pressing `key`. An item and its ancestor are never both stored."""
        if key in selected:
            return selected - {key}
        result, up = set(selected), parent(key)
        while up and up not in selected:
            up = parent(up)
        if up:  # Inside a "whole" choice: keep everything there except this one.
            result.discard(up)
            node = self.by_key[up]
            while node.key != key:
                inside = next(c for c in node.children if key == c.key or key.startswith(c.key + "."))
                result |= {c.key for c in node.children if c is not inside}
                node = inside
            return result
        return {k for k in result if not k.startswith(key + ".")} | {key}

    def search(self, text: str, limit: int = 10) -> list[str]:
        """Choices for what a user typed as their job, best first."""
        exact = sorted(self.classify(text), key=lambda k: -k.count("."))
        return list(dict.fromkeys(exact + self._finder.find(text)))[:limit]

    # ---- classification ----

    def _hits(self, text: str) -> set[str]:
        found = {t for m in self._regex.finditer(text) for t in self._topics[int(m.lastgroup[1:])]}
        # Keep the most specific: a React ad is not also for people who chose Angular.
        return {t for t in found if not any(o.startswith(t + ".") for o in found)}

    def classify(self, text: str) -> set[str]:
        """The title decides; later lines are read only for what the title leaves open."""
        lines = [line for line in normalize(strip_contacts(text)).splitlines() if re.search(r"\w", line)]
        whole = "\n".join(lines)
        for scope in ("\n".join(lines[:1]), "\n".join(lines[:3]), whole):
            hits = self._hits(scope)
            if not hits:
                continue
            open_domains = {t for t in hits if "." not in t}
            if open_domains and scope != whole:
                details = self._hits(whole)
                for d in open_domains:
                    inside = {t for t in details if t.startswith(d + ".")}
                    if inside:
                        hits = (hits - {d}) | inside
            return hits
        return set()
