from datetime import datetime, timedelta, timezone

import pytest

from jobsbot.places import PLACES
from jobsbot.traits import find_traits, find_years

from jobsbot.direction import RLM, right_to_left
from jobsbot.render import job_message
from jobsbot.template import apply_link, describe, layout, parse, pay_of, posted_on, whatsapp
from jobsbot.textnorm import clean_body, ad_age, broken_rule, extract_contacts, fingerprint, since


@pytest.mark.parametrize("text, expected", [
    ("مطلوب React Developer\nخبرة سنتين", {"برمجة › React"}),
    ("مطلوب محاسبين تكاليف", {"محاسبة › محاسب تكاليف"}),
    ("مطلوب محاسبة حديثة التخرج\nhr@acme.com", {"محاسبة › محاسب عام"}),
    ("مطلوب أفراد أمن إداري بمقر إداري", {"أمن وحراسة › أمن منشآت"}),
    ("مطلوب سائقين لشركة بالثامن من أكتوبر", {"سائقين وتوصيل"}),
    ("مطلوب مهندسين", {"هندسة"}),
    ("مطلوب مهندس شبكات", {"IT › شبكات"}),
    ("مطلوب HR Generalist", {"موارد بشرية › HR عام"}),
    ("مطلوب مندوبو مبيعات", {"مبيعات › مندوب مبيعات"}),
    ("JavaScript is fun", set()),
    ("صباح الخير يا جماعة", set()),
])
def test_classify(taxonomy, text, expected):
    assert {taxonomy.label(k) for k in taxonomy.classify(text)} == expected


@pytest.mark.parametrize("text", [
    "مطلوب للعمل في الثامن من أكتوبر",
    "بيئة عمل آمنة وتأمينات اجتماعية",
    "مدرسة في 6 أكتوبر",
])
def test_words_that_only_look_like_jobs(taxonomy, text):
    assert taxonomy.classify(text) == set()


def test_title_wins_but_details_refine_it(taxonomy):
    secretary = "مطلوب سكرتيرة تنفيذية\nالمعادي\nالمهام:\nالتنسيق مع محاسب الشركة والسائق"
    assert taxonomy.classify(secretary) == {"f40.s1"}
    assert taxonomy.classify("مطلوب مهندسين\nالقاهرة\nمجزي\nمهندس مدني خبرة، والتنسيق مع محاسب") == {"f75.s1"}


def test_nothing_from_the_old_tree_is_lost(taxonomy):
    levels = [k.count(".") for k in [*taxonomy.by_key, *taxonomy.merged]]
    assert [levels.count(i) for i in range(3)] == [86, 433, 123]  # 77 and 399 came from the old bot


def test_names_do_not_repeat_inside_a_list(taxonomy):
    for node in taxonomy.by_key.values():
        names = [c.name for c in node.children]
        assert len(names) == len(set(names)), node.name


def test_modernize(taxonomy):
    assert taxonomy.modernize({"f58.s1", "f58.s7", "f59"}) == {"f58.s7", "f59"}
    assert taxonomy.modernize({"f28.s1", "f28.s6"}) == {"f28.s6"}  # the wider choice covers it


@pytest.mark.parametrize("ad, choice", [
    ("مصور", "f25.s6.c1"), ("تصوير فيديو", "f25.s6.c2"), ("صيدلي مستشفى", "f46.s6.c2"), ("ريكروتمنت", "f71.s1"),
    ("بيع تليفوني", "f27.s1"), ("مندوب جملة", "f57.s3"), ("مندوب جملة", "f57.s1"), ("دعم فني للعملاء", "f33.s3"),
])
def test_merged_specialties_keep_their_ads(taxonomy, ad, choice):
    assert any(k == choice or choice.startswith(k + ".") or k.startswith(choice + ".") for k in taxonomy.classify(ad))


def test_toggle(taxonomy):
    assert taxonomy.toggle({"f9.s1.c1", "f9.s1.c2", "f59"}, "f9.s1") == {"f9.s1", "f59"}
    assert taxonomy.toggle({"f9.s1"}, "f9.s1.c1") == {"f9.s1.c2", "f9.s1.c3", "f9.s1.c4"}
    assert taxonomy.toggle({"f9"}, "f9") == set()


