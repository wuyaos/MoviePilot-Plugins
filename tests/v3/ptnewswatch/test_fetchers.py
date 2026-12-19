import json

from ptnewswatch.core.auth.mp_site_cookie import SiteAuth
from ptnewswatch.core.fetchers.nexus_topic import NexusTopicFetcher
from ptnewswatch.core.models import SourceAuthMode, SourceKind, SourceSpec


class FakeResponse:
    def __init__(self, *, url: str, status_code: int = 200, text: str = "", headers=None, json_data=None):
        self.url = url
        self.status_code = status_code
        self.headers = headers or {}
        self._json_data = json_data
        self.text = json.dumps(json_data, ensure_ascii=False) if json_data is not None else text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        if self._json_data is None:
            return json.loads(self.text)
        return self._json_data


def _tjupt_source(url="https://www.tjupt.org/forums.php?action=viewtopic&topicid=15461&page=last#last"):
    return SourceSpec(
        "tjupt_digest", "tjupt", "TJUPT 开放注册汇总帖", SourceKind.NEXUS_TOPIC,
        url, SourceAuthMode.MP_SITE_COOKIE, site_domain="tjupt.org",
    )


def _v2_topic_payload(page: int, last_page: int, posts: list[dict]) -> dict:
    return {
        "data": {"topic": {"id": 15461}, "posts": posts},
        "meta": {"pagination": {"page": page, "last_page": last_page, "per_page": 10}},
    }


def _v2_post(post_id: int, username: str, body: str, created_at: str = "2026-11-30 01:11:25", deleted: bool = False):
    return {
        "id": post_id,
        "author": {"id": 1, "user": {"username": username}},
        "body": body,
        "created_at": created_at,
        "deleted": deleted,
    }


def test_nexus_rejects_cross_origin_previous_page(monkeypatch):
    resp = FakeResponse(
        url="https://pterclub.net/forums.php?action=viewtopic&topicid=1&page=last",
        text='''<a href="https://evil.example/previous">上一页</a>
        <div><table id="pid1"><tr><td><a href="userdetails.php?id=1">U</a>
        <span title="2026-08-20 08:00:00">now</span></td></tr></table></div>
        <table class="main post"><tr><td>正文标题</td></tr></table>''',
    )
    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", lambda *args, **kwargs: resp)
    source = SourceSpec(
        "pter_digest", "pter", "PTer", SourceKind.NEXUS_TOPIC,
        "https://pterclub.net/forums.php?action=viewtopic&topicid=1&page=last",
        SourceAuthMode.MP_SITE_COOKIE, site_domain="pterclub.net",
    )
    result = NexusTopicFetcher().fetch(source, SiteAuth(cookie="secret", status="mp_site_cookie"))
    assert result.success is False
    assert "非同源" in result.error


def test_tjupt_legacy_redirect_switches_to_v2_json_api_last_two_pages(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_get(url, headers=None, **kwargs):
        calls.append((url, dict(headers or {})))
        if "forums.php" in url:
            return FakeResponse(
                url=url, status_code=301,
                headers={"Location": "/v2/forum/p/242484"},
            )
        if url.endswith("/v2/forum/p/242484"):
            return FakeResponse(url=url, text='<!doctype html><html><body><div id="root"></div></body></html>')
        if url.endswith("/api/v2/forum/posts/242484/location"):
            return FakeResponse(url=url, json_data={"data": {"topic_id": 15461, "page": 31}})
        if url.endswith("/api/v2/forum/topics/15461?page=31"):
            return FakeResponse(url=url, json_data=_v2_topic_payload(
                31, 31, [_v2_post(242484, "失去的东西", "站点名称及类别：动漫\r\n开注中")],
            ))
        if url.endswith("/api/v2/forum/topics/15461?page=30"):
            return FakeResponse(url=url, json_data=_v2_topic_payload(
                30, 31, [_v2_post(241653, "赵梓琛", "站点名称及类别：DStudio 综合\r\n9月25日开注")],
            ))
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)
    result = NexusTopicFetcher(pages=2).fetch(_tjupt_source(), SiteAuth(cookie="c=1", ua="UA", status="mp_site_cookie"))
    assert result.success is True
    assert {e.entry_id for e in result.entries} == {"tjupt_digest:242484", "tjupt_digest:241653"}
    api_calls = [(u, h) for u, h in calls if "/api/v2/forum/" in u]
    assert len(api_calls) == 3
    assert all(h.get("X-TJUPT-Request") == "1" for _, h in api_calls)
    entry_242484 = next(e for e in result.entries if e.entry_id == "tjupt_digest:242484")
    assert entry_242484.link == "https://www.tjupt.org/v2/forum/p/242484"


def test_tjupt_direct_v2_topic_url_fetches_last_two_pages_without_html(monkeypatch):
    calls: list[str] = []

    def fake_get(url, headers=None, **kwargs):
        calls.append(url)
        if url.endswith("/api/v2/forum/topics/15461?page=1"):
            return FakeResponse(url=url, json_data=_v2_topic_payload(1, 3, [_v2_post(1, "A", "首楼")]))
        if url.endswith("/api/v2/forum/topics/15461?page=3"):
            return FakeResponse(url=url, json_data=_v2_topic_payload(3, 3, [_v2_post(30, "B", "第三页新帖")]))
        if url.endswith("/api/v2/forum/topics/15461?page=2"):
            return FakeResponse(url=url, json_data=_v2_topic_payload(2, 3, [_v2_post(20, "C", "第二页帖子")]))
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)
    source = _tjupt_source("https://www.tjupt.org/v2/forum/t/15461")
    result = NexusTopicFetcher(pages=2).fetch(source, SiteAuth(cookie="c=1", status="mp_site_cookie"))
    assert result.success is True
    assert {e.entry_id for e in result.entries} == {"tjupt_digest:30", "tjupt_digest:20"}
    assert all("/api/v2/forum/" in u for u in calls)


