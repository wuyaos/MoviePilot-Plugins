import json
from datetime import datetime, timezone

import pytest

from ptnewswatch.core.config import PluginConfig, migrate_source_urls
from ptnewswatch.core.engine import DigestEngine
from ptnewswatch.core.fetchers.fengchao_board import FengchaoBoardFetcher
from ptnewswatch.core.models import SourceAuthMode, SourceKind, SourceSpec
from ptnewswatch.core.parsers.fengchao_board import (
    extract_fengchao_board_slug,
    parse_fengchao_board_posts,
)


class FakeResponse:
    def __init__(
        self,
        *,
        url: str,
        status_code: int = 200,
        text: str = "",
        headers: dict | None = None,
        json_data=None,
    ):
        self.url = url
        self.status_code = status_code
        self.headers = headers or {"Content-Type": "application/json; charset=utf-8"}
        self._json_data = json_data
        self.text = json.dumps(json_data, ensure_ascii=False) if json_data is not None else text
        self.closed = False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        if self._json_data is None:
            return json.loads(self.text)
        return self._json_data

    def close(self):
        self.closed = True


def _fengchao_source(url: str = "https://fengchao.chat/boards/pt") -> SourceSpec:
    return SourceSpec(
        source_id="fengchao_pt",
        site_id="fengchao",
        title="蜂巢 · PT生态",
        kind=SourceKind.FENGCHAO_BOARD,
        url=url,
        auth_mode=SourceAuthMode.FENGCHAO_COOKIE,
        site_domain="fengchao.chat",
    )


def _board_payload(items: list[dict], *, code: int = 0, message: str = "") -> dict:
    payload = {"code": code, "data": {"items": items}}
    if message:
        payload["message"] = message
    return payload


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://fengchao.chat/boards/pt", "pt"),
        ("https://fengchao.chat/boards/pt-invites/", "pt-invites"),
        ("https://fengchao.chat/boards/pt_2/posts?sort=new", "pt_2"),
        ("/boards/pt", "pt"),
        ("/boards/pt-invites/", "pt-invites"),
        ("https://fengchao.chat/posts/8330", ""),
        ("https://fengchao.chat/boards/", ""),
        ("https://fengchao.chat/", ""),
        ("", ""),
    ],
)
def test_extract_fengchao_board_slug(url, expected):
    assert extract_fengchao_board_slug(url) == expected


def test_parse_fengchao_board_posts_normal_and_markdown_cleanup():
    excerpt = (
        "# 一级标题\n"
        "## 二级标题\n"
        "这是 **加粗正文** 与 __重点内容__，[站点入口](https://example.com/site)\n"
        "![封面截图](https://example.com/cover.png)\n"
        "> 引用提示：注意考核要求\n"
        "---\n"
        "2026 - 开注快讯 - 限时三天\n"
    )
    payload = _board_payload([
        {
            "id": 9001,
            "slug": "8330",
            "boardSlug": "pt",
            "pinScope": "NONE",
            "title": "某大站限时开放注册",
            "authorName": "蜂巢播报员",
            "authorUsername": "reporter01",
            "publishedAtRaw": "2026-12-18T06:30:00Z",
            "excerpt": excerpt,
        },
        {
            "id": 9002,
            "slug": "8331",
            "boardSlug": "pt",
            "title": "作者回退用户名测试",
            "authorName": "",
            "authorUsername": "fallback_user",
            "publishedAtRaw": "2026-12-18T07:00:00+08:00",
            "excerpt": "普通摘要",
        },
    ])

    entries = parse_fengchao_board_posts(
        payload, _fengchao_source(), "https://fengchao.chat", target_slug="pt",
    )
    assert len(entries) == 2

    first = entries[0]
    assert first.entry_id == "https://fengchao.chat/posts/8330"
    assert first.link == "https://fengchao.chat/posts/8330"
    assert first.title == "某大站限时开放注册"
    assert first.author == "蜂巢播报员"
    assert first.published_at == datetime(2026, 12, 18, 6, 30, tzinfo=timezone.utc)
    assert "一级标题" in first.content
    assert "二级标题" in first.content
    assert "#" not in first.content
    assert "**" not in first.content
    assert "__" not in first.content
    assert "加粗正文" in first.content
    assert "重点内容" in first.content
    assert "站点入口：https://example.com/site" in first.content
    assert "[图片]" in first.content
    assert "![" not in first.content
    assert "> 引用提示：注意考核要求" in first.content
    assert "---" not in first.content
    assert "2026 - 开注快讯 - 限时三天" in first.content.splitlines()

    second = entries[1]
    assert second.entry_id == "https://fengchao.chat/posts/8331"
    assert second.link == "https://fengchao.chat/posts/8331"
    assert second.author == "fallback_user"
    assert second.published_at == datetime(2026, 12, 17, 23, 0, tzinfo=timezone.utc)


