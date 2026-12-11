import logging
from pipeline import yt_link, review

HTML = """<html><body><nav><a href="https://youtu.be/NAVNAVNAV01">x</a></nav>
<article><p>Story</p><iframe src="https://www.youtube.com/embed/AAAAAAAAAAA?rel=0"></iframe>
<a href="https://www.youtube.com/watch?v=BBBBBBBBBBB">watch</a><a href="https://youtu.be/CCCCCCCCCCC">s</a>
<a href="https://www.youtube.com/shorts/DDDDDDDDDDD">s</a><iframe src="https://www.youtube-nocookie.com/embed/EEEEEEEEEEE"></iframe>
<a href="https://www.youtube.com/@pub?sub_confirmation=1">Subscribe</a>
<div class="related-posts"><a href="https://youtu.be/RELRELRELR1">r</a></div></article>
<aside><iframe src="https://www.youtube.com/embed/SIDESIDESI1"></iframe></aside><footer><a href="https://youtu.be/FOOTFOOTFO1">f</a></footer></body></html>"""


def test_extract():
    ids = [l["videoId"] for l in yt_link.extract_links(HTML)]
    assert ids == ["AAAAAAAAAAA", "BBBBBBBBBBB", "CCCCCCCCCCC", "DDDDDDDDDDD", "EEEEEEEEEEE"]
    assert yt_link.extract_links(HTML)[0]["url"] == "https://www.youtube.com/watch?v=AAAAAAAAAAA"


def fb_ok(title="Pushpa Official Trailer", chan="Pushpa Films"):
    import json
    return lambda url, mx, t=10: (json.dumps({"title": title, "author_name": chan}).encode(), "application/json")


def test_relevance_and_unavailable():
    topic = {"topic": "Pushpa Returns trailer released", "category": "entertainment"}
    srcs = [{"yt_links": [{"videoId": "AAAAAAAAAAA", "url": "u1", "embedded": False}]}]
    assert yt_link.from_sources(topic, srcs, fb_ok("Cooking show", "Chef")) is None   # linked, unrelated
    assert yt_link.from_sources(topic, srcs, fb_ok())["url"] == "u1"

    def boom(*a, **k):
        raise OSError("x")
    assert yt_link.from_sources(topic, srcs, boom) is None


def test_fallback_skipped_without_key(caplog):
    cfg = {"youtube_embed": True}
    topic = {"topic": "Pushpa Returns trailer released", "category": "sports"}
    yt_link.KEY_NOTE["logged"] = False
    with caplog.at_level(logging.INFO):
        assert yt_link.pick(cfg, topic, [], None, fetch_bytes=fb_ok()) is None
    assert "search fallback off" in caplog.text


def test_fallback_with_key_any_category():
    cfg = {"youtube_embed": True}
    topic = {"topic": "Pushpa Returns trailer released", "category": "nepal-news"}
    yt_embed_res = {"items": [{"id": {"videoId": "ZZZZZZZZZZZ"}, "snippet": {"title": "Pushpa Returns Official Trailer", "channelTitle": "Pushpa Returns Official"}}]}
    r = yt_link.pick(cfg, topic, [], "k", fetch_bytes=fb_ok(), search=lambda k, p: yt_embed_res)
    assert r and r["videoId"] == "ZZZZZZZZZZZ"


class Api:
    def __init__(self, art):
        self.art, self.puts = art, []

    def get_article_by_id(self, i):
        return dict(self.art)

    def put_article(self, i, body):
        self.puts.append(body)
        self.art.update(body)


class Env:
    cfg = {"youtube_embed": True}
    fetch_bytes = None

    def __init__(self, art):
        self.api = Api(art)


def test_reviewer_fills_bot_empty():
    art = {"id": 1, "title": "Pushpa Returns trailer", "slug": "s", "content": "c", "category": "entertainment", "status": "pending",
           "reviewHash": "h", "youtubeLink": ""}
    env, rep = Env(art), {"actions": [], "_srcs": [{"yt_links": [{"videoId": "AAAAAAAAAAA", "url": "https://www.youtube.com/watch?v=AAAAAAAAAAA", "embedded": True}]}]}
    review._youtube_step(env, art, rep, yt_key=None, fetch_bytes=fb_ok())
    assert env.api.puts[0]["youtubeLink"].endswith("AAAAAAAAAAA") and rep["youtube_fix"]


def test_reviewer_clears_unavailable_and_errors_dont_raise():
    art = {"id": 1, "title": "t", "slug": "s", "content": "c", "status": "pending", "reviewHash": "h", "youtubeLink": "https://www.youtube.com/watch?v=AAAAAAAAAAA"}

    class E(Exception):
        response = type("R", (), {"status_code": 404})()

    def gone(*a, **k):
        raise E()
    env, rep = Env(dict(art)), {"actions": []}
    review._youtube_step(env, art, rep, fetch_bytes=gone)
    assert env.api.puts[0]["youtubeLink"] == ""
    env2, rep2 = Env(dict(art)), {"actions": []}
    env2.api.put_article = lambda *a: (_ for _ in ()).throw(RuntimeError("x"))
    assert review._youtube_step(env2, art, rep2, fetch_bytes=gone) == art and "youtube_note" in rep2


def test_user_post_note_only():
    assert yt_link.is_release({"topic": "New song release by X"})
