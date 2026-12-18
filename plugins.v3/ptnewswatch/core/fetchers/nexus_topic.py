"""NexusPHP 传统主题页与 TJUPT V2 论坛 JSON API 抓取器。"""
from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

from ..auth.mp_site_cookie import SiteAuth
from ..models import ForumEntry, SourceSpec
from ..parsers.nexus_topic import (
    extract_previous_page_url,
    extract_v2_forum_target,
    extract_v2_last_page,
    is_login_page,
    parse_nexus_topic,
    parse_positive_int,
    parse_tjupt_v2_posts,
)
from ..url_utils import same_origin
from .common import fetch_result, get_same_origin


class NexusTopicFetcher:
    def __init__(self, *, timeout: int = 30, proxy_url: str | None = None, pages: int = 2):
        self.timeout = timeout
        self.pages = min(5, max(1, pages))
        self.proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None

    def fetch(self, source: SourceSpec, auth: SiteAuth):
        fetched_at = datetime.now(timezone.utc)
        if not auth.cookie:
            error_msg = (
                "读取 MoviePilot 站点信息失败"
                if auth.status == "site_lookup_failed"
                else "未找到 MoviePilot 站点 Cookie"
            )
            return fetch_result(source, False, error=error_msg, fetched_at=fetched_at)
        headers = {
            "Cookie": auth.cookie,
            "User-Agent": auth.ua or "Mozilla/5.0 PTNewsWatch/1.0",
            "Referer": source.url.split("#", 1)[0],
        }
        try:
            direct_v2 = extract_v2_forum_target(source.url)
            if direct_v2:
                entries = self._fetch_v2_forum(source, auth, direct_v2[0], direct_v2[1])
                return fetch_result(source, True, entries=entries, fetched_at=fetched_at)

            entries_by_id: dict[str, ForumEntry] = {}
            url = source.url
            for _ in range(self.pages):
                if not url:
                    break
                response = get_same_origin(
                    url, origin_url=source.url, headers=headers,
                    proxies=self.proxies, timeout=self.timeout, context="论坛",
                )
                try:
                    if response.status_code in (401, 403):
                        raise PermissionError("论坛 Cookie 已失效")
                    response.raise_for_status()
                    final_url = response.url
                    html_text = response.text
                finally:
                    _close_quietly(response)

                if is_login_page(final_url, html_text):
                    raise PermissionError("论坛 Cookie 已失效")

                # 兼容旧版 forums.php 重定向到新版 SPA（如 TJUPT /v2/forum/p/<pid>）。
                redirected_v2 = extract_v2_forum_target(final_url)
                if redirected_v2 and not entries_by_id:
                    entries = self._fetch_v2_forum(
                        source, auth, redirected_v2[0], redirected_v2[1],
                        fallback_topic_id=_query_topic_id(source.url),
                    )
                    return fetch_result(source, True, entries=entries, fetched_at=fetched_at)

                entries = parse_nexus_topic(html_text, source)
                if not entries:
                    if not entries_by_id:
                        raise ValueError("论坛最后一页未解析到帖子")
                    break
                for entry in entries:
                    entries_by_id[entry.entry_id] = entry
                previous = extract_previous_page_url(html_text, final_url)
                if previous and not same_origin(source.url, previous):
                    raise PermissionError("论坛上一页链接指向非同源地址")
                url = previous
            return fetch_result(
                source, True, entries=list(entries_by_id.values()),
                fetched_at=fetched_at,
            )
        except Exception as error:
            return fetch_result(source, False, error=str(error), fetched_at=fetched_at)

    def _fetch_v2_forum(
        self,
        source: SourceSpec,
        auth: SiteAuth,
        target_kind: str,
        target_id: str,
        *,
        fallback_topic_id: str = "",
    ) -> list[ForumEntry]:
        origin_base = _origin_base(source.url)
        api_headers = {
            "Cookie": auth.cookie,
            "User-Agent": auth.ua or "Mozilla/5.0 PTNewsWatch/1.0",
            "Referer": f"{origin_base}/v2/forum/",
            "Accept": "application/json",
            "X-TJUPT-Request": "1",
        }
        topic_id = target_id if target_kind == "topic" else ""
        hint_page = 1

        if target_kind == "post":
            location_url = f"{origin_base}/api/v2/forum/posts/{target_id}/location"
            try:
                location_payload = self._get_v2_json(location_url, source.url, api_headers)
            except PermissionError:
                raise
            except Exception:
                if not fallback_topic_id:
                    raise
                location_payload = {}
            loc_data = location_payload.get("data") if isinstance(location_payload, dict) else None
            if isinstance(loc_data, dict):
                raw_tid = str(loc_data.get("topic_id") or "").strip()
                if raw_tid.isdigit():
                    topic_id = raw_tid
                parsed_page = parse_positive_int(loc_data.get("page"))
                if parsed_page is not None:
                    hint_page = parsed_page
            if not topic_id and fallback_topic_id:
                topic_id = fallback_topic_id
                hint_page = 1

        if not topic_id:
            raise ValueError("论坛 V2 接口未解析到主题 ID")

        page_payloads: dict[int, dict] = {}
        first_url = f"{origin_base}/api/v2/forum/topics/{topic_id}?page={hint_page}"
        first_payload = self._get_v2_json(first_url, source.url, api_headers)
        page_payloads[hint_page] = first_payload
        last_page = extract_v2_last_page(first_payload, fallback=hint_page)

        target_pages = list(range(last_page, max(0, last_page - self.pages), -1))
        entries_by_id: dict[str, ForumEntry] = {}
        for page_num in target_pages:
            payload = page_payloads.get(page_num)
            if payload is None:
                page_url = f"{origin_base}/api/v2/forum/topics/{topic_id}?page={page_num}"
                payload = self._get_v2_json(page_url, source.url, api_headers)
                page_payloads[page_num] = payload
            for entry in parse_tjupt_v2_posts(payload, source, origin_base):
                entries_by_id[entry.entry_id] = entry

        if not entries_by_id:
            raise ValueError("论坛最后一页未解析到帖子")
        return list(entries_by_id.values())

    def _get_v2_json(self, url: str, origin_url: str, headers: dict) -> dict:
        response = get_same_origin(
            url, origin_url=origin_url, headers=headers,
            proxies=self.proxies, timeout=self.timeout, context="论坛",
        )
        try:
            if response.status_code in (401, 403):
                raise PermissionError("论坛 Cookie 已失效")
            response.raise_for_status()
            if is_login_page(response.url, response.text):
                raise PermissionError("论坛 Cookie 已失效")
            try:
                payload = response.json()
            except Exception as error:
                raise ValueError("论坛接口返回非 JSON 内容") from error
        finally:
            _close_quietly(response)
        if not isinstance(payload, dict):
            raise ValueError("论坛接口响应结构无效")
        return payload


def _close_quietly(response) -> None:
    close = getattr(response, "close", None)
    if callable(close):
        close()


def _origin_base(url: str) -> str:
    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.netloc}"


def _query_topic_id(url: str) -> str:
    query = parse_qs(urlsplit(url).query)
    raw = (query.get("topicid") or [""])[0].strip()
    return raw if raw.isdigit() else ""