def test_parse_fengchao_board_posts_filters_global_pins_and_other_boards():
    payload = _board_payload([
        {
            "id": 1,
            "slug": "global-pin",
            "boardSlug": "pt",
            "pinScope": "GLOBAL",
            "title": "全站公告",
            "publishedAtRaw": "2026-12-18T01:00:00Z",
        },
        {
            "id": 2,
            "slug": "other-board-post",
            "boardSlug": "pt-invites",
            "pinScope": "NONE",
            "title": "邀请专区帖子",
            "publishedAtRaw": "2026-12-18T02:00:00Z",
        },
        {
            "id": 3,
            "slug": "zone-pin",
            "boardSlug": "pt",
            "pinScope": "ZONE",
            "title": "本版块分区置顶",
            "publishedAtRaw": "2026-12-18T03:00:00Z",
        },
        {
            "id": 4,
            "slug": "normal-post",
            "boardSlug": "PT",
            "pinScope": "",
            "title": "本版块正常帖子",
            "publishedAtRaw": "2026-12-18T04:00:00Z",
        },
    ])

    entries = parse_fengchao_board_posts(
        payload, _fengchao_source(), "https://fengchao.chat/", target_slug="pt",
    )
    assert [e.entry_id for e in entries] == [
        "https://fengchao.chat/posts/zone-pin",
        "https://fengchao.chat/posts/normal-post",
    ]
    assert [e.link for e in entries] == [
        "https://fengchao.chat/posts/zone-pin",
        "https://fengchao.chat/posts/normal-post",
    ]


def test_parse_fengchao_board_posts_raises_on_nonzero_code():
    payload = {"code": 40100, "message": "未授权访问", "data": {"items": []}}
    with pytest.raises(ValueError, match="未授权访问"):
        parse_fengchao_board_posts(
            payload, _fengchao_source(), "https://fengchao.chat", target_slug="pt",
        )


def test_fengchao_fetcher_requests_board_api_with_cookie_and_referer(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_get(url, headers=None, **kwargs):
        calls.append((url, dict(headers or {})))
        return FakeResponse(
            url=url,
            json_data=_board_payload([
                {
                    "id": 100,
                    "slug": "8801",
                    "boardSlug": "pt",
                    "title": "蜂巢新版帖子",
                    "authorName": "Tester",
                    "publishedAtRaw": "2026-12-18T05:00:00Z",
                    "excerpt": "正文内容",
                }
            ]),
        )

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)
    result = FengchaoBoardFetcher().fetch(_fengchao_source(), cookie="fc_sid=secret")

    assert result.success is True
    assert len(calls) == 1
    req_url, req_headers = calls[0]
    assert req_url == "https://fengchao.chat/api/boards/pt/posts?sort=new"
    assert req_headers["Cookie"] == "fc_sid=secret"
    assert req_headers["Referer"] == "https://fengchao.chat/boards/pt"
    assert req_headers["Accept"] == "application/json"
    assert [e.entry_id for e in result.entries] == ["https://fengchao.chat/posts/8801"]


def test_fengchao_fetcher_fails_on_empty_cookie(monkeypatch):
    called = []
    monkeypatch.setattr(
        "ptnewswatch.core.fetchers.common.requests.get",
        lambda *args, **kwargs: called.append(args),
    )
    result = FengchaoBoardFetcher().fetch(_fengchao_source(), cookie="")
    assert result.success is False
    assert "未配置" in result.error
    assert called == []


def test_fengchao_fetcher_fails_on_http_401(monkeypatch):
    def fake_get(url, **kwargs):
        return FakeResponse(url=url, status_code=401, json_data={"code": 401, "message": "Unauthorized"})

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)
    result = FengchaoBoardFetcher().fetch(_fengchao_source(), cookie="fc_sid=expired")
    assert result.success is False
    assert "Cookie 已失效" in result.error


def test_fengchao_fetcher_fails_on_307_redirect_to_login(monkeypatch):
    def fake_get(url, **kwargs):
        if "/api/boards/" in url:
            return FakeResponse(url=url, status_code=307, headers={"Location": "/login"})
        if url.endswith("/login"):
            return FakeResponse(
                url="https://fengchao.chat/login",
                status_code=200,
                headers={"Content-Type": "text/html; charset=utf-8"},
                text="<html><body>请先登录</body></html>",
            )
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)
    result = FengchaoBoardFetcher().fetch(_fengchao_source(), cookie="fc_sid=expired")
    assert result.success is False
    assert "Cookie 已失效" in result.error


