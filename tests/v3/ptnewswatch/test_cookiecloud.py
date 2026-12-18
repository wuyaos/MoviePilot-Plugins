import json
import sys
import types
from pathlib import Path

from ptnewswatch.core.auth.cookiecloud import (
    find_cookie_for_url,
    load_cookiecloud_cookies,
    resolve_invites_cookie,
)


def test_domain_boundary_and_manual_priority():
    cookies = {"evilinvites.fun": "bad", ".invites.fun": "good"}
    assert find_cookie_for_url(cookies, "https://invites.fun/") == "good"
    assert resolve_invites_cookie("manual", fetcher=lambda _: "cloud") == ("manual", False)
    assert resolve_invites_cookie("", fetcher=lambda _: "cloud") == ("cloud", True)


def test_v3_local_cookiecloud_decrypt_and_filters(tmp_path: Path, monkeypatch):
    key = "mykey123"
    (tmp_path / f"{key}.json").write_text(
        json.dumps({"encrypted": "CIPHER"}), encoding="utf-8"
    )
    payload = {
        "cookie_data": {
            "invites.fun": [
                {"domain": ".invites.fun", "name": "flarum_session", "value": "abc"},
                {"domain": "invites.fun", "name": "flarum_remember", "value": "xyz"},
                {"domain": ".invites.fun", "name": "bad;name", "value": "x"},
                {"domain": ".invites.fun", "name": "CookieAutoDeleteBrowsingDataCleanup", "value": "1"},
            ],
            "cfonly.example": [
                {"domain": "cfonly.example", "name": "cf_clearance", "value": "cf"},
            ],
        }
    }
    fake_settings = types.SimpleNamespace(
        COOKIECLOUD_KEY=key,
        COOKIECLOUD_PASSWORD="secret",
        COOKIECLOUD_ENABLE_LOCAL=True,
        COOKIE_PATH=str(tmp_path),
    )
    fake_utils = types.ModuleType("app.sdk.utilities")

    class _FakeCrypto:
        @staticmethod
        def decrypt(cipher, crypt_key):
            assert cipher == "CIPHER"
            assert len(crypt_key) == 16
            return json.dumps(payload).encode("utf-8")

    fake_utils.CryptoJsUtils = _FakeCrypto
    monkeypatch.setattr(sys.modules["app.sdk.config"], "settings", fake_settings)
    monkeypatch.setitem(sys.modules, "app.sdk.utilities", fake_utils)

    cookies = load_cookiecloud_cookies()
    assert cookies == {"invites.fun": "flarum_session=abc; flarum_remember=xyz"}
    assert find_cookie_for_url(cookies, "https://invites.fun/atom/t/PT_FY") == "flarum_session=abc; flarum_remember=xyz"


def test_v3_local_cookiecloud_blocks_path_traversal(tmp_path: Path, monkeypatch):
    fake_settings = types.SimpleNamespace(
        COOKIECLOUD_KEY="../escape",
        COOKIECLOUD_PASSWORD="secret",
        COOKIECLOUD_ENABLE_LOCAL=True,
        COOKIE_PATH=str(tmp_path),
    )
    fake_utils = types.ModuleType("app.sdk.utilities")
    fake_utils.CryptoJsUtils = types.SimpleNamespace(decrypt=lambda *a: b"{}")
    monkeypatch.setattr(sys.modules["app.sdk.config"], "settings", fake_settings)
    monkeypatch.setitem(sys.modules, "app.sdk.utilities", fake_utils)

    assert load_cookiecloud_cookies() == {}