@pytest.mark.parametrize("text, broken", [
    ("بدون رسوم او اشتراك", False), ("رسوم التسجيل 100", True), ("للعمل بالسعودية", True),
    ("مصاريف انتقال", False), ("https://bit.ly/x", True), ("انا محتاج شغل ضروري", True),
])
def test_rules(text, broken):
    assert broken_rule(text) is broken


def test_callback_data_fits_telegram_limit(taxonomy):
    assert all(len(f"r:set:9999999999999:{k}".encode()) <= 64 for k in taxonomy.by_key)


@pytest.mark.parametrize("text, expected", [
    ("واتس ٠١٠١٢٣٤٥٦٧٨", ["01012345678"]),
    ("+20 101 234 5678", ["+201012345678"]),
    ("ابعت على hr@acme.com.", ["hr@acme.com"]),
    ("قدم هنا: https://forms.gle/abc، وشكرا", ["https://forms.gle/abc"]),
    ("راسل @acme_hr", ["@acme_hr"]),
    ("الخط الساخن: 19123", ["19123"]),
    ("https://t.me/wazaef_egypt https://www.facebook.com/groups/1", []),
    ("المرتب من 10000-12000 جنيه", []),
    ("المرتب 8000 - 12000", []),
])
def test_contacts(text, expected):
    assert extract_contacts(text) == expected


def test_fingerprint_ignores_decoration():
    assert fingerprint("🔥 مطلوب مُحاسب!!\n0101") == fingerprint("مطلوب محاسب ٠١٠١")
    assert fingerprint("مطلوب محاسب 0101") != fingerprint("مطلوب محاسب 0102")


def test_same_link_is_the_same_ad_in_both_formats():
    link = "https://facebook.com/groups/1/permalink/2"
    assert fingerprint(f"محاسب\n🔗 {link}/") == fingerprint(f"مطلوب محاسب فورا\n🔗 لينك الإعلان: {link}")
    assert fingerprint(f"محاسب\n🔗 {link}/") != fingerprint(f"محاسب\n🔗 {link}3/")


def test_long_job_fits_and_keeps_contact(taxonomy):
    job = {"body": "<&" * 4000 + " 01012345678", "contacts": ["01012345678"], "source_url": None, "topics": ["f9.s1.c1"], "places": [],
           "posted_at": datetime.now(timezone.utc) - timedelta(hours=2), "ad_age": timedelta()}
    text = job_message(job, taxonomy)
    assert "01012345678" in text and "…" in text
    from html import unescape
    assert len(unescape(text)) < 4096


@pytest.mark.parametrize("contact, link", [
    ("01012345678", "https://wa.me/201012345678"), ("+201012345678", "https://wa.me/201012345678"),
    ("https://wa.me/201112345678", "https://wa.me/201112345678"), ("0223456789", None), ("hr@acme.com", None),
])
def test_whatsapp_link(contact, link):
    assert whatsapp([contact]) == link


def test_every_domain_is_in_one_sector(taxonomy):
    assert sum(len(s.domains) for s in taxonomy.sectors.values()) == len(taxonomy.domains) == 86


@pytest.mark.parametrize("ad, places", [
    ("مطلوب محاسب\nالمعادي", ["cairo"]), ("للعمل بشبرا الخيمة", ["qalyubia"]), ("فرع جسر السويس", ["cairo"]),
    ("6 أكتوبر والعاشر من رمضان", ["giza", "sharqia"]), ("القاهرة الكبرى", ["cairo", "giza", "qalyubia"]),
    ("مطلوب المهندسين فورا", []), ("مكتب بالمهندسين", ["giza"]), ("مطلوب محاسب\nالمهندسين", ["giza"]),
    ("للتواصل م/ فيصل", []), ("شارع فيصل", ["giza"]), ("قناة تليفزيونية", []), ("حلويات شرقية", []),
    ("شغل من البيت بالمعادي", ["cairo", "remote"]), ("Office in New Cairo", ["cairo"]), ("jobs@cairo.com", []),
])
def test_places(ad, places):
    assert PLACES.find(ad) == places