def test_fengchao_fetcher_fails_on_html_login_page(monkeypatch):
    def fake_get(url, **kwargs):
        return FakeResponse(
            url=url,
            status_code=200,
            headers={"Content-Type": "text/html; charset=utf-8"},
            text="<!doctype html><html><body>Login</body></html>",
        )

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)
    result = FengchaoBoardFetcher().fetch(_fengchao_source(), cookie="fc_sid=expired")
    assert result.success is False
    assert "Cookie 已失效" in result.error


@pytest.mark.parametrize("bad_url", ["", "https://fengchao.chat/posts/8330", "https://fengchao.chat/boards/"])
def test_fengchao_fetcher_fails_on_missing_or_invalid_board_url(monkeypatch, bad_url):
    called = []
    monkeypatch.setattr(
        "ptnewswatch.core.fetchers.common.requests.get",
        lambda *args, **kwargs: called.append(args),
    )
    result = FengchaoBoardFetcher().fetch(_fengchao_source(bad_url), cookie="fc_sid=ok")
    assert result.success is False
    assert "/boards/<slug>" in result.error
    assert called == []


def test_engine_fengchao_empty_cookie_fetches_cookiecloud_and_saves_full_config(monkeypatch):
    monkeypatch.setattr(
        "ptnewswatch.core.auth.cookiecloud.load_cookiecloud_cookies",
        lambda: {"fengchao.chat": "fc_sid=from_cc"},
    )
    request_cookies: list[str] = []

    def fake_get(url, headers=None, **kwargs):
        request_cookies.append((headers or {}).get("Cookie", ""))
        return FakeResponse(
            url=url,
            json_data=_board_payload([
                {
                    "id": 10,
                    "slug": "9010",
                    "boardSlug": "pt",
                    "title": "CC 自动拉取成功",
                    "authorName": "Bot",
                    "publishedAtRaw": "2026-12-18T08:00:00Z",
                    "excerpt": "新消息",
                }
            ]),
        )

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)

    cfg = PluginConfig(
        enabled=True,
        notify=True,
        cron="15 */6 * * *",
        fengchao_cookie="",
        source_fengchao_pt_enabled=True,
    )
    saved_configs: list[dict] = []
    saved_states: list[dict] = []
    notifications: list[tuple[str, str]] = []

    engine = DigestEngine(
        config=cfg,
        state={},
        save_state=lambda s: saved_states.append(s),
        save_config=lambda c: saved_configs.append(c.to_dict()),
        notify=lambda title, text: notifications.append((title, text)),
    )
    engine.run("fengchao_pt")

    assert request_cookies == ["fc_sid=from_cc"]
    assert len(saved_configs) == 1
    assert saved_configs[0]["fengchao_cookie"] == "fc_sid=from_cc"
    assert saved_configs[0]["cron"] == "15 */6 * * *"
    assert saved_configs[0]["source_fengchao_pt_enabled"] is True
    assert saved_configs[0]["source_fengchao_pt_urls"] == "https://fengchao.chat/boards/pt"
    assert saved_states[-1]["last_run"]["success_sources"] == 1
    assert saved_states[-1]["last_run"]["failed_sources"] == 0
    assert len(notifications) == 1


