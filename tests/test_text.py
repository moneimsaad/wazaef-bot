import pytest

from jobsbot.places import PLACES
from jobsbot.traits import find_traits, find_years

from jobsbot.render import job_message, whatsapp
from jobsbot.textnorm import broken_rule, extract_contacts, fingerprint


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
    assert [levels.count(i) for i in range(3)] == [77, 399, 123]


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


def test_long_job_fits_and_keeps_contact(taxonomy):
    job = {"body": "<&" * 4000 + " 01012345678", "contacts": ["01012345678"], "source_url": None, "places": [], "traits": [], "min_years": None}
    text = job_message(job, ["f9.s1.c1"], taxonomy)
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
    assert sum(len(s.domains) for s in taxonomy.sectors.values()) == len(taxonomy.domains) == 77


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
    ("مهندس بخبرة 2 إلى 6 سنوات", 2), ("بخبرة لا تقل عن سنة للانضمام لمكتب", 1), ("خبرة سنتين", 2), ("خبرة 5+ سنين", 5),
    ("خبرة ثلاث سنوات", 3), ("3 years of experience", 3), ("Experience: 4 years", 4), ("5 سنوات خبرة في المجال", 5),
    ("خبرة فنادق، السن 20-35 سنة", 1), ("السن حتى 30 سنة خبرة فنادق", 1), ("خبرة والسن 25 سنة", 1), ("خبرة حتى 5 سنوات", 1),
    ("خبرة محاسب عام", 1), ("بدون خبرة", 0), ("يفضل خبرة 3 سنوات", None), ("محاسب", None), ("العمر 25 سنة", None),
])
def test_years_of_experience(ad, years):
    assert find_years(ad) == years
