import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pipeline import core_facts as cf, money  # noqa: E402
from pipeline import verifier  # noqa: E402

KAB = "The team received 13 crore 2 lakh 84 thousand 227 rupees in total."
SRC = {"url": "https://english.ratopati.com/x", "domain": "english.ratopati.com", "publisher": "Ratopati", "title": "Kabaddi",
       "text": KAB + " The Sarathi unit raised 10 lakh 25 thousand 230 rupees. Kabaddi 5 earned Rs 13,02,84,227.", "date": "2026-12-08"}
IND = {"url": "https://www.ndtv.com/y", "domain": "ndtv.com", "publisher": "NDTV", "title": "t", "text": "The fine was Rs 500 crore.", "date": "2026-12-08"}


def vals(t, **kw):
    return [(m["currency"], m["value"]) for m in money.extract(t, **kw)]


def fields(text, c, where="content"):
    return [f for f in cf.check_fields({where: text}, c, include_dates=False) if f["kind"].startswith("money")]


def test_normalisation_forms_agree():
    want = [("NPR", Decimal(130284227))]
    assert vals("13 crore 2 lakh 84 thousand 227 rupees") == want
    assert vals("Rs 13,02,84,227") == want and vals("NPR 130,284,227") == want
    assert vals("रु १३ करोड २ लाख ८४ हजार २२७") == want
    assert vals("Rs 10 lakh 25 thousand 230") == [("NPR", Decimal(1025230))]
    assert vals("Rs 1.025 million") == [("NPR", Decimal(1025000))]
    assert vals("१३ करोड रुपैयाँ") == [("NPR", Decimal(130000000))]
    assert vals("5 arba rupees") == [("NPR", Decimal(5 * 10**9))] and vals("2 kharab rupees")[0][1] == Decimal(2 * 10**11)
    assert vals("$1.5 million") == [("USD", Decimal(1500000))] and vals("₹5 lakh") == [("INR", Decimal(500000))]
    assert vals("5 people and 10 lakh votes") == []   # no currency marker: not money


def test_rs_in_indian_source_is_inr():
    c = cf.corpus_for_sources([SRC, IND])
    assert ("INR", Decimal(5 * 10**9)) in [(m["currency"], m["value"]) for m in c.money]
    f = fields("Rs 500 crore was the fine.", c)
    assert f and f[0]["kind"] == "money_currency" and "INR" in f[0]["expected"]


def test_formats_exact_value_and_currency():
    c = cf.corpus_for_sources([SRC])
    assert fields("The team got Rs 13,02,84,227.", c) == []
    f = fields("The team got NPR 130,284,227.", c)
    assert f and f[0]["severity"] == "variant" and f[0]["expected"]   # same value, other notation -> rewrite to source form
    f = fields("The team got $130,284,227.", c)
    assert f[0]["kind"] == "money_currency" and f[0]["severity"] == "refuse"
    assert fields("The team got Rs 13,02,84,228.", c)[0]["kind"] == "money"


def test_qualified_rounding_directions():
    c = cf.corpus_for_sources([SRC])
    assert fields("The team got over Rs 13 crore.", c) == []
    assert fields("The team got nearly Rs 13.1 crore.", c) == []
    assert fields("The team got over Rs 14 crore.", c)
    assert fields("The team got Rs 13 crore.", c)           # no qualifier -> refused
    assert fields("Sarathi raised about Rs 1.025 million.", c) == []
    assert fields("Sarathi raised about Rs 1 million.", c) == []      # 2.5% off, within +-5%
    assert fields("Sarathi raised about Rs 2 million.", c)


def test_conversion_and_sum_rules():
    c = cf.corpus_for_sources([SRC])
    f = fields("Sarathi raised Rs 10 lakh 25 thousand 230 ($7,700).", c)
    assert f[0]["kind"] == "money_conversion" and "no dated exchange rate" in f[0]["message"]
    c.fx_rates = [{"from": "USD", "to": "NPR", "rate": 133.5, "date": "2026-12-09", "source": "Nepal Rastra Bank"}]
    exp = money.convert(Decimal(1025230), "NPR", "USD", c.fx_rates)
    assert exp["value"] == Decimal(7680) and "2026-12-09" in exp["label"]
    ok = f"Sarathi raised Rs 10 lakh 25 thousand 230 (${exp['value']:,} at the 2026-12-09 rate)."
    assert fields(ok, c) == []
    f = fields(f"Sarathi raised Rs 10 lakh 25 thousand 230 (${exp['value']:,}).", c)   # unlabelled
    assert f and f[0]["kind"] == "money_conversion" and "2026-12-09" in f[0]["expected"]
    assert fields("Sarathi raised Rs 10 lakh 25 thousand 230 ($9,999).", c)[0]["kind"] == "money_conversion"
    total = 130284227 + 1025230
    assert fields(f"Together they got Rs {total:,}.", c)[0]["kind"] == "money_sum"


def test_money_not_double_counted_as_number_and_in_title():
    c = cf.corpus_for_sources([SRC])
    out = cf.check_fields({"title": "Team gets Rs 13 crore 2 lakh 84 thousand 227", "content": "<p>Rs 13,02,84,227 reached the team.</p>"}, c,
                          include_dates=False)
    assert [f for f in out if f["kind"] in ("number", "money")] == []
    bad = cf.check_fields({"title": "Team gets Rs 15 crore"}, c, include_dates=False)
    assert bad[0]["where"] == "title" and not cf.money_removable(bad[0])   # critical: held


def test_facts_table_has_money_row():
    t = cf.facts_table([SRC, IND])
    assert "MONEY" in t and "NPR 130,284,227" in t and "INR 5,000,000,000" in t


def test_drop_sentence_not_lead():
    html = "<p>Lead sentence is fine. Another.</p><p>Rs 99 was spent. The end.</p>"
    assert cf.drop_money_sentence(html, "Rs 99") == "<p>Lead sentence is fine. Another.</p><p>The end.</p>"
    assert cf.drop_money_sentence("<p>Rs 99 was spent. Next.</p>", "Rs 99") is None   # lead -> hold


def test_verifier_repairs_format_removes_nonlead_and_holds_title(monkeypatch):
    c = cf.corpus_for_sources([SRC])
    draft = {"title": "Kabaddi 5 team gets funds", "excerpt": "Funds.", "seo": {}, "html":
             "<p>The team got NPR 130,284,227.</p><p>Sarathi raised Rs 77 lakh. More text.</p>"}
    fs = cf.check_fields(cf.draft_fields(draft), c, include_dates=False)
    fixes = cf.autofix_variants(draft, fs)
    assert fixes and "Rs 13,02,84,227" in draft["html"] or "13 crore 2 lakh" in draft["html"]
    fs = cf.check_fields(cf.draft_fields(draft), c, include_dates=False)
    wrong = [f for f in fs if cf.money_removable(f)]
    assert len(wrong) == 1
    draft["html"] = cf.drop_money_sentence(draft["html"], wrong[0]["found"])
    assert "77 lakh" not in draft["html"] and "More text." in draft["html"]
    assert verifier.money is money


def test_users_post_flagged_not_edited():
    from pipeline import review
    c = cf.corpus_for_sources([SRC])
    f = fields("The team got $130,284,227.", c)[0]
    assert review.fact_flaggable(f) and "currency" in cf.plain_english(f)
    assert "expected" in f and f["amount"] == "USD 130,284,227"
