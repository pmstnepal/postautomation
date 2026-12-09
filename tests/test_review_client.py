"""Offline tests for the reviewer-facing client methods (mocked session)."""
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from api_integration.pmst_api import (  # noqa: E402
    PMSTAPIClient, ArticleApiError, ArticleBadRequest, ArticleForbidden, ContentChangedError)


def _client(status=200, text="", payload=None):
    cog = MagicMock()
    cog.get_auth_headers.return_value = {"Authorization": "Bearer t"}
    c = PMSTAPIClient("https://api.example/prod/api/", cog)
    resp = MagicMock(status_code=status, text=text)
    resp.json.return_value = payload if payload is not None else {}
    c.session = MagicMock()
    c.session.get.return_value = resp
    c.session.patch.return_value = resp
    return c


def test_get_by_id_returns_json():
    c = _client(payload={"id": 5, "reviewHash": "abc"})
    assert c.get_article_by_id(5)["reviewHash"] == "abc"
    assert c.session.get.call_args[0][0] == "https://api.example/prod/api/articles/id/5"


def test_update_status_body_and_note():
    c = _client(payload={"id": 5, "status": "published"})
    c.update_status(5, "published", "h1")
    assert c.session.patch.call_args.kwargs["json"] == {"status": "published", "reviewHash": "h1"}
    c.update_status(5, "rejected", "h1", note="dup")
    assert c.session.patch.call_args.kwargs["json"]["note"] == "dup"
    assert c.session.patch.call_args[0][0] == "https://api.example/prod/api/articles/5/status"


def test_update_status_204_no_content_is_success():
    # The real API returns 204 with an empty body; parsing it as JSON must not happen.
    c = _client(status=204)
    c.session.patch.return_value.content = b""
    c.session.patch.return_value.json.side_effect = ValueError("no JSON body")
    assert c.update_status(5, "published", "h1") == {}


@pytest.mark.parametrize("status,text,exc", [
    (400, "bad", ArticleBadRequest),
    (403, "no", ArticleForbidden),
    (409, '{"code":"CONTENT_CHANGED"}', ContentChangedError),
    (409, '{"code":"OTHER"}', ArticleApiError),
    (500, "boom", ArticleApiError),
])
def test_errors_are_distinct(status, text, exc):
    c = _client(status=status, text=text)
    with pytest.raises(exc) as ei:
        c.update_status(5, "published", "h")
    assert type(ei.value) is exc
    assert ei.value.status_code == status


def test_poster_does_not_call_review_methods():
    root = Path(__file__).resolve().parent.parent
    for f in list(root.glob("pipeline/*.py")) + [root / "main.py"]:
        if f.name in ("review.py", "reimage.py"):   # the reviewer is the one module that is supposed to use them
            continue
        t = f.read_text(encoding="utf-8")
        assert "update_status(" not in t and "get_article_by_id(" not in t, f
