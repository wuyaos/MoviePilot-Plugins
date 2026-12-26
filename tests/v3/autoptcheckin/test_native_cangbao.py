"""藏宝阁新版 JSON API 回归：全部合成 JSON，禁止真实外网。"""
import json
import sys
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[3] / "plugins.v3"))
from autoptcheckin.core.credentials import Credential
from autoptcheckin.core.models import LoginPage, LoginStatus, SignStatus
from autoptcheckin.core.sitemodel import SignContext
from autoptcheckin.sites.native import cangbao as cangbao_module
from autoptcheckin.sites.native.cangbao import Cangbao

BASE = "https://cangbao.ge/"
ME = BASE + "api/me"
CHECKIN = BASE + "api/checkin"


def me_body(*, ok=True, checked=None, streak=None, error=None):
    if not ok:
        return json.dumps({"ok": False, "error": error or "err"})
    user = {}
    if checked is not None:
        user["checked_in_today"] = checked
    if streak is not None:
        user["checkin_streak"] = streak
    return json.dumps({"ok": True, "data": {"user": user, "settings_public": {}, "stats": {}}})


def checkin_body(*, ok=True, bonus=None):
    if not ok:
        return json.dumps({"ok": False, "error": "err"})
    data = {}
    if bonus is not None:
        data["bonus"] = bonus
    return json.dumps({"ok": True, "data": data})


class Http:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(("get", url))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def post(self, url, *, data=None, json=None, headers=None, referer=None, allow_redirects=None):
        self.calls.append(("post", url, json))
        assert allow_redirects is False  # 307/308 不得自动重放签到 POST
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def ctx(http, cancel=None):
    return SignContext("cangbao", Credential("managed_site", "fixture"), http,
                       cancel=cancel or Event())


def page(body, status=200, url=ME):
    return LoginPage(body, url, status_code=status)


def calls_of(http):
    return [(method, url) for method, url, *_ in http.calls]


def test_registry_replaces_generic_declaration():
    from autoptcheckin.core import registry
    sites = registry.discover_sites()["sites"]
    entry = [item for item in sites if item["id"] == "cangbao"]
    assert len(entry) == 1 and entry[0]["native"] is True
    assert entry[0]["name"] == "藏宝阁"
    assert not hasattr(cangbao_module, "Generic_Cangbao")


def test_already_before_submit():
    http = Http([page(me_body(checked=True, streak=5))])
    result = Cangbao().signin(ctx(http))
    assert result.status is SignStatus.ALREADY
    assert result.message == "今日已签到（连签 5 天）"
    assert calls_of(http) == [("get", ME)]


def test_success_confirmed_by_reread_with_reward_and_streak():
    http = Http([page(me_body(checked=False, streak=4)),
                 page(checkin_body(bonus=100), url=CHECKIN),
                 page(me_body(checked=True, streak=5))])
    result = Cangbao().signin(ctx(http))
    assert result.status is SignStatus.SUCCESS
    assert result.message == "签到成功（+100 魔力，连签 5 天）"
    assert calls_of(http) == [("get", ME), ("post", CHECKIN), ("get", ME)]


def test_success_without_receipt_fields():
    http = Http([page(me_body(checked=False)),
                 page(checkin_body(), url=CHECKIN),
                 page(me_body(checked=True))])
    result = Cangbao().signin(ctx(http))
    assert result.status is SignStatus.SUCCESS and result.message == "签到成功"


@pytest.mark.parametrize("post_resp", [
    page("<html>blocked</html>", url=CHECKIN),
    page(checkin_body(ok=False), url=CHECKIN),
    page(checkin_body(), status=500, url=CHECKIN),
    RuntimeError("timeout"),
])
def test_post_failure_but_reread_confirms_without_replay(post_resp):
    http = Http([page(me_body(checked=False)), post_resp, page(me_body(checked=True))])
    result = Cangbao().signin(ctx(http))
    assert result.status is SignStatus.SUCCESS
    assert calls_of(http) == [("get", ME), ("post", CHECKIN), ("get", ME)]


@pytest.mark.parametrize("after", [
    page("<html>boom</html>"),
    page(me_body(checked=False)),
    page(me_body(ok=False)),
])
def test_submitted_without_reread_proof_is_unconfirmed(after):
    http = Http([page(me_body(checked=False)), page(checkin_body(bonus=80), url=CHECKIN), after])
    result = Cangbao().signin(ctx(http))
    assert result.status is SignStatus.UNCONFIRMED
    assert calls_of(http) == [("get", ME), ("post", CHECKIN), ("get", ME)]


def test_reread_401_is_auth_failed():
    http = Http([page(me_body(ok=False, error="未登录"), status=401)])
    result = Cangbao().signin(ctx(http))
    assert result.status is SignStatus.AUTH_FAILED
    assert calls_of(http) == [("get", ME)]


def test_reread_non_json_is_network_error():
    http = Http([page("<html>login</html>")])
    result = Cangbao().signin(ctx(http))
    assert result.status is SignStatus.NETWORK_ERROR


def test_reread_ok_false_is_unconfirmed():
    http = Http([page(me_body(ok=False))])
    result = Cangbao().signin(ctx(http))
    assert result.status is SignStatus.UNCONFIRMED


