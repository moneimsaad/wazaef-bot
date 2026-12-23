"""Smart search in the specialty tree: half-typed words, spelling mistakes and everyday speech."""
import re

from .textnorm import normalize

# Words around the job, not the job itself: "عايز شغل محاسب".
_NOISE = set(
    "عايز عاوز عايزه عاوزه محتاج محتاجه ابحث بدور ادور دور علي عن في من مع او شغل شغلانه وظيفه وظايف وظائف عمل فرصه "
    "مطلوب مجال تخصص انا اشتغل بشتغل كل اي job jobs work".split()
)
# Tools and street names that mean a job in a search. In an ad they are often just a requirement,
# so they stay out of keywords.yaml.
_MEANS = {
    "فوتوشوب": "جرافيك", "photoshop": "جرافيك", "اليستريتور": "جرافيك", "illustrator": "جرافيك", "كانفا": "جرافيك",
    "بريمير": "مونتاج", "premiere": "مونتاج", "كابكات": "مونتاج", "افتر": "موشن", "افترافكت": "موشن",
    "اكسل": "بيانات", "excel": "بيانات", "وورد": "سكرتاريه", "اوتوكاد": "رسم", "autocad": "رسم",
    "غفير": "بواب", "حارس": "امن", "توكتوك": "سايق", "تاكسي": "سايق",
}
# Letters people swap when typing.
_SOUNDS = str.maketrans({"ث": "ت", "ذ": "د", "ظ": "ض", "چ": "ج", "ڤ": "ف", "پ": "ب", "گ": "ك"})
_AROUND = re.compile(r"^(?:وال|بال|لل|ال)(?=\w{3})|(?<=\w{3})(?:ين|ون|ات|يه|ه)$")
_GOOD, _WEAK = 0.8, 0.55


def words_of(text: str) -> list[str]:
    return re.findall(r"[^\W_]+(?:[+#]+)?", normalize(text).translate(_SOUNDS))


def stem(word: str) -> str:
    return _AROUND.sub("", word)


def distance(a: str, b: str, limit: int) -> int:
    """Edits between two words, swapped neighbours counting once. Anything over the limit is limit + 1."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    before, row = [], list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        older, before, row = before, row, [i]
        for j, y in enumerate(b, 1):
            cost = min(before[j] + 1, row[-1] + 1, before[j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                cost = min(cost, older[j - 2] + 1)
            row.append(cost)
        if min(row) > limit:
            return limit + 1
    return row[-1]


class Finder:
    def __init__(self, phrases: list[tuple[str, tuple[str, ...]]]):
        """phrases: (words that name a choice, the choices)."""
        self.phrases = [(tuple(words_of(text)), keys) for text, keys in phrases]
        self.words = {w: stem(w) for phrase, _ in self.phrases for w in phrase}

    def _similar(self, word: str) -> dict[str, float]:
        """The known words a typed word may mean, with how sure that is."""
        root, found = stem(word), {}
        for known, known_root in self.words.items():
            if known == word:
                found[known] = 1.0
            elif known_root == root:
                found[known] = 0.95
            elif len(word) >= 2 and known.startswith(word) or len(root) >= 3 and known_root.startswith(root):
                found[known] = 0.85
        if any(sure > 0.9 for sure in found.values()) or len(root) < 4:
            return found
        limit = 1 if len(root) < 7 else 2
        for known, known_root in self.words.items():
            if known not in found and (edits := distance(root, known_root, limit)) <= limit:
                found[known] = 0.8 - 0.1 * edits
        return found

    def find(self, text: str) -> list[str]:
        """Choices for what was typed, best first."""
        typed = [_MEANS.get(w, w) for w in words_of(text) if w not in _NOISE][:8]
        if not typed:
            return []
        similar = [self._similar(w) for w in typed]
        best: dict[str, float] = {}
        for phrase, keys in self.phrases:
            hits = [max((s.get(w, 0) for w in phrase), default=0) for s in similar]
            if not any(hits):
                continue
            unused = max(len(phrase) - sum(h > 0 for h in hits), 0)
            score = sum(hits) / len(hits) - 0.04 * min(unused, 3)
            for key in keys:
                best[key] = max(best.get(key, 0), score)
        top = max(best.values(), default=0)
        # With a full match on the list, a half match is only noise.
        keep = max(_WEAK if top >= _GOOD else 0.3, top - 0.3)
        return sorted((k for k, s in best.items() if s >= keep), key=lambda k: (-round(best[k], 2), k.count(".")))
