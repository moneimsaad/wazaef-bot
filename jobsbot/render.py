from html import escape

from .taxonomy import Taxonomy

BODY_LIMIT = 3000
REASONS = {"no_topic": "التخصص مش واضح", "no_contact": "مفيش وسيلة تواصل", "rules": "ممكن يكون مخالف لقواعد النشر"}


def job_message(job, topics, taxonomy: Taxonomy) -> str:
    """HTML for one job. The text is cut before escaping, so tags never break."""
    body = job["body"].strip()
    shown = body if len(body) <= BODY_LIMIT else body[:BODY_LIMIT].rstrip() + "…"
    parts = ["<b>" + escape(" • ".join(dict.fromkeys(taxonomy.domain(t).short for t in topics if t in taxonomy.by_key)) or "وظيفة") + "</b>", "", escape(shown)]
    # Links hidden behind words, or contacts that fell in the cut part.
    squeezed = shown.replace(" ", "").replace("-", "")
    missing = [c for c in job["contacts"] if c not in shown and c not in squeezed][:5]
    if missing:
        parts += ["", "📞 " + escape("\n".join(c[:200] for c in missing))]
    if job["source_url"]:
        parts += ["", f'🔗 <a href="{escape(job["source_url"])}">الإعلان الأصلي</a>']
    return "\n".join(parts)
