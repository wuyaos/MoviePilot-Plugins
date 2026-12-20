"""Batch 1 审核优化与 v4.3.32 站点迁移回归测试。"""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parents[3] / "plugins.v3"))

from autoptcheckin import AutoPtCheckin
from autoptcheckin.core import cloak, history, native, registry
from autoptcheckin.core.models import LoginPage, SignResult, SignStatus
from autoptcheckin.integrations import ptskit
from autoptcheckin.sites.native.hdwing import Hdwing
from autoptcheckin.sites.native.ptskit import StageAbove


def test_hdchina_alias_migrates_config_and_routes_to_hdwing():
    cfg = {
        "enabled_sites": ["hdsky", "hdchina", "hdwing"],
        "sign_sites": ["hdchina"],
        "login_sites": ["hdchina"],
        "paused_sites": ["hdchina"],
        "site_proxy": {"hdchina": True},
        "site_emulate": {"hdchina": True, "hdwing": False},
    }
    AutoPtCheckin._normalize_site_keys(cfg)
    assert cfg["enabled_sites"] == ["hdsky", "hdwing"]
    assert cfg["sign_sites"] == ["hdwing"]
    assert cfg["login_sites"] == ["hdwing"]
    assert cfg["paused_sites"] == ["hdwing"]
    assert cfg["site_proxy"] == {"hdwing": True}
    # 若新旧键同时存在，以新键 hdwing 为准
    assert cfg["site_emulate"] == {"hdwing": False}
    assert registry.site_id_for_domain("hdchina") == "hdwing"
    assert registry.site_id_for_domain("https://hdchina.org/") == "hdwing"
    assert registry.site_id_for_domain("https://hdwing.org/") == "hdwing"
    assert isinstance(registry.get_native_module("hdchina"), Hdwing)


def test_pt_ying_us_matches_new_and_legacy_domains():
    assert registry.site_id_for_domain("https://pt.yinghuapt.top/") == "pt_ying_us"
    assert registry.site_id_for_domain("https://pt.ying.us.kg/") == "pt_ying_us"
    mod = registry.get_native_module("pt_ying_us")
    assert mod.url == "https://pt.yinghuapt.top/"


def test_four_state_site_contract_from_registry(monkeypatch):
    monkeypatch.setattr(registry, "managed_sites", lambda: [
        {"url": "https://pthome.net/", "name": "铂金家", "icon": "", "proxy": False, "render": False},
        {"url": "https://xingtan.one/", "name": "杏坛", "icon": "", "proxy": False, "render": False},
    ])
    reg = registry.get_registry([
        {"id": "custom-1", "name": "自建站", "url": "https://custom.invalid/"},
    ])
    by_id = {s["id"]: s for s in reg["sites"]}

    # 1) 已关闭站：momentpt 不可选且 site_status == closed
    assert by_id["momentpt"]["site_closed"] is True
    assert by_id["momentpt"]["site_status"] == "closed"
    assert by_id["momentpt"]["selectable"] is False
    assert "关闭" in by_id["momentpt"]["notice"]

    # 2) 域名异常站：pthome/xingtan 不禁用、保持可选、携带 notice
    for sid in ("pthome", "xingtan"):
        assert by_id[sid]["site_closed"] is False
        assert by_id[sid]["signin_capable"] is True
        assert by_id[sid]["login_capable"] is True
        assert by_id[sid]["site_status"] == "ready"
        assert by_id[sid]["selectable"] is True
        assert by_id[sid]["notice"]

    # 3) 独立凭据站（无需 MP）：rousi/mteam/piggo/hdarea 等可选
    for sid in ("rousi", "sunnypt", "mteam", "piggo", "yzyy", "ourbits", "hdarea"):
        assert by_id[sid]["standalone_capable"] is True
        assert by_id[sid]["site_status"] == "ready"
        assert by_id[sid]["selectable"] is True

    # 4) 未配 MP 的普通 Cookie 站：nexushd 归 unconfigured 且不可选
    assert by_id["nexushd"]["mp_configured"] is False
    assert by_id["nexushd"]["standalone_capable"] is False
    assert by_id["nexushd"]["site_status"] == "unconfigured"
    assert by_id["nexushd"]["selectable"] is False

    # 5) 自定义站：ready 且可选
    assert by_id["custom-1"]["site_status"] == "ready"
    assert by_id["custom-1"]["selectable"] is True


