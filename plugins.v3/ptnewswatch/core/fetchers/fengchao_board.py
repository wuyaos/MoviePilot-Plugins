"""蜂巢新版（fengchao.chat）版块帖子 JSON API 抓取器。"""
from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import urlsplit

from ..models import SourceSpec
from ..parsers.fengchao_board import (
    extract_fengchao_board_slug,
    parse_fengchao_board_posts,
)
from .common import fetch_result, get_same_origin

_DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 PTNewsWatch/1.1"
)


class FengchaoBoardFetcher:
    def __init__(self, *, timeout: int = 30, proxy_url: str | None = None):
        self.timeout = timeout
        self.proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None

    def fetch(self, source: SourceSpec, *, cookie: str = "", ua: str = ""):
        fetched_at = datetime.now(timezone.utc)
        if not cookie:
            return fetch_result(
                source, False, error="蜂巢 Cookie 未配置且 CookieCloud 未匹配",
                fetched_at=fetched_at,
            )
        slug = extract_fengchao_board_slug(source.url)
        if not slug:
            return fetch_result(
                source, False, error="蜂巢版块地址格式无效，需为 /boards/<slug>",
                fetched_at=fetched_at,
            )
        origin_base = _origin_base(source.url)
        api_url = f"{origin_base}/api/boards/{slug}/posts?sort=new"
        headers = {
            "Accept": "application/json",
            "Cookie": cookie,
            "User-Agent": ua or _DEFAULT_UA,
            "Referer": f"{origin_base}/boards/{slug}",
        }
        try:
            response = get_same_origin(
                api_url, origin_url=source.url, headers=headers,
                proxies=self.proxies, timeout=self.timeout, context="蜂巢",
            )
            try:
                final_path = (urlsplit(response.url).path or "").rstrip("/").lower()
                if response.status_code in (401, 403) or final_path == "/login":
                    raise PermissionError("蜂巢 Cookie 已失效")
                response.raise_for_status()
                content_type = (response.headers.get("Content-Type") or "").lower()
                if "html" in content_type and "json" not in content_type:
                    raise PermissionError("蜂巢 Cookie 已失效")
                try:
                    payload = response.json()
                except Exception as error:
                    raise ValueError("蜂巢接口返回非 JSON 内容") from error
            finally:
                close = getattr(response, "close", None)
                if callable(close):
                    close()
            entries = parse_fengchao_board_posts(
                payload, source, origin_base, target_slug=slug,
            )
            return fetch_result(source, True, entries=entries, fetched_at=fetched_at)
        except Exception as error:
            return fetch_result(source, False, error=str(error), fetched_at=fetched_at)


def _origin_base(url: str) -> str:
    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.netloc}"
