"""StageAbove（原 PTSKit）REST API + PoW + 长效设备凭证适配器离线测试。"""
import base64
import hashlib
import json
import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parents[3] / "plugins.v3"))

from autoptcheckin.core import native
from autoptcheckin.core.credentials import Credential
from autoptcheckin.core.models import LoginPage, LoginStatus, SignStatus
from autoptcheckin.core.registry import get_native_module, site_id_for_domain
from autoptcheckin.core.runner import SignRunner
from autoptcheckin.core.sitemodel import SignContext
from autoptcheckin.integrations import ptskit
from autoptcheckin.sites.native.ptskit import StageAbove


class StubResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.text = payload if isinstance(payload, str) else json.dumps(payload)


def ok_env(data):
    return StubResponse(200, {"code": 0, "data": data, "message": "ok"})


def err_env(status_code, message):
    return StubResponse(status_code, {"code": status_code, "message": message})


def make_request(responses):
    calls = []

    def request(method, url, *, headers, payload):
        calls.append({"method": method, "url": url, "headers": dict(headers), "payload": payload})
        item = responses[len(calls) - 1]
        if isinstance(item, Exception):
            raise item
        return item

    return request, calls


def make_http(responses):
    calls = []

    def handle(method, url, headers=None, json=None):
        calls.append({"method": method, "url": url, "headers": dict(headers or {}), "payload": json})
        item = responses[len(calls) - 1]
        if isinstance(item, Exception):
            raise item
        return item

    http = SimpleNamespace(
        cookies={},
        get=lambda url, headers=None, referer=None: handle("GET", url, headers=headers),
        post=lambda url, json=None, headers=None, data=None, referer=None, allow_redirects=None: handle("POST", url, headers=headers, json=json),
    )
    return http, calls


def status_data(*, enabled=True, checked_today=False, pow_enabled=True, pow_difficulty=2, captcha_enabled=False):
    return {
        "enabled": enabled,
        "checked_today": checked_today,
        "pow_enabled": pow_enabled,
        "pow_difficulty": pow_difficulty,
        "captcha_enabled": captcha_enabled,
    }


def _check_pow(challenge, nonce, difficulty):
    digest = hashlib.sha256(f"{challenge}{nonce}".encode("utf-8")).hexdigest()
    return digest.startswith("0" * difficulty)


# ---- 基础工具 ----

def test_extract_device_cookie_strips_short_lived_token():
    raw = 'stageabove_token=expired_jwt; stageabove_device="dev_abc123"; foo=bar'
    assert ptskit.extract_device_cookie(raw) == "stageabove_device=dev_abc123"
    assert ptskit.extract_device_cookie("stageabove_token=only_token") == ""
    assert ptskit.extract_device_cookie("") == ""


def test_resolve_device_cookie_priority():
    get_data = lambda key: {"ptskit": {"cookie": "stageabove_device=from_table"}} if key == "cookies.table" else None
    assert ptskit.resolve_device_cookie(
        "ptskit", {"cookie": "stageabove_device=from_mp"},
        get_data=get_data, custom_cookie="stageabove_device=from_custom",
    ) == "stageabove_device=from_table"
    assert ptskit.resolve_device_cookie(
        "ptskit", {"cookie": "stageabove_device=from_mp"},
        get_data=lambda _: {}, custom_cookie="stageabove_device=from_custom",
    ) == "stageabove_device=from_mp"
    assert ptskit.resolve_device_cookie(
        "ptskit", {}, get_data=lambda _: {}, custom_cookie="stageabove_device=from_custom",
    ) == "stageabove_device=from_custom"


def test_solve_pow_matches_worker_spec():
    for difficulty in (1, 2, 3):
        challenge = f"chal_{difficulty}"
        nonce = ptskit.solve_pow(challenge, difficulty)
        assert nonce is not None and _check_pow(challenge, nonce, difficulty)
    assert ptskit.solve_pow("", 2) is None
    cancel = Event()
    cancel.set()
    assert ptskit.solve_pow("chal", 4, cancel=cancel) is None


# ---- 注册与域名匹配 ----