def test_ptskit_explicit_proxy_false_overrides_mp_proxy(monkeypatch):
    seen = []

    def fake_default(method, url, *, headers, payload, proxy=False):
        seen.append(proxy)
        return SimpleNamespace(status_code=200, text='{"code":0,"data":{"enabled":true,"checked_today":true},"message":"ok"}')

    monkeypatch.setattr(ptskit, "_default_request", fake_default)
    res = ptskit.run_ptskit_api(
        StageAbove(), {"proxy": True}, config={"ptskit_apikey": "sta_x"}, proxy=False,
    )
    assert res.status == SignStatus.ALREADY
    assert seen == [False]

    seen.clear()
    monkeypatch.setattr(ptskit, "_default_request", lambda method, url, *, headers, payload, proxy=False: (
        seen.append(proxy) or SimpleNamespace(status_code=200, text='{"code":0,"data":{"user":{"username":"u"}},"message":"ok"}')
    ))
    lres = ptskit.verify_ptskit_login(
        StageAbove(), {"proxy": True}, config={"ptskit_apikey": "sta_x"}, proxy=False,
    )
    assert lres.status.value == "login_ok"
    assert seen == [False]


def test_execute_all_round_runs_rollover_before_recompute():
    order = []
    plugin = AutoPtCheckin()
    plugin._config = {}
    plugin._track_store = lambda: SimpleNamespace(rollover=lambda: order.append("rollover"))
    plugin._recompute_track_states = lambda: order.append("recompute")
    plugin._due_for = lambda action: []
    plugin._notify_round = lambda trigger: None
    plugin._execute_all_round("manual")
    assert order == ["rollover", "recompute"]


def test_history_normalize_preserves_metadata_reason():
    store = history.HistoryStore()
    res = SignResult(SignStatus.FAILED, "err", site_id="mteam", metadata={"reason": "auth_failed"})
    rec = store._normalize(res)
    assert rec["status"] == "failed"
    assert rec["reason"] == "auth_failed"


def test_click_turnstile_checkbox_exists_and_handles_missing_frames():
    assert callable(cloak._click_turnstile_checkbox)
    page = SimpleNamespace(frames=[])
    assert cloak._click_turnstile_checkbox(page) is False

def test_registry_ready_via_custom_host_cookiecloud_and_stored_cookie(monkeypatch):
    """同域自定义站点(digitalcore)、CookieCloud(darkland)、统一Cookie表(lpbits)均视为 ready 可选。"""
    from autoptcheckin.core import registry

    monkeypatch.setattr(registry, "managed_sites", lambda: [])
    # 模拟 CookieCloud 中已有 darkland.top 有效 Cookie
    fake_groups = {
        "darkland.top": [
            {"domain": ".darkland.top", "name": "session_id", "value": "abc123"},
        ]
    }
    monkeypatch.setattr(registry, "cookiecloud_groups_cached", lambda: fake_groups)

    reg = registry.get_registry(
        custom_sites_data=[
            {"id": "custom-dc", "name": "digitalcore", "url": "https://digitalcore.club/"},
        ],
        stored_cookie_ids={"lpbits"},
    )
    by_id = {s["id"]: s for s in reg["sites"]}

    # 1) DigitalCore: 同域自定义站点折叠后标记 custom_configured -> ready
    assert by_id["digitalcore"]["custom_configured"] is True
    assert by_id["digitalcore"]["site_status"] == "ready"
    assert by_id["digitalcore"]["selectable"] is True
    assert "custom-dc" not in by_id

    # 2) DarkLand: CookieCloud 有有效 Cookie -> ready
    assert by_id["darkland"]["cookiecloud_configured"] is True
    assert by_id["darkland"]["site_status"] == "ready"
    assert by_id["darkland"]["selectable"] is True

    # 3) LP-Bits: 统一 Cookie 表已有 Cookie -> ready
    assert by_id["lpbits"]["stored_cookie_configured"] is True
    assert by_id["lpbits"]["site_status"] == "ready"
    assert by_id["lpbits"]["selectable"] is True

    # 4) NexusHD: 四类来源均无 -> 仍为 unconfigured 且不可选
    assert by_id["nexushd"]["site_status"] == "unconfigured"
    assert by_id["nexushd"]["selectable"] is False
