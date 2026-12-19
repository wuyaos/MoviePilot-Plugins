import copy
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from core.executor import FarmExecutor
from core.models import RunReport
from core.reporting import format_notification
from sites.skit import SkitApiError, SkitConfig, mask_token


SAMPLE_CROPS = [
    {"id": "bokchoy", "name": "小白菜", "icon": "🥬", "color": "#8BC34A", "level": 1, "seed_cost": 5, "sell_price": 2.5, "yield": 4, "grow_seconds": 60, "exp": 3},
    {"id": "carrot", "name": "胡萝卜", "icon": "🥕", "color": "#F08A3C", "level": 1, "seed_cost": 12, "sell_price": 4, "yield": 6, "grow_seconds": 300, "exp": 8},
    {"id": "corn", "name": "玉米", "icon": "🌽", "color": "#E8B63A", "level": 3, "seed_cost": 40, "sell_price": 7, "yield": 10, "grow_seconds": 1800, "exp": 30},
    {"id": "grape", "name": "葡萄", "icon": "🍇", "color": "#7E57C2", "level": 10, "seed_cost": 220, "sell_price": 17, "yield": 22, "grow_seconds": 14400, "exp": 210},
    {"id": "cherry", "name": "樱桃", "icon": "🍒", "color": "#C93A5B", "level": 16, "seed_cost": 520, "sell_price": 30, "yield": 33, "grow_seconds": 32400, "exp": 520},
]


def _make_farm_data(
    balance=16.1,
    level=1,
    enabled=True,
    plots=None,
    inventory=None,
    server_time="2026-12-19T22:26:54.470806115+08:00",
):
    if plots is None:
        plots = [
            {
                "id": 1705 + i,
                "position": i,
                "status": "empty" if i < 6 else "locked",
                "required_level": 1 if i < 6 else 2,
                "crop_id": "",
                "crop_name": "",
                "icon": "",
                "color": "",
                "planted_at": None,
                "mature_at": None,
                "progress": 0,
                "remaining_seconds": 0,
                "yield": 0,
                "stolen": 0,
                "stolen_by_me": False,
                "helped_by_me": False,
            }
            for i in range(8)
        ]
    return {
        "enabled": enabled,
        "balance": balance,
        "unlocked_plots": 6,
        "max_plots": 24,
        "server_time": server_time,
        "me": {
            "level": level,
            "max_level": 30,
            "exp": 0,
            "exp_to_next": 80,
            "unlocked_plots": 6,
            "max_plots": 24,
            "next_plot_level": 2,
            "pet_id": "",
            "pet_level": 0,
            "pet_unlocked": False,
            "total_harvest": 0,
            "total_helped": 0,
            "total_stolen": 0,
        },
        "plots": plots,
        "crops": copy.deepcopy(SAMPLE_CROPS),
        "inventory": copy.deepcopy(inventory if inventory is not None else [{"item_id": "bokchoy", "kind": "seed", "quantity": 5}]),
        "collected": [],
        "pets": [],
        "tasks": [],
    }


