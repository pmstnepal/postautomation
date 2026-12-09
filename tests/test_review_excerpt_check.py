"""Risk review 2026-12-08: the reviewer's model check must read the excerpt and SEO fields, so a reversed result that
appears only there ("Nepal beat India 35-30" when India won) cannot be auto-published unread."""
from pipeline import review


def test_article_check_text_includes_excerpt_and_seo():
    art = {"title": "Final ends 35-30", "excerpt": "Nepal beat India 35-30 in the final.",
           "seoTitle": "Nepal beat India 35-30", "seoDescription": "Nepal won the final 35-30 against India.",
           "content": "<p>India won the final 35-30.</p>"}
    t = review.article_check_text(art)
    for part in ("Final ends 35-30", "Excerpt: Nepal beat India 35-30 in the final.", "SEO title: Nepal beat India 35-30",
                 "SEO description: Nepal won the final 35-30 against India.", "India won the final 35-30."):
        assert part in t


def test_article_check_text_skips_empty_fields():
    t = review.article_check_text({"title": "T", "excerpt": "  ", "content": "<p>Body.</p>"})
    assert "Excerpt:" not in t and "SEO" not in t and t.endswith("Body.")


def test_contradicted_excerpt_claim_is_marked_in_head():
    class Env:
        def call(self, *a, **k):
            return {"claims": [{"sentence": "Nepal beat India 35-30 in the final.", "verdict": "contradicted", "note": "India won"}],
                    "flags": []}
        now = __import__("datetime").datetime(2026, 12, 8)
    art = {"id": "x", "title": "Final ends 35-30", "excerpt": "Nepal beat India 35-30 in the final.",
           "content": "<p>India won the final 35-30.</p>", "createdAt": "2026-12-08T00:00:00"}
    srcs = [{"text": "India won the final 35-30.", "domain": "kathmandupost.com", "url": "https://kathmandupost.com/a", "loaded": True}]
    m = review.bot_model_check(Env(), art, srcs, "bot_claims", None)
    c = m["claims"][0]
    assert c["in_head"] is True and c["in_body"] is False