def test_resolve_device_cookie_prefers_new_domain_over_old_ptskit(monkeypatch):
    queried = []

    def fake_cc(url):
        queried.append(url)
        if "stageabove.top" in url:
            return SimpleNamespace(credential=Credential("cookiecloud", "stageabove_device=from_cc"))
        return SimpleNamespace(credential=Credential("cookiecloud", "c_secure_pass=old"))

    import autoptcheckin.core.credentials as creds
    monkeypatch.setattr(creds, "cookiecloud_candidate", fake_cc)
    found = ptskit.resolve_device_cookie(
        "ptskit", {"url": "https://www.ptskit.org/", "cookie": "c_secure_pass=old"},
        get_data=lambda _: {}, url="https://www.stageabove.top/",
    )
    assert found == "stageabove_device=from_cc"
    assert queried == ["https://www.stageabove.top/"]


def test_registry_discovers_stageabove_module_and_no_generic_duplicate():
    declarations = json.loads(
        (Path(__file__).parents[3] / "plugins.v3" / "autoptcheckin" / "sites" / "native" / "generic_sites.json").read_text(encoding="utf-8")
    )
    assert [row for row in declarations if row.get("id") == "ptskit"] == []
    cls = get_native_module("ptskit")
    assert isinstance(cls, StageAbove)
    assert cls.id == "ptskit"
    assert cls.match("https://www.stageabove.top/")
    assert cls.match("https://stageabove.top/checkin")
    assert cls.match("https://www.ptskit.org/")
    assert cls.match("https://ptskit.org/attendance.php")
    assert not cls.match("https://notstageabove.top/")
    assert not cls.match("https://ptsbao.club/")
    assert site_id_for_domain("www.stageabove.top") == "ptskit"
    assert site_id_for_domain("ptskit.org") == "ptskit"


# ---- API Token 主通道 ----

def test_api_skipped_without_key():
    res = ptskit.run_ptskit_api(StageAbove(), {}, config={})
    assert res.status == SignStatus.SKIPPED


def test_api_pow_checkin_success_sends_only_device_cookie():
    req, calls = make_request([
        ok_env(status_data(pow_enabled=True, pow_difficulty=2)),
        ok_env({"pow_id": "p1", "challenge": "abc", "difficulty": 2}),
        ok_env({"date": "2026-12-19", "reward": 10}),
        ok_env(status_data(checked_today=True)),
    ])
    res = ptskit.run_ptskit_api(
        StageAbove(),
        {"url": "https://www.ptskit.org/", "cookie": "stageabove_token=old; stageabove_device=dev_ok"},
        config={"ptskit_apikey": "sta_test"},
        request=req,
    )
    assert res.status == SignStatus.SUCCESS
    assert res.reward is not None and res.reward.reported == "10"
    assert calls[0]["url"] == "https://www.stageabove.top/api/checkin"
    assert calls[0]["headers"]["Authorization"] == "Bearer sta_test"
    assert calls[0]["headers"]["Cookie"] == "stageabove_device=dev_ok"
    assert "stageabove_token" not in calls[0]["headers"]["Cookie"]
    assert calls[2]["method"] == "POST"
    assert calls[2]["payload"]["pow_id"] == "p1"
    assert _check_pow("abc", calls[2]["payload"]["pow_nonce"], 2)


def test_api_missing_device_cookie_returns_auth_failed_when_unchecked():
    req, calls = make_request([ok_env(status_data(checked_today=False))])
    res = ptskit.run_ptskit_api(StageAbove(), {}, config={"ptskit_apikey": "sta_test"}, request=req)
    assert res.status == SignStatus.AUTH_FAILED
    assert "stageabove_device" in res.message
    assert len(calls) == 1  # 未发 POST


def test_api_already_checked_today_without_device_cookie():
    req, calls = make_request([ok_env(status_data(checked_today=True))])
    res = ptskit.run_ptskit_api(StageAbove(), {}, config={"ptskit_apikey": "sta_test"}, request=req)
    assert res.status == SignStatus.ALREADY
    assert len(calls) == 1


