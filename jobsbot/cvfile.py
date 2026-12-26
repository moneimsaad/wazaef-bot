"""Turns the answers of a CV (cvmake.py) into a PDF and a Word file that applicant tracking systems can read:
one column, plain headings with the usual names, real text, no tables, pictures or icons."""
import logging
import re
from io import BytesIO
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from fpdf import FPDF

logging.getLogger("fontTools").setLevel(logging.WARNING)
FONTS = Path(__file__).with_name("fonts")
# "لا" is drawn as one shape. Readers of right-to-left text turn its two letters around ("ال"), so in the file it
# is named by its own single character, which they all read as the two letters in the right order.
LAM_ALEF = {(0x644, 0x622): 0xFEF5, (0x644, 0x623): 0xFEF7, (0x644, 0x625): 0xFEF9, (0x644, 0x627): 0xFEFB}
INK, SOFT = (20, 20, 20), (85, 85, 85)

TITLES = {
    "ar": {"summary": "الملخص المهني", "jobs": "الخبرة العملية", "edu": "المؤهلات الدراسية", "skills": "المهارات",
           "courses": "الدورات والشهادات", "langs": "اللغات", "personal": "بيانات شخصية",
           "birth": "السن / تاريخ الميلاد", "military": "الموقف من التجنيد"},
    "en": {"summary": "Professional Summary", "jobs": "Work Experience", "edu": "Education", "skills": "Skills",
           "courses": "Courses & Certifications", "langs": "Languages", "personal": "Personal Details",
           "birth": "Age / Date of birth", "military": "Military status"},
}
MILITARY = {"done": ("أديت الخدمة", "Completed"), "exempt": ("إعفاء", "Exempted"), "postponed": ("مؤجل", "Postponed")}

Line = tuple[str, str]  # (kind, text); kind: head, strong, soft, text, bullet


def summary_of(cv: dict) -> str:
    """The user's own summary, or a plain one made only of what they answered."""
    if cv.get("summary"):
        return cv["summary"]
    title, skills = cv["title"], cv.get("skills") or []
    places = list(dict.fromkeys(j["company"] for j in cv.get("jobs") or [] if j.get("company")))[:3]
    if cv["lang"] == "en":
        text = f"{title} with hands-on experience at {', '.join(places)}." if places else f"{title} looking for a new opportunity."
        return text + (f" Core skills: {', '.join(skills[:5])}." if skills else "")
    text = f"خبرة عملية في مجال {title} مع {' و'.join(places)}." if places else f"باحث عن فرصة عمل في مجال {title}."
    return text + (f" أهم المهارات: {'، '.join(skills[:5])}." if skills else "")


def lines_of(cv: dict) -> list[Line]:
    """Everything under the name and the contacts."""
    names, arabic = TITLES[cv["lang"]], cv["lang"] == "ar"
    comma, out = "، " if arabic else ", ", []
    out += [("head", names["summary"]), ("text", summary_of(cv))]
    if cv.get("jobs"):
        out.append(("head", names["jobs"]))
        for job in cv["jobs"]:
            out.append(("strong", job["title"]))
            out.append(("soft", " | ".join(filter(None, (job.get("company"), job.get("dates"))))))
            out += [("bullet", line) for line in job.get("duties") or []]
    if cv.get("edu"):
        out.append(("head", names["edu"]))
        for study in cv["edu"]:
            out.append(("strong", study["degree"]))
            out.append(("soft", " | ".join(filter(None, (study.get("school"), study.get("year"))))))
    if cv.get("skills"):
        out += [("head", names["skills"]), ("text", comma.join(cv["skills"]))]
    if cv.get("courses"):
        out += [("head", names["courses"]), *(("bullet", c) for c in cv["courses"])]
    if cv.get("langs"):
        out += [("head", names["langs"]), ("text", comma.join(cv["langs"]))]
    personal = []
    if cv.get("birth"):
        personal.append(("text", f"{names['birth']}: {cv['birth']}"))
    if cv.get("military") in MILITARY:
        personal.append(("text", f"{names['military']}: {MILITARY[cv['military']][not arabic]}"))
    if personal:
        out += [("head", names["personal"]), *personal]
    return [(kind, text) for kind, text in out if text]


def contacts_of(cv: dict) -> str:
    return " | ".join(filter(None, (cv.get("phone"), cv.get("email"), cv.get("city"), cv.get("link"))))


