from pipeline.publisher import clean_tags, norm_text, seo_check

DESC = "x" * 130


def payload(**kw):
    p = {"title": "Nepal wins the cup", "excerpt": "Nepal won.", "seoTitle": "Nepal wins",
         "seoDescription": DESC, "seoFocusKeyword": "nepal",
         "content": "<p>Nepal won today.</p>", "tags": ["a1", "b2", "c3", "d4", "e5"]}
    p.update(kw)
    return p


def test_valid_passes():
    assert seo_check(payload()) is None


def test_no_silent_truncation_description_refused():
    assert "seoDescription" in seo_check(payload(seoDescription="y" * 200))


def test_long_tag_not_truncated_refused():
    assert "tags" in seo_check(payload(tags=["a1", "b2", "c3", "d4", "z" * 80]))


def test_normalisation():
    assert norm_text("  a  b​c d \n") == "a bc d"
    assert norm_text("é") == "é"
    assert seo_check(payload(seoDescription="​" + DESC + " ")) is None


def test_description_length_in_chars_not_bytes():
    assert seo_check(payload(seoDescription="न" * 130)) is None


def test_tags_dedupe_case_insensitive():
    assert clean_tags(["Foo", "foo ", "FOO", "bar"]) == ["Foo", "bar"]
    assert "tag" in seo_check(payload(tags=["a1", "A1", "b2", "c3", "d4", "e5"]))


def test_keyword_whole_word_and_case():
    assert "keyword" in seo_check(payload(title="Nepali team", excerpt="Nepali win",
                                          content="<p>Nepali today</p>"))
    assert seo_check(payload(seoFocusKeyword="NEPAL")) is None
    assert seo_check(payload(seoFocusKeyword="nepal won", title="Nepal won big", content="<p>Nepal won today.</p>")) is None
    assert "first paragraph" in seo_check(payload(content="<p>Nepalese today</p>"))


def test_tag_hygiene_drops_and_gate_refuses():
    bad = ["<b>x</b>", "a>b", "#tag", "see www.x.com", "http://x.y", "ta\tg"]
    assert clean_tags(bad + ["ok1"]) == ["ok1"]
    assert "tag" in seo_check(payload(tags=["a1", "b2", "c3", "d4", "#e5"]))
    # fewer than 5 after cleaning: refused, not padded
    assert "tags" in seo_check(payload(tags=["a1", "b2", "c3", "d4"]))


def test_joiners_kept_other_cf_stripped_in_tags():
    assert clean_tags(["a\u200db\u200bc"]) == ["a\u200dbc"]


def test_hyphen_space_dedupe_key():
    assert clean_tags(["foo bar", "Foo-Bar", "x1"]) == ["foo bar", "x1"]


def test_count_after_dedupe_refused():
    assert "tag" in seo_check(payload(tags=["a1", "b2", "c3", "d 4", "d-4"]))


def test_keyword_over_100_refused():
    k = "nepal" + "x" * 100
    assert "keyword" in seo_check(payload(seoFocusKeyword=k, title=k, excerpt=k, content=f"<p>{k}</p>"))


def test_raw_tags_dropped_refused():
    p = payload()  # pre-cleaned payload looks fine
    assert seo_check(p) is None
    assert "dropped" in seo_check(p, raw_tags=p["tags"] + ["#bad"])