def test_cancel_before_submit_does_not_post():
    cancel = Event()

    class CancelAfterGet(Http):
        def get(self, url, **kwargs):
            res = super().get(url, **kwargs)
            cancel.set()
            return res

    http = CancelAfterGet([page(me_body(checked=False))])
    result = Cangbao().signin(ctx(http, cancel=cancel))
    assert result.status is SignStatus.CANCELLED
    assert calls_of(http) == [("get", ME)]


def test_verify_login_ok():
    http = Http([page(me_body(checked=True, streak=7))])
    result = Cangbao().verify_login(http)
    assert result.status is LoginStatus.LOGIN_OK
    assert result.message == "已登录（连签 7 天）"
    assert calls_of(http) == [("get", ME)]


def test_verify_login_401_auth_failed():
    http = Http([page(me_body(ok=False, error="未登录"), status=401)])
    result = Cangbao().verify_login(http)
    assert result.status is LoginStatus.AUTH_FAILED


@pytest.mark.parametrize("resp", [
    page("<html>splash</html>", status=200),
    page("", status=502),
    page(me_body(ok=False), status=200),
    RuntimeError("conn reset"),
])
def test_verify_login_unconfirmed_cases(resp):
    http = Http([resp])
    result = Cangbao().verify_login(http)
    assert result.status is LoginStatus.UNCONFIRMED


def test_read_status_variants():
    assert Cangbao().read_status(ctx(Http([page(me_body(checked=True, streak=2))]))).status is SignStatus.ALREADY
    assert Cangbao().read_status(ctx(Http([page(me_body(checked=False))]))).status is SignStatus.UNCONFIRMED
    assert Cangbao().read_status(ctx(Http([page(me_body(ok=False), status=401)]))).status is SignStatus.AUTH_FAILED


def test_run_native_login_dispatches_to_verify_login(monkeypatch):
    from contextlib import contextmanager
    from autoptcheckin.core import native as native_mod

    called = []

    class FakeLocks:
        @contextmanager
        def acquire(self, _key):
            yield True

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def get(self, url, **kwargs):
            called.append(url)
            return page(me_body(checked=False, streak=1))

        def close(self):
            pass

    monkeypatch.setattr(native_mod, "NativeHttpClient", FakeClient)
    monkeypatch.setattr(native_mod, "native_cloak_client", lambda site, client, info, cfg: client)
    runner = SimpleNamespace(locks=FakeLocks(), stop=Event(), history=None,
                             get_data=lambda *a: None, save_data=lambda *a: None)
    result = native_mod.run_native_login(
        runner, Cangbao(), {"url": BASE, "cookie": "fixture=1"}, trigger="manual")
    assert result.status is LoginStatus.LOGIN_OK
    assert called == [ME]

def _profile_resp(*, ok=True, checked=None, streak=None, status=200):
    data = {}
    if checked is not None:
        data["checked_in_today"] = checked
    if streak is not None:
        data["checkin_streak"] = streak
    body = json.dumps({"ok": ok, "data": data} if ok else {"ok": False, "error": "err"})
    return SimpleNamespace(status_code=status, text=body)


def test_api_token_already_before_submit():
    from autoptcheckin.integrations.cangbao import run_cangbao_api
    calls = []

    def req(method, url, *, headers, payload, proxy=False):
        calls.append((method, url, headers.get("Authorization")))
        return _profile_resp(checked=True, streak=4)

    res = run_cangbao_api(Cangbao(), {"cangbao_apikey": "cbg_fixture"}, request=req)
    assert res.status is SignStatus.ALREADY
    assert "连签 4 天" in res.message
    assert calls == [("GET", BASE + "api/v1/profile", "Bearer cbg_fixture")]


def test_api_token_success_confirmed_by_reread():
    from autoptcheckin.integrations.cangbao import run_cangbao_api
    resps = [
        _profile_resp(checked=False, streak=3),
        SimpleNamespace(status_code=200, text=checkin_body(bonus=60)),
        _profile_resp(checked=True, streak=4),
    ]
    calls = []

    def req(method, url, *, headers, payload, proxy=False):
        calls.append((method, url))
        return resps.pop(0)

    res = run_cangbao_api(Cangbao(), {}, config={"cangbao_apikey": "cbg_fixture"}, request=req)
    assert res.status is SignStatus.SUCCESS
    assert res.message == "签到成功（API）（+60 魔力，连签 4 天）"
    assert calls == [("GET", BASE + "api/v1/profile"),
                     ("POST", BASE + "api/checkin"),
                     ("GET", BASE + "api/v1/profile")]


def test_api_token_auth_failed_and_verify_login():
    from autoptcheckin.integrations.cangbao import run_cangbao_api, verify_cangbao_login

    def req_401(method, url, *, headers, payload, proxy=False):
        return _profile_resp(ok=False, status=401)

    def req_ok(method, url, *, headers, payload, proxy=False):
        return _profile_resp(checked=False, streak=2)

    assert run_cangbao_api(Cangbao(), {}, config={"cangbao_apikey": "cbg_bad"}, request=req_401).status is SignStatus.AUTH_FAILED
    assert verify_cangbao_login(Cangbao(), {}, config={"cangbao_apikey": "cbg_bad"}, request=req_401).status is LoginStatus.AUTH_FAILED
    ok = verify_cangbao_login(Cangbao(), {}, config={"cangbao_apikey": "cbg_ok"}, request=req_ok)
    assert ok.status is LoginStatus.LOGIN_OK and "连签 2 天" in ok.message