@pytest.mark.parametrize("ad, traits", [
    ("محاسب خبرة لا تقل عن 3 سنوات", ["exp"]), ("مهندس بخبرة سابقة", ["exp"]), ("Senior Sales", ["exp"]),
    ("كول سنتر بدون خبرة", ["no_exp"]), ("الخبرة مش شرط", ["no_exp"]), ("بخبرة أو بدون خبرة", ["no_exp"]),
    ("لا يشترط وجود خبرة", ["no_exp"]), ("حديثي التخرج", ["no_exp"]), ("Fresh Graduates", ["no_exp"]),
    ("يفضل وجود خبرة", []), ("مطلوب خبير تجميل", []), ("Fresh juice bar", []), ("محاسب", []),
    ("بارت تايم أو فول تايم", ["full", "part"]), ("Part-Time job", ["part"]), ("دوام كامل", ["full"]),
    ("متاح للطلبة", ["student"]), ("غير متاح للطلبة", []), ("مدرس لغة شرح للطلاب", []), ("موظف شؤون طلاب جامعة", []),
    ("شغل من البيت", ["remote"]), ("experience@acme.com", []),
])
def test_traits(ad, traits):
    assert find_traits(ad) == traits


@pytest.mark.parametrize("ad, years", [
    ("مراجع حسابات ( خبرة لاتقل عن ٣ سنوات )", 3), ("محاسب عام (بكالوريوس تجارة، خبرة 3-4 سنين، السن حتى 30)", 3),
    ("مهندس بخبرة 2 إلى 6 سنوات", 2), ("بخبرة لا تقل عن سنة للانضمام لمكتب", 1), ("خبرة 7 سنين", 7), ("خبرة سنتين", 2), ("خبرة 5+ سنين", 5),
    ("خبرة ثلاث سنوات", 3), ("3 years of experience", 3), ("Experience: 4 years", 4), ("5 سنوات خبرة في المجال", 5),
    ("خبرة فنادق، السن 20-35 سنة", None), ("السن حتى 30 سنة خبرة فنادق", None), ("خبرة والسن 25 سنة", None), ("خبرة حتى 5 سنوات", None),
    ("خبرة محاسب عام", None), ("بدون خبرة", 0), ("يفضل خبرة 3 سنوات", None), ("محاسب", None), ("العمر 25 سنة", None),
])
def test_years_of_experience(ad, years):
    assert find_years(ad) == years


@pytest.mark.parametrize("ad, labels", [
    ("مطلوب مهندس بترول", {"بترول وغاز › مهندس بترول", "هندسة"}), ("Cabin Crew", {"طيران › ضيافة جوية"}),
    ("مطلوب فني صيانة موبايلات", {"موبايلات وأجهزة › صيانة موبايلات"}), ("مطلوب بائع", {"بائعين ومحلات", "مبيعات › بيع مباشر"}),
    ("مطلوب بائعة ملابس", {"بائعين › بائع ملابس", "مبيعات › بيع مباشر"}), ("مطلوب مدير فرع", {"بائعين › مدير فرع"}),
    ("Project Manager", {"مشروعات وتشغيل › مدير مشروعات"}), ("مطلوب كيميائي", {"كيمياء وعلوم › كيميائي"}),
    ("كيميائي تحاليل", {"معامل وأشعة › فني معمل"}), ("مطلوب محفظ قرآن", {"تعليم وحضانة › تحفيظ قرآن"}),
    ("فني صيانة لابتوب", {"موبايلات وأجهزة › صيانة كمبيوتر ولابتوب", "IT › صيانة أجهزة"}),
    ("Voice Over Artist", {"تمثيل وصوت › تعليق صوتي"}), ("مهندس مدني لشركة طاقة شمسية", {"هندسة › مدني", "طاقة شمسية"}),
])
def test_added_domains(taxonomy, ad, labels):
    assert {taxonomy.label(k) for k in taxonomy.classify(ad)} == labels


def test_first_screen_names_one_field_per_button(taxonomy):
    names = [s.name for s in taxonomy.sectors.values()]
    assert len(set(names)) == len(names) and all(len(n) <= 14 for n in names)  # three in a row on a phone


