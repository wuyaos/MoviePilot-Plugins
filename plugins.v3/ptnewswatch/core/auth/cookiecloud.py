"""药丸 Atom Cookie：手工配置优先，空值时通过 V3 CookieCloud 自解密精确补取。"""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from hashlib import md5
from pathlib import Path
from urllib.parse import quote, urlparse, urlsplit

_CF_ONLY_COOKIES = {
    "cf_clearance", "__cf_bm", "__cfruid", "__cf_chl_tk",
    "cf_chl_prog", "cf_chl_seq", "cf_chl_rc_ni", "cf_chl_rc_m",
}
_IGNORED_COOKIE_NAMES = {
    "CookieAutoDeleteBrowsingDataCleanup",
    "CookieAutoDeleteCleaningDiscarded",
}


def find_cookie_for_url(cookies: Mapping[str, str] | None, site_url: str) -> str:
    host = (urlparse(site_url).hostname or "").lower().rstrip(".")
    if not host or not cookies:
        return ""
    for raw_domain, value in cookies.items():
        domain = str(raw_domain).lower().strip().lstrip(".").rstrip(".")
        if value and (host == domain or host.endswith(f".{domain}")):
            return str(value).strip()
    return ""


def load_cookiecloud_cookies() -> dict[str, str]:
    """只读宿主 CookieCloud，返回 {domain: cookie串}；不可用返回空 dict。

    V3 使用宿主 settings 与 CryptoJsUtils 自解密，不依赖旧版 CookieCloudHelper。
    """
    result: dict[str, str] = {}
    try:
        from app.sdk.config import settings
        from app.sdk.utilities import CryptoJsUtils

        key = (getattr(settings, "COOKIECLOUD_KEY", "") or "").strip()
        password = (getattr(settings, "COOKIECLOUD_PASSWORD", "") or "").strip()
        if not key or not password:
            return result
        if getattr(settings, "COOKIECLOUD_ENABLE_LOCAL", False):
            # KEY 只作为单个文件名，禁止路径穿越；本地模式不降级发远端请求。
            if key in {".", ".."} or any(char in key for char in "/\\:"):
                return result
            data = json.loads(
                (Path(settings.COOKIE_PATH) / f"{key}.json").read_text(encoding="utf-8")
            )
        else:
            from app.sdk.network import RequestUtils

            server = (getattr(settings, "COOKIECLOUD_HOST", "") or "").strip().rstrip("/")
            parsed = urlsplit(server)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.query
                or parsed.fragment
            ):
                return result
            response = RequestUtils(timeout=20, content_type="application/json").get_res(
                url=f"{server}/get/{quote(key, safe='')}",
                allow_redirects=False,
                raise_exception=True,
            )
            if response is None:
                return result
            try:
                if response.status_code != 200:
                    return result
                data = response.json()
            finally:
                response.close()
        crypt_key = md5(f"{key}-{password}".encode()).hexdigest()[:16].encode()
        payload = json.loads(
            CryptoJsUtils.decrypt(data["encrypted"], crypt_key).decode("utf-8")
        )
        groups = payload.get("cookie_data", payload)
        if not isinstance(groups, dict):
            return result
        by_domain: dict[str, dict[str, str]] = {}
        for items in groups.values():
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                domain = str(item.get("domain", "")).strip().lower().lstrip(".").rstrip(".")
                name, value = item.get("name"), item.get("value")
                if not domain or not isinstance(name, str) or not name or not isinstance(value, str):
                    continue
                if name in _IGNORED_COOKIE_NAMES:
                    continue
                if any(char in name + value for char in "\r\n;") or "=" in name:
                    continue
                by_domain.setdefault(domain, {})[name] = value
        for domain, cookies in by_domain.items():
            if cookies and not set(cookies) <= _CF_ONLY_COOKIES:
                result[domain] = "; ".join(f"{n}={v}" for n, v in cookies.items())
    except Exception:
        return {}
    return result


def fetch_cookiecloud_cookie(site_url: str) -> str:
    return find_cookie_for_url(load_cookiecloud_cookies(), site_url)


def resolve_site_cookie(
    configured_cookie: str,
    *,
    site_url: str,
    fetcher: Callable[[str], str] = fetch_cookiecloud_cookie,
) -> tuple[str, bool]:
    """返回 (cookie, 是否需要完整回写插件配置)。"""
    configured = (configured_cookie or "").strip()
    if configured:
        return configured, False
    fetched = (fetcher(site_url) or "").strip()
    return fetched, bool(fetched)


def refresh_site_cookie(
    current_cookie: str,
    *,
    site_url: str,
    fetcher: Callable[[str], str] = fetch_cookiecloud_cookie,
) -> str:
    """Cookie 失效时尝试从 CookieCloud 拉取新值；与旧值相同或为空则返回空串。"""
    fetched = (fetcher(site_url) or "").strip()
    if fetched and fetched != (current_cookie or "").strip():
        return fetched
    return ""


def resolve_invites_cookie(
    configured_cookie: str,
    *,
    site_url: str = "https://invites.fun/",
    fetcher: Callable[[str], str] = fetch_cookiecloud_cookie,
) -> tuple[str, bool]:
    """药丸 Atom Cookie：手工配置优先，空值时 CookieCloud 精确补取。"""
    return resolve_site_cookie(configured_cookie, site_url=site_url, fetcher=fetcher)


def resolve_fengchao_cookie(
    configured_cookie: str,
    *,
    site_url: str = "https://fengchao.chat/",
    fetcher: Callable[[str], str] = fetch_cookiecloud_cookie,
) -> tuple[str, bool]:
    """蜂巢 Cookie：手工配置优先，空值时 CookieCloud 精确补取。"""
    return resolve_site_cookie(configured_cookie, site_url=site_url, fetcher=fetcher)