def pdf(cv: dict) -> bytes:
    arabic = cv["lang"] == "ar"
    page = FPDF(format="A4")
    page.set_margins(18, 16, 18)
    page.set_auto_page_break(True, 16)
    page.add_font("cv", "", FONTS / "Tajawal-Regular.ttf")
    page.add_font("cv", "B", FONTS / "Tajawal-Bold.ttf")
    page.set_text_shaping(True, direction="rtl" if arabic else "ltr")
    page.set_title(f"{cv['name']} - CV")
    page.set_lang("ar" if arabic else "en")
    page.add_page()
    side = "R" if arabic else "L"

    def write(text: str, size: float, bold=False, color=INK, height=1.5, indent=0.0):
        page.set_font("cv", "B" if bold else "", size)
        page.set_text_color(*color)
        known = page.current_font.cmap
        text = "".join(c for c in text if c == " " or ord(c) in known)  # no empty boxes for emoji
        if indent and not arabic:
            page.set_x(page.l_margin + indent)
        page.multi_cell(page.epw - indent, size * 0.3528 * height, text, align=side, new_x="LMARGIN", new_y="NEXT")

    write(cv["name"], 20, bold=True)
    write(cv["title"], 12.5, color=SOFT)
    write(contacts_of(cv), 10)
    for kind, text in lines_of(cv):
        if kind == "head":
            if page.get_y() > page.h - 40:  # never a heading alone at the foot of a page
                page.add_page()
            page.ln(3.5)
            write(text, 12.5, bold=True)
            page.set_draw_color(*SOFT)
            page.line(page.l_margin, page.get_y(), page.w - page.r_margin, page.get_y())
            page.ln(1.5)
        elif kind == "strong":
            page.ln(1)
            write(text, 11, bold=True)
        elif kind == "bullet":
            write(f"• {text}", 10.5, indent=3)
        else:
            write(text, 10.5, color=SOFT if kind == "soft" else INK)
    for font in page.fonts.values():
        for glyph, _ in font.subset.items():
            if glyph and glyph.unicode in LAM_ALEF:
                object.__setattr__(glyph, "unicode", (LAM_ALEF[glyph.unicode],))
    return bytes(page.output())


def docx(cv: dict) -> bytes:
    arabic = cv["lang"] == "ar"
    doc = Document()
    page = doc.sections[0]
    page.page_width, page.page_height = Cm(21), Cm(29.7)
    page.left_margin = page.right_margin = Cm(1.9)
    page.top_margin = page.bottom_margin = Cm(1.6)
    doc.core_properties.title, doc.core_properties.author = f"{cv['name']} - CV", cv["name"]

    def write(text: str, size: float, bold=False, color=INK, style=None, before=0.0, after=2.0):
        p = doc.add_paragraph(style=style)
        p.paragraph_format.space_before, p.paragraph_format.space_after = Pt(before), Pt(after)
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT  # of a right-to-left paragraph, "left" is where the line starts
        run = p.add_run(text)
        run.font.size, run.bold, run.font.name, run.font.color.rgb = Pt(size), bold, "Arial", RGBColor(*color)
        props = run._r.get_or_add_rPr()
        props.rFonts.set(qn("w:cs"), "Arial")
        if arabic:
            p._p.get_or_add_pPr().insert_element_before(
                OxmlElement("w:bidi"), "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind", "w:contextualSpacing",
                "w:mirrorIndents", "w:suppressOverlap", "w:jc", "w:textDirection", "w:textAlignment", "w:outlineLvl", "w:rPr")
            if bold:
                props.append(OxmlElement("w:bCs"))
            tall = OxmlElement("w:szCs")
            tall.set(qn("w:val"), str(int(size * 2)))
            props.append(tall)
            props.append(OxmlElement("w:rtl"))
            order = ["rStyle", "rFonts", "b", "bCs", "color", "sz", "szCs", "rtl"]  # Word wants them in this order
            props[:] = sorted(props, key=lambda e: order.index(e.tag.split("}")[1]))
        return p

    write(cv["name"], 20, bold=True, after=0)
    write(cv["title"], 12.5, color=SOFT)
    write(contacts_of(cv), 10)
    for kind, text in lines_of(cv):
        if kind == "head":
            write(text, 12.5, bold=True, style="Heading 1", before=10, after=3)
        elif kind == "strong":
            write(text, 11, bold=True, before=4, after=0).paragraph_format.keep_with_next = True
        elif kind == "bullet":
            write(text, 10.5, style="List Bullet", after=1)
        else:
            write(text, 10.5, color=SOFT if kind == "soft" else INK)
    out = BytesIO()
    doc.save(out)
    return out.getvalue()


def files(cv: dict) -> list[tuple[str, bytes]]:
    """[(file name, contents)]"""
    name = re.sub(r"[^\w]+", "_", cv["name"]).strip("_")[:50] or "CV"
    return [(f"{name}_CV.pdf", pdf(cv)), (f"{name}_CV.docx", docx(cv))]