@pytest.mark.parametrize("typed, first", [
    ("مصمم موشن جرافيك", "جرافيك › موشن جرافيك"), ("موشن جرفيك", "جرافيك › موشن جرافيك"), ("محسب", "محاسبة"),
    ("كهربائى", "فنيين وصيانة › كهرباء"), ("عايز شغل سواق", "سائقين وتوصيل"), ("سباك", "فنيين وصيانة › سباكة"),
    ("صيدلى", "صيدلة › صيدلي"), ("تمريد", "تمريض › تمريض"), ("acountant", "محاسبة › محاسب عام"), ("فوتوشوب", "جرافيك › جرافيك ديزاين"), ("ريأكت", None), ("باريس", "مطاعم › باريستا"),
    ("محامى", "محاماة › محامي"), ("مندوب مبيعت", "مبيعات › مندوب مبيعات"), ("زعبلة", None), ("شغل", None), ("", None), ("?*", None),
])
def test_smart_search(taxonomy, typed, first):
    found = [taxonomy.label(k) for k in taxonomy.search(typed)]
    assert found[:1] == [first] if first else not found


def test_full_paths_name_one_choice_each(taxonomy):
    assert all(taxonomy.by_path(taxonomy.path(k)) == k for k in taxonomy.by_key)


@pytest.mark.parametrize("line, hours", [
    ("من ساعة", 1), ("من ساعتين", 2), ("من ٣ ساعات", 3), ("من يوم", 24), ("من يومين", 48), ("منذ 5 أيام", 120), ("امبارح", 24),
    ("من أسبوع", 168), ("من 3 أسابيع", 504), ("من 30 دقيقة", 0.5), ("من 5 دقايق", 1 / 12), ("النهاردة", 0), ("القاهرة", 0),
    ("منذ أقل من ساعة", 0), ("من أقل من ساعة", 0), ("من 64 ساعات", 64), ("1 day ago", 24), ("3 hours ago", 3), ("today", 0),
])
def test_age_written_in_the_channel(line, hours):
    assert ad_age(f"مطلوب محاسب\n\nنزل: {line}\n\nلمزيد من الوظائف").total_seconds() == pytest.approx(hours * 3600)


@pytest.mark.parametrize("minutes, words", [
    (-3, "منذ أقل من ساعة"), (0, "منذ أقل من ساعة"), (59, "منذ أقل من ساعة"), (60, "منذ ساعة"), (125, "منذ ساعتين"), (180, "منذ 3 ساعات"),
    (11 * 60, "منذ 11 ساعة"), (1440, "منذ يوم"), (2 * 1440, "منذ يومين"), (9 * 1440, "منذ 9 أيام"), (40 * 1440, "منذ شهر"),
])
def test_age_in_words(minutes, words):
    assert since(timedelta(minutes=minutes)) == words


@pytest.mark.parametrize("ad, label", [  # titles seen in the channel
    ("Accounts Intern", "محاسبة"), ("Tax Manager", "محاسبة › ضرائب"), ("Financial Planning & Analysis (FP&A) Executive", "محاسبة"),
    ("رئيس قسم أوراق القبض (Notes Receivable Section Head)", "محاسبة › ذمم وموردين"), ("بارستا", "مطاعم › باريستا"),
    ("مساعدين فرائد تشيكن وفاست فوود", "مطاعم وكافيهات"), ("Cold Calling (إنجليزي B2)", "كول سنتر › تلي سيلز"),
    ("Appointment Setters", "تلي سيلز › حجز مواعيد"), ("UK Airline Account", "كول سنتر › إنترناشيونال"),
    ("Back Office (GDS experience)", "سكرتارية وأعمال إدارية"), ("Admin & Facilities", "سكرتارية وأعمال إدارية"),
    ("شغل مصانع", "عمال إنتاج وتعبئة وتغليف"), ("محضرين طلبات (Order Preparers)", "مخازن ولوجستيات"),
])
def test_titles_from_the_channel(taxonomy, ad, label):
    assert label in {taxonomy.label(k) for k in taxonomy.classify(ad)}