def test_engine_fengchao_401_refreshes_cookie_once_saves_and_retries_success(monkeypatch):
    monkeypatch.setattr(
        "ptnewswatch.core.auth.cookiecloud.load_cookiecloud_cookies",
        lambda: {"fengchao.chat": "fc_sid=renewed"},
    )
    from ptnewswatch.core import engine as engine_mod

    orig_refresh = engine_mod.refresh_site_cookie
    refresh_calls: list[tuple[str, str]] = []

    def spy_refresh(current_cookie, *, site_url, **kwargs):
        refresh_calls.append((current_cookie, site_url))
        return orig_refresh(current_cookie, site_url=site_url, **kwargs)

    monkeypatch.setattr(engine_mod, "refresh_site_cookie", spy_refresh)

    request_cookies: list[str] = []

    def fake_get(url, headers=None, **kwargs):
        cookie = (headers or {}).get("Cookie", "")
        request_cookies.append(cookie)
        if cookie == "fc_sid=stale":
            return FakeResponse(url=url, status_code=401, json_data={"code": 401})
        return FakeResponse(
            url=url,
            json_data=_board_payload([
                {
                    "id": 11,
                    "slug": "9011",
                    "boardSlug": "pt",
                    "title": "续期后抓取成功",
                    "authorName": "Bot",
                    "publishedAtRaw": "2026-12-18T08:10:00Z",
                    "excerpt": "重试成功",
                }
            ]),
        )

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)

    cfg = PluginConfig(
        enabled=True,
        notify=True,
        fengchao_cookie="fc_sid=stale",
        source_fengchao_pt_enabled=True,
    )
    saved_configs: list[dict] = []
    saved_states: list[dict] = []
    notifications: list[tuple[str, str]] = []

    engine = DigestEngine(
        config=cfg,
        state={},
        save_state=lambda s: saved_states.append(s),
        save_config=lambda c: saved_configs.append(c.to_dict()),
        notify=lambda title, text: notifications.append((title, text)),
    )
    engine.run("fengchao_pt")

    assert refresh_calls == [("fc_sid=stale", "https://fengchao.chat/")]
    assert request_cookies == ["fc_sid=stale", "fc_sid=renewed"]
    assert len(saved_configs) == 1
    assert saved_configs[0]["fengchao_cookie"] == "fc_sid=renewed"
    assert saved_states[-1]["last_run"]["success_sources"] == 1
    assert saved_states[-1]["last_run"]["failed_sources"] == 0
    assert len(notifications) == 1


def test_engine_fengchao_401_with_same_cookiecloud_cookie_does_not_retry_loop(monkeypatch):
    monkeypatch.setattr(
        "ptnewswatch.core.auth.cookiecloud.load_cookiecloud_cookies",
        lambda: {"fengchao.chat": "fc_sid=stale"},
    )
    from ptnewswatch.core import engine as engine_mod

    orig_refresh = engine_mod.refresh_site_cookie
    refresh_calls: list[str] = []

    def spy_refresh(current_cookie, *, site_url, **kwargs):
        refresh_calls.append(current_cookie)
        return orig_refresh(current_cookie, site_url=site_url, **kwargs)

    monkeypatch.setattr(engine_mod, "refresh_site_cookie", spy_refresh)

    http_calls: list[str] = []

    def fake_get(url, headers=None, **kwargs):
        http_calls.append(url)
        return FakeResponse(url=url, status_code=401, json_data={"code": 401})

    monkeypatch.setattr("ptnewswatch.core.fetchers.common.requests.get", fake_get)

    cfg = PluginConfig(
        enabled=True,
        notify=True,
        fengchao_cookie="fc_sid=stale",
        source_fengchao_pt_enabled=True,
    )
    saved_configs: list[dict] = []
    saved_states: list[dict] = []
    notifications: list[tuple[str, str]] = []

    engine = DigestEngine(
        config=cfg,
        state={},
        save_state=lambda s: saved_states.append(s),
        save_config=lambda c: saved_configs.append(c.to_dict()),
        notify=lambda title, text: notifications.append((title, text)),
    )
    engine.run("fengchao_pt")

    assert refresh_calls == ["fc_sid=stale"]
    assert len(http_calls) == 1
    assert saved_configs == []
    assert notifications == []
    last_run = saved_states[-1]["last_run"]
    assert last_run["failed_sources"] == 1
    assert last_run["success_sources"] == 0
    assert any("蜂巢 Cookie 已失效" in err for err in last_run["errors"])


@pytest.mark.parametrize(
    ("source_id", "raw", "expected"),
    [
        ("fengchao_pt", "https://pting.club/boards/pt/rss.xml", "https://fengchao.chat/boards/pt"),
        ("fengchao_invites", "https://pting.club/boards/pt-invites", "https://fengchao.chat/boards/pt-invites"),
        ("fengchao_pt", "https://fengchao.chat/boards/pt/rss.xml", "https://fengchao.chat/boards/pt"),
        ("fengchao_pt", "https://fengchao.chat/boards/pt", "https://fengchao.chat/boards/pt"),
        (
            "fengchao_pt",
            "https://pting.club/boards/pt/rss.xml\nhttps://pting.club/boards/pt-invites\nhttps://fengchao.chat/boards/pt/rss.xml",
            "https://fengchao.chat/boards/pt\nhttps://fengchao.chat/boards/pt-invites\nhttps://fengchao.chat/boards/pt",
        ),
        ("invites_pt_fy", "https://invites.fun/atom/t/PT_FY", "https://invites.fun/atom/t/PT_FY"),
    ],
)
def test_migrate_source_urls_idempotent(source_id, raw, expected):
    once = migrate_source_urls(source_id, raw)
    assert once == expected
    assert migrate_source_urls(source_id, once) == expected