def test_api_disabled_returns_maintenance():
    req, _ = make_request([ok_env(status_data(enabled=False))])
    res = ptskit.run_ptskit_api(StageAbove(), {}, config={"ptskit_apikey": "sta_test"}, request=req)
    assert res.status == SignStatus.MAINTENANCE


def test_api_read_only_never_posts():
    req, calls = make_request([ok_env(status_data(checked_today=False))])
    res = ptskit.run_ptskit_api(StageAbove(), {}, config={"ptskit_apikey": "sta_test"}, read_only=True, request=req)
    assert res.status == SignStatus.UNCONFIRMED
    assert [c["method"] for c in calls] == ["GET"]


def test_api_409_already_and_410_retry_once():
    req409, _ = make_request([
        ok_env(status_data(pow_enabled=False)),
        err_env(409, "今日已签到"),
    ])
    res409 = ptskit.run_ptskit_api(
        StageAbove(), {"cookie": "stageabove_device=dev"}, config={"ptskit_apikey": "sta_test"}, request=req409,
    )
    assert res409.status == SignStatus.ALREADY

    req410, calls410 = make_request([
        ok_env(status_data(pow_enabled=True, pow_difficulty=1)),
        ok_env({"pow_id": "p1", "challenge": "c1", "difficulty": 1}),
        err_env(410, "pow expired"),
        ok_env({"pow_id": "p2", "challenge": "c2", "difficulty": 1}),
        ok_env({"date": "2026-12-19", "reward": 12}),
        ok_env(status_data(checked_today=True)),
    ])
    res410 = ptskit.run_ptskit_api(
        StageAbove(), {"cookie": "stageabove_device=dev"}, config={"ptskit_apikey": "sta_test"}, request=req410,
    )
    assert res410.status == SignStatus.SUCCESS
    assert calls410[4]["payload"]["pow_id"] == "p2"


def test_api_403_missing_device_and_401_and_429_and_unconfirmed_reread():
    req403, _ = make_request([
        ok_env(status_data(pow_enabled=False)),
        err_env(403, "设备凭证缺失，请退出后重新登录再做签到"),
    ])
    res403 = ptskit.run_ptskit_api(
        StageAbove(), {"cookie": "stageabove_device=bad"}, config={"ptskit_apikey": "sta_test"}, request=req403,
    )
    assert res403.status == SignStatus.AUTH_FAILED
    assert "stageabove_device" in res403.message

    req401, _ = make_request([err_env(401, "未授权")])
    assert ptskit.run_ptskit_api(StageAbove(), {}, config={"ptskit_apikey": "sta_test"}, request=req401).status == SignStatus.AUTH_FAILED

    req429, _ = make_request([err_env(429, "too many")])
    assert ptskit.run_ptskit_api(StageAbove(), {}, config={"ptskit_apikey": "sta_test"}, request=req429).status == SignStatus.PROTOCOL_PENDING

    req_bad_reread, _ = make_request([
        ok_env(status_data(pow_enabled=False)),
        ok_env({"date": "2026-12-19", "reward": 10}),
        ok_env(status_data(checked_today=False)),
    ])
    assert ptskit.run_ptskit_api(
        StageAbove(), {"cookie": "stageabove_device=dev"}, config={"ptskit_apikey": "sta_test"}, request=req_bad_reread,
    ).status == SignStatus.UNCONFIRMED


def test_api_captcha_branch_decodes_base64_and_uses_ocr():
    raw_img = b"fake-png-bytes"
    b64 = "data:image/png;base64," + base64.b64encode(raw_img).decode("ascii")
    seen = {}

    def ocr(*, image_bytes, min_len, max_len, engine):
        seen["bytes"] = image_bytes
        return "ABCD"

    req, calls = make_request([
        ok_env(status_data(pow_enabled=False, captcha_enabled=True)),
        ok_env({"captcha_id": "cap1", "image": b64, "expires_in": 300}),
        ok_env({"date": "2026-12-19", "reward": 10}),
        ok_env(status_data(checked_today=True)),
    ])
    res = ptskit.run_ptskit_api(
        StageAbove(), {"cookie": "stageabove_device=dev"},
        config={"ptskit_apikey": "sta_test"}, request=req, ocr=ocr,
    )
    assert res.status == SignStatus.SUCCESS
    assert seen["bytes"] == raw_img
    assert calls[2]["payload"] == {"captcha_id": "cap1", "captcha_answer": "ABCD"}