def test_tjupt_v2_single_page_topic_reuses_first_request(monkeypatch):
    calls: list[str] = []

    def fake_get(url, headers=None, **kwargs):
        calls.append(url)
        return FakeResponse(url=url, json_data=_v2_topic_payload(1, 1, [_v2_post(10, "A", "唯一页")]))

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)
    source = _tjupt_source("https://www.tjupt.org/v2/forum/t/15461")
    result = NexusTopicFetcher(pages=2).fetch(source, SiteAuth(cookie="c=1", status="mp_site_cookie"))
    assert result.success is True
    assert len(calls) == 1
    assert [e.entry_id for e in result.entries] == ["tjupt_digest:10"]


def test_tjupt_v2_401_reports_expired_cookie(monkeypatch):
    def fake_get(url, headers=None, **kwargs):
        return FakeResponse(
            url=url, status_code=401,
            json_data={"error": {"code": "unauthenticated", "message": "未登录或登录已失效"}},
        )

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)
    source = _tjupt_source("https://www.tjupt.org/v2/forum/t/15461")
    result = NexusTopicFetcher().fetch(source, SiteAuth(cookie="expired", status="mp_site_cookie"))
    assert result.success is False
    assert "Cookie 已失效" in result.error


def test_tjupt_v2_all_deleted_posts_fails_cleanly(monkeypatch):
    def fake_get(url, headers=None, **kwargs):
        return FakeResponse(
            url=url,
            json_data=_v2_topic_payload(1, 1, [_v2_post(10, "A", "已删", deleted=True)]),
        )

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)
    source = _tjupt_source("https://www.tjupt.org/v2/forum/t/15461")
    result = NexusTopicFetcher().fetch(source, SiteAuth(cookie="c=1", status="mp_site_cookie"))
    assert result.success is False
    assert "未解析到帖子" in result.error

def test_tjupt_v2_location_404_falls_back_to_query_topic_id(monkeypatch):
    def fake_get(url, headers=None, **kwargs):
        if "forums.php" in url:
            return FakeResponse(url=url, status_code=301, headers={"Location": "/v2/forum/p/999999"})
        if url.endswith("/v2/forum/p/999999"):
            return FakeResponse(url=url, text='<div id="root"></div>')
        if url.endswith("/api/v2/forum/posts/999999/location"):
            return FakeResponse(url=url, status_code=404, json_data={"error": {"code": "not_found"}})
        if url.endswith("/api/v2/forum/topics/15461?page=1"):
            return FakeResponse(url=url, json_data=_v2_topic_payload(1, 2, [_v2_post(1, "A", "首楼")]))
        if url.endswith("/api/v2/forum/topics/15461?page=2"):
            return FakeResponse(url=url, json_data=_v2_topic_payload(2, 2, [_v2_post(2, "B", "新帖")]))
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)
    result = NexusTopicFetcher(pages=2).fetch(_tjupt_source(), SiteAuth(cookie="c=1", status="mp_site_cookie"))
    assert result.success is True
    assert {e.entry_id for e in result.entries} == {"tjupt_digest:1", "tjupt_digest:2"}


def test_redirect_without_location_header_fails_immediately(monkeypatch):
    closed = []

    class ClosingRedirect(FakeResponse):
        def close(self):
            closed.append(True)

    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return ClosingRedirect(url=url, status_code=302, headers={})

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)
    result = NexusTopicFetcher().fetch(_tjupt_source(), SiteAuth(cookie="c=1", status="mp_site_cookie"))
    assert result.success is False
    assert "缺少 Location" in result.error
    assert len(calls) == 1
    assert closed == [True]

def test_get_same_origin_retries_transient_dns_and_timeout_errors(monkeypatch):
    import requests
    from ptnewswatch.core.fetchers.common import get_same_origin

    sleeps: list[float] = []
    attempts = 0

    def fake_get(url, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise requests.exceptions.ConnectionError("Failed to resolve 'invites.fun'")
        if attempts == 2:
            raise requests.exceptions.ReadTimeout("timed out")
        return FakeResponse(url=url, status_code=200, text="ok")

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)
    monkeypatch.setattr("ptnewswatch.core.fetchers.common.time.sleep", lambda s: sleeps.append(s))

    resp = get_same_origin(
        "https://invites.fun/atom/t/PT_FY",
        origin_url="https://invites.fun/atom/t/PT_FY",
        headers={},
        proxies=None,
        timeout=15,
        context="来源",
    )
    assert resp.status_code == 200
    assert attempts == 3
    assert sleeps == [2.0, 4.0]


def test_get_same_origin_exhausts_retries_and_reraises(monkeypatch):
    import pytest
    import requests
    from ptnewswatch.core.fetchers.common import get_same_origin

    attempts = 0

    def fake_get(url, **kwargs):
        nonlocal attempts
        attempts += 1
        raise requests.exceptions.ConnectionError("NameResolutionError")

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)
    monkeypatch.setattr("ptnewswatch.core.fetchers.common.time.sleep", lambda s: None)

    with pytest.raises(requests.exceptions.ConnectionError, match="NameResolutionError"):
        get_same_origin(
            "https://invites.fun/atom/t/PT_FY",
            origin_url="https://invites.fun/atom/t/PT_FY",
            headers={},
            proxies=None,
            timeout=15,
            context="来源",
        )
    assert attempts == 3