class FakeResponse:
    def __init__(self, status_code, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class FakeHttpClient:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def get(self, url, cookies, allow_redirects=True, retryable=True, headers=None, check_403_as_auth=True):
        self.calls.append(("GET", url, cookies, None, headers, retryable, check_403_as_auth))
        return self.handler("GET", url, cookies, None, headers)

    def post(self, url, cookies, data=None, json=None, allow_redirects=True, retryable=False, headers=None, check_403_as_auth=True):
        self.calls.append(("POST", url, cookies, json, headers, retryable, check_403_as_auth))
        return self.handler("POST", url, cookies, json, headers)


class DummyLogger:
    def __init__(self):
        self.records = []

    def info(self, msg):
        self.records.append(("info", msg))

    def warning(self, msg):
        self.records.append(("warning", msg))

    def error(self, msg):
        self.records.append(("error", msg))

    def debug(self, msg):
        self.records.append(("debug", msg))


def test_skit_metadata_and_urls():
    config = SkitConfig()

    assert config.site_id == "skit"
    assert config.site_name == "拾刻"
    assert config.domains == ["stageabove.top", "www.stageabove.top"]
    assert config.get_farm_url() == "https://www.stageabove.top/activities/farm"
    assert config.get_api_farm_url() == "https://www.stageabove.top/api/farm"
    assert config.get_session_token_url() == "https://www.stageabove.top/session/token"
    assert config.get_harvest_plot_url() == "https://www.stageabove.top/api/farm/harvest"
    assert config.get_plant_plot_url() == "https://www.stageabove.top/api/farm/plant"
    assert config.get_buy_seed_url() == "https://www.stageabove.top/api/farm/shop/buy"
    assert config.get_sell_produce_url() == "https://www.stageabove.top/api/farm/shop/sell"
    assert config.supports("api_json")
    assert not config.supports("batch_sell")
    assert not config.supports("expiry_sale")


def test_skit_snapshot_and_timestamp_parsing():
    config = SkitConfig()
    plots = [
        {"id": 1, "position": 0, "status": "growing", "required_level": 1, "crop_id": "bokchoy", "crop_name": "小白菜", "mature_at": "2026-12-19T22:20:00.123456789+08:00", "yield": 4},
        {"id": 2, "position": 1, "status": "growing", "required_level": 1, "crop_id": "carrot", "crop_name": "胡萝卜", "mature_at": "2026-12-19T22:30:54.470806115+08:00", "yield": 6},
        {"id": 3, "position": 2, "status": "empty", "required_level": 1, "crop_id": "", "crop_name": "", "yield": 0},
        {"id": 4, "position": 3, "status": "locked", "required_level": 2, "crop_id": "", "crop_name": "", "yield": 0},
    ]
    data = _make_farm_data(
        plots=plots,
        inventory=[
            {"item_id": "bokchoy", "kind": "seed", "quantity": 5},
            {"item_id": "carrot", "kind": "produce", "quantity": 6},
        ],
    )
    snap = config.parse_farm_snapshot(data)

    assert snap["balance"] == 16.1
    assert snap["level"] == 1
    assert snap["market_prices"]["bokchoy"] == 10
    assert snap["market_prices"]["carrot"] == 24
    assert snap["crops"]["bokchoy"]["net_profit"] == 5
    assert snap["seed_counts"] == {"bokchoy": 5}
    assert snap["produce_counts"] == {"carrot": 6}
    assert [p["state"] for p in snap["plots"]] == ["ripe", "growing", "empty", "locked"]
    assert snap["plots"][1]["remaining_seconds"] == 240
    assert snap["warehouse"] == [{
        "name": "胡萝卜",
        "quantity": 6,
        "expire": "永久",
        "expire_raw": "永久",
        "expire_minutes": None,
        "sell_key": "carrot",
        "crop_key": "carrot",
    }]

    lands = config.to_land_states(data)
    assert lands[0].state == "ripe"
    assert lands[0].can_harvest is True
    assert lands[1].state == "growing"
    assert lands[2].state == "empty"
    assert lands[3].state == "locked"


def test_skit_crop_selection_matches_schedule_and_level():
    config = SkitConfig()
    # Lv1, balance 16.1: fits 4h -> picks 胡萝卜 (+12) over 小白菜 (+5)
    pick_lv1 = config.select_best_crop(_make_farm_data(balance=16.1, level=1), max_grow_seconds=14400)
    assert pick_lv1["id"] == "carrot"

    # Lv1, balance 6: can only afford 小白菜
    pick_low_bal = config.select_best_crop(_make_farm_data(balance=6.0, level=1), max_grow_seconds=14400)
    assert pick_low_bal["id"] == "bokchoy"

    # Lv16, 4h window -> picks 葡萄 (14400s, +154), NOT 樱桃 (32400s > 14400s)
    pick_4h = config.select_best_crop(_make_farm_data(balance=1000.0, level=16), max_grow_seconds=14400)
    assert pick_4h["id"] == "grape"

    # Lv16, 10h window -> picks 樱桃 (+470)
    pick_10h = config.select_best_crop(_make_farm_data(balance=1000.0, level=16), max_grow_seconds=36000)
    assert pick_10h["id"] == "cherry"

    # Preferred crop overrides heuristic when valid
    pick_pref = config.select_best_crop(
        _make_farm_data(balance=1000.0, level=16),
        max_grow_seconds=14400,
        preferred_crop_id="corn",
    )
    assert pick_pref["id"] == "corn"


def test_skit_api_envelope_and_helpers():
    assert SkitConfig.parse_api_response({"code": 0, "data": {"ok": True}}) == {"ok": True}
    try:
        SkitConfig.parse_api_response({"code": 400, "message": "土地编号无效"})
        raise AssertionError("expected SkitApiError")
    except SkitApiError as err:
        assert err.code == 400
        assert "土地编号无效" in str(err)

    assert mask_token("sta_1234567890abcd") == "sta_...abcd"
    assert mask_token("short") == "***"
    assert mask_token("") == ""
    config = SkitConfig()
    assert config.parse_market_prices("") == {}
    assert config.get_sell_key("", "crop", 1) is None


def test_executor_skit_api_full_cycle_with_bearer():
    state = _make_farm_data(
        balance=16.1,
        level=1,
        plots=[
            {"id": 1, "position": 0, "status": "growing", "required_level": 1, "crop_id": "bokchoy", "crop_name": "小白菜", "mature_at": "2026-12-19T22:20:00+08:00", "yield": 4},
            {"id": 2, "position": 1, "status": "empty", "required_level": 1, "crop_id": "", "crop_name": "", "yield": 0},
            {"id": 3, "position": 2, "status": "empty", "required_level": 1, "crop_id": "", "crop_name": "", "yield": 0},
            {"id": 4, "position": 3, "status": "locked", "required_level": 2, "crop_id": "", "crop_name": "", "yield": 0},
        ],
        inventory=[{"item_id": "bokchoy", "kind": "seed", "quantity": 1}],
    )

    def handler(method, url, cookies, payload, headers):
        assert headers["Authorization"] == "Bearer sta_test_token_1234"
        assert cookies == {}
        if method == "GET" and url.endswith("/api/farm"):
            return FakeResponse(200, {"code": 0, "data": copy.deepcopy(state)})
        if method == "POST" and url.endswith("/api/farm/harvest"):
            pos = payload["position"]
            state["plots"][pos].update({"status": "empty", "crop_id": "", "crop_name": "", "mature_at": None, "yield": 0})
            state["inventory"].append({"item_id": "bokchoy", "kind": "produce", "quantity": 4})
            return FakeResponse(200, {"code": 0, "data": {"farm": copy.deepcopy(state), "result": {"crop_id": "bokchoy", "quantity": 4, "exp": 3}}})
        if method == "POST" and url.endswith("/api/farm/shop/sell"):
            qty = payload["quantity"]
            state["balance"] = round(state["balance"] + 2.5 * qty, 2)
            state["inventory"] = [it for it in state["inventory"] if it["kind"] != "produce"]
            return FakeResponse(200, {"code": 0, "data": {"farm": copy.deepcopy(state), "result": {"crop_id": "bokchoy", "quantity": qty, "revenue": 2.5 * qty}}})
        if method == "POST" and url.endswith("/api/farm/shop/buy"):
            qty = payload["quantity"]
            cost = 12 * qty
            state["balance"] = round(state["balance"] - cost, 2)
            state["inventory"].append({"item_id": payload["crop_id"], "kind": "seed", "quantity": qty})
            return FakeResponse(200, {"code": 0, "data": {"farm": copy.deepcopy(state), "result": {"crop_id": payload["crop_id"], "quantity": qty, "cost": cost}}})
        if method == "POST" and url.endswith("/api/farm/plant"):
            pos = payload["position"]
            cid = payload["crop_id"]
            for it in state["inventory"]:
                if it["kind"] == "seed" and it["item_id"] == cid:
                    it["quantity"] -= 1
            state["plots"][pos].update({"status": "growing", "crop_id": cid, "crop_name": cid, "mature_at": "2026-12-19T23:00:00+08:00"})
            return FakeResponse(200, {"code": 0, "data": {"farm": copy.deepcopy(state), "result": {"crop_id": cid}}})
        raise AssertionError(f"unexpected call: {method} {url} {payload}")

    client = FakeHttpClient(handler)
    logger = DummyLogger()
    executor = FarmExecutor(client, logger)
    report = executor.run_site(
        "",
        SkitConfig(),
        {"request_interval": 0.0, "auto_harvest": True, "auto_plant": True, "auto_sell": True},
        skit_options={"api_token": "sta_test_token_1234", "max_grow_seconds": 14400},
    )

    assert report.status == "completed"
    # 收获1 + 出售1 + 买种1(胡萝卜×2, 成本24) + 种植3(1小白菜 + 2胡萝卜)
    assert [a.action for a in report.actions] == ["harvest", "sell", "buy_seed", "plant", "plant", "plant"]
    assert report.trades_count == 6
    # +10 (出售4小白菜) - 24 (买2胡萝卜) = -14
    assert report.total_profit == -14
    assert report.bonus == 2.1
    # 所有写请求均禁止自动重试
    post_calls = [c for c in client.calls if c[0] == "POST"]
    assert all(c[5] is False for c in post_calls)
    # 403 不被误判为 AuthError
    assert all(c[6] is False for c in client.calls)
    # 日志不得泄露 token 明文
    assert all("sta_test_token_1234" not in msg for _, msg in logger.records)

    notify = format_notification(RunReport(started_at=1, finished_at=2, site_reports=[report], total_profit=report.total_profit, total_trades=report.trades_count))
    assert "🛒 买种：✅1（胡萝卜×2） 魔力 -24" in notify
    assert "💰 出售：✅1（小白菜×4） 魔力 +10" in notify


def test_executor_skit_403_closed_and_cookie_fallback():
    # 403 -> skipped（不是认证失败）
    client_403 = FakeHttpClient(lambda *a: FakeResponse(403, {"code": 403, "message": "closed"}))
    report_403 = FarmExecutor(client_403, DummyLogger()).run_site(
        "",
        SkitConfig(),
        {"request_interval": 0.0},
        skit_options={"api_token": "sta_tok"},
    )
    assert report_403.status == "skipped"
    assert "未开放" in report_403.message

    # 无 api_token 时回退 Cookie -> GET /session/token
    def fallback_handler(method, url, cookies, payload, headers):
        if url.endswith("/session/token"):
            assert cookies == {"stageabove_token": "sess"}
            return FakeResponse(200, {"code": 0, "data": {"token": "ephemeral_bearer"}})
        if url.endswith("/api/farm"):
            assert headers["Authorization"] == "Bearer ephemeral_bearer"
            return FakeResponse(200, {"code": 0, "data": _make_farm_data()})
        raise AssertionError(url)

    report_dry = FarmExecutor(FakeHttpClient(fallback_handler), DummyLogger()).run_site(
        "stageabove_token=sess",
        SkitConfig(),
        {"request_interval": 0.0, "dry_run": True},
        skit_options={"max_grow_seconds": 14400},
    )
    assert report_dry.status == "skipped"
    assert [a.action for a in report_dry.actions] == ["plant", "buy_seed", "plant"]
    assert report_dry.actions[0].quantity == 5  # 现有 5 颗小白菜
    assert report_dry.actions[1].quantity == 1  # 余 1 空地买 1 颗胡萝卜 (12 <= 16.1)


def test_executor_skit_missing_credentials():
    client = FakeHttpClient(lambda *a: (_ for _ in ()).throw(AssertionError("should not call")))
    report = FarmExecutor(client, DummyLogger()).run_site("", SkitConfig(), {})
    assert report.status == "failed"
    assert "Token" in report.message

if __name__ == "__main__":
    test_skit_metadata_and_urls()
    test_skit_snapshot_and_timestamp_parsing()
    test_skit_crop_selection_matches_schedule_and_level()
    test_skit_api_envelope_and_helpers()
    test_executor_skit_api_full_cycle_with_bearer()
    test_executor_skit_403_closed_and_cookie_fallback()
    test_executor_skit_missing_credentials()
    print("Skit StageAbove API tests passed")