# ---- API 登录探活 & Cookie 回退 ----

def test_verify_ptskit_login_with_and_without_device():
    req, _ = make_request([ok_env({"user": {"username": "tester"}})])
    ok = ptskit.verify_ptskit_login(
        StageAbove(), {"cookie": "stageabove_device=dev"},
        config={"ptskit_apikey": "sta_test"}, request=req,
    )
    assert ok.status == LoginStatus.LOGIN_OK
    assert "就绪" in ok.message

    req2, _ = make_request([ok_env({"user": {"username": "tester"}})])
    warn = ptskit.verify_ptskit_login(StageAbove(), {}, config={"ptskit_apikey": "sta_test"}, request=req2)
    assert warn.status == LoginStatus.LOGIN_OK
    assert "stageabove_device" in warn.message

    req3, _ = make_request([err_env(401, "invalid")])
    bad = ptskit.verify_ptskit_login(StageAbove(), {}, config={"ptskit_apikey": "sta_test"}, request=req3)
    assert bad.status == LoginStatus.AUTH_FAILED


def test_cookie_fallback_signin_and_login():
    http, calls = make_http([
        ok_env({"token": "jwt_123"}),
        ok_env(status_data(pow_enabled=True, pow_difficulty=1)),
        ok_env({"pow_id": "p9", "challenge": "cc", "difficulty": 1}),
        ok_env({"date": "2026-12-19", "reward": 10}),
        ok_env(status_data(checked_today=True)),
    ])
    ctx = SignContext("ptskit", Credential("stored_cookie", "stageabove_device=d;stageabove_token=t"), http, cancel=Event())
    res = StageAbove().signin(ctx)
    assert res.status == SignStatus.SUCCESS
    assert calls[0]["url"].endswith("/session/token")
    assert calls[1]["headers"]["Authorization"] == "Bearer jwt_123"

    login_http, lcalls = make_http([
        ok_env({"token": "jwt_456"}),
        ok_env({"user": {"username": "alice"}}),
    ])
    lres = ptskit.verify_ptskit_cookie_login(StageAbove(), login_http)
    assert lres.status == LoginStatus.LOGIN_OK
    assert "alice" in lres.message
    assert lcalls[1]["url"].endswith("/api/auth/me")

    expired_http, _ = make_http([err_env(401, "请先登录")])
    eres = ptskit.verify_ptskit_cookie_login(StageAbove(), expired_http)
    assert eres.status == LoginStatus.AUTH_FAILED


# ---- run_native / run_native_login 分流 ----

def test_run_native_dispatches_ptskit_api_when_key_present(monkeypatch):
    seen = {}

    def fake_api(site, info, **kwargs):
        seen["called"] = True
        seen["apikey"] = kwargs["config"].get("ptskit_apikey")
        return ptskit.SignResult(SignStatus.SUCCESS, "ok")

    monkeypatch.setattr(ptskit, "run_ptskit_api", fake_api)
    runner = SignRunner()
    res = native.run_native(runner, StageAbove(), {"url": "https://www.stageabove.top/"}, config={"ptskit_apikey": "sta_1"})
    assert seen == {"called": True, "apikey": "sta_1"}
    assert res.status == SignStatus.SUCCESS
    assert res.metadata["transport"] == "api"


def test_run_native_login_dispatches_ptskit_api_when_key_present(monkeypatch):
    seen = {}

    def fake_login(site, info, **kwargs):
        seen["called"] = True
        return ptskit.LoginResult(LoginStatus.LOGIN_OK, "ok")

    monkeypatch.setattr(ptskit, "verify_ptskit_login", fake_login)
    runner = SignRunner()
    res = native.run_native_login(runner, StageAbove(), {"url": "https://www.stageabove.top/"}, config={"ptskit_apikey": "sta_1"})
    assert seen["called"] is True
    assert res.status == LoginStatus.LOGIN_OK
    assert res.metadata["transport"] == "api"