@pytest.mark.parametrize("utc, text", [
    ((2026, 12, 24, 10, 47), "٢٤ ديسمبر ٢٠٢٦ ؛ ١٢:٣٠م"), ((2026, 12, 23, 22, 5), "٢٤ ديسمبر ٢٠٢٦ ؛ ١٢:٠٠ص"),
    ((2026, 7, 1, 6, 0), "١ يوليو ٢٠٢٦ ؛ ٩:٠٠ص"),  # summer time
])
def test_posting_date(utc, text):
    assert posted_on(datetime(*utc, tzinfo=timezone.utc)) == text


@pytest.mark.parametrize("body, line", [
    ("أفراد أمن — 10,000 جنيه (26 يوم)\n\nالتجمع", "فرصة عمل في مجال الأمن والحراسة في القاهرة. الراتب: 10,000 جنيه (26 يوم)"),
    ("محاسب — مرتب 8000 جنيه", "فرصة عمل في مجال المحاسبة. الراتب: 8000 جنيه"),
    ("محاسب", "فرصة عمل في مجال المحاسبة"), ("محاسب — بدون خبرة", "فرصة عمل في مجال المحاسبة. بدون خبرة"),
    ("صيادلة — مرتبات مجزية", "فرصة عمل في مجال الصيدلة. مرتبات مجزية"), ("شيء غير معروف", ""),
    ("مندوب مبيعات\n\nشركة الشروق\n\nالجيزة", "فرصة عمل في مجال المبيعات في الجيزة"),
    ("كول سنتر عربي من البيت", "فرصة عمل في مجال خدمة العملاء والكول سنتر من البيت"),
    ("محاسب\n📋 وصف كتبه الناشر", "وصف كتبه الناشر"),
])
def test_short_description(taxonomy, body, line):
    assert describe(parse(body), sorted(taxonomy.classify(body)), PLACES.find(body), taxonomy) == line


def test_long_ads_keep_their_text(taxonomy):
    body = "مطلوب محاسب\nالمهام:\n- قيود يومية\n- إقفال شهري\n\n📝 المستندات المطلوبة: بطاقة\nللتواصل 01012345678"
    text = layout(body, ["01012345678"], [], [], taxonomy, datetime.now(timezone.utc), timedelta())
    assert body.split("\n", 1)[1] in text and "📞" not in text


def test_apply_button_falls_back_to_the_form():
    assert apply_link("محاسب\n📝 تقديم https://forms.gle/abc", []) == "https://forms.gle/abc"
    assert apply_link("محاسب\n📝 تقديم https://bad_host/ab", []) is None and apply_link("محاسب\n📧 a@b.com", ["a@b.com"]) is None


def test_pay_by_experience_does_not_ask_for_it():
    assert find_years("مدير فرع — الراتب حسب الخبرة") is None and find_years("راتب مجزٍ وفقا للخبرة") is None
    assert find_years("محاسب خبرة 3 سنوات — من 16,000 جنيه حسب الخبرة") == 3


def test_pay_range_is_not_a_phone_number():
    assert pay_of(parse("سواقين تريلا — 19000-21500 جنيه")) == "19000 لـ 21500 جنيه"
    assert pay_of(parse("محاسب — 9,000 جنيه")) == "9,000 جنيه" and pay_of(parse("محاسب")) == ""


@pytest.mark.parametrize("line, marked", [
    ("📄 <b>CV واحد</b> للشركات", True), ("💼 <b>Telesales (بنات)</b>", True), ("<b>3.</b> HR مسؤول تعيينات", True),
    ("<b>محاسب</b> Senior", False), ("💼 <b>Office Manager</b>", False), ("https://example.com/job", False),
    ("📩 رابط التقديم / https://wa.me/201012345678", False), ("&lt;محاسب&gt;", False),
])
def test_arabic_lines_stay_right_to_left(line, marked):
    assert right_to_left(f"أول سطر\n{line}") == f"أول سطر\n{RLM if marked else ''}{line}"
    assert right_to_left(right_to_left(line)) == right_to_left(line)
    assert clean_body(right_to_left(line)) == line
