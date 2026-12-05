"""history 每站×当日聚合口径（4.3.27）。

读取端聚合：每站×本地日只出一条——当日有 sign 记录取最新 sign，否则才用最新
login；写入端保持全量审计行不变。today_counts 同口径（每站当日最新 sign 一条），
重试场景（上午 failed 下午 success）不再虚高计数。
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[3] / 'plugins.v3'))

from autoptcheckin.core.history import HistoryStore
from autoptcheckin.core.models import SignResult, SignStatus


def _store(now=None):
    now = now or datetime(2026, 11, 23, 18, tzinfo=timezone.utc)
    data = {}
    return HistoryStore(data.get, lambda key, value: data.update({key: value}),
                        clock=lambda: now)


def _append(store, site, status, minutes_ago, action='sign', offset_days=0):
    base = store._clock()
    time = base - timedelta(days=offset_days, minutes=minutes_ago)
    return store.append({'time': time.isoformat(), 'site': site,
                         'status': status, 'action': action})


def test_aggregates_per_site_day_sign_priority():
    store = _store()
    # 同站同日三轮：08:00 failed → 12:00 success → 17:00 already；另有一条 login
    _append(store, 'tangpt', 'failed', 600)
    _append(store, 'tangpt', 'success', 300)
    _append(store, 'tangpt', 'already', 60)
    _append(store, 'tangpt', 'login_ok', 50, action='login')
    page = store.list()
    assert page['total'] == 1
    item = page['items'][0]
    assert item['site'] == 'tangpt' and item['action'] == 'sign'
    assert item['status'] == 'signed'  # 最新 sign（already）优先，login 不顶掉
    # 审计行未丢：SQLite/内存源仍是 4 条（通过再追加跨日记录间接验证口径）
    _append(store, 'tangpt', 'failed', 30, offset_days=1)
    assert store.list()['total'] == 2  # 昨天 1 条 + 今天 1 条


def test_login_shown_only_without_sign_that_day():
    store = _store()
    _append(store, 'hdwing', 'login_ok', 90, action='login')  # 只跑过登录
    _append(store, 'hdwing', 'failed', 120, action='login')
    page = store.list()
    assert page['total'] == 1
    assert page['items'][0]['action'] == 'login'
    assert page['items'][0]['status'] == 'login_ok'  # 取最新一条 login


def test_pagination_total_uses_aggregated_count():
    store = _store()
    for i, site in enumerate(('a', 'b', 'c')):
        _append(store, site, 'failed', 100 - i)
        _append(store, site, 'success', 50 - i)  # 每站两轮 → 聚合后各 1 条
    page1 = store.list(page=1, size=2)
    assert page1['total'] == 3
    assert len(page1['items']) == 2
    assert [item['site'] for item in store.list(page=2, size=2)['items']] == ['a']  # time DESC：最新 c/b 在第 1 页


def test_today_counts_counts_latest_sign_once():
    store = _store()
    _append(store, 'x', 'failed', 480)
    _append(store, 'x', 'success', 30)   # 重试成功 → 只算 1 个 signed
    _append(store, 'y', 'unconfirmed', 20)
    _append(store, 'z', 'failed', 10, action='login')  # login 不进签到三卡
    _append(store, 'w', 'signed', 900, offset_days=1)  # 昨天不算
    assert store.today_counts() == dict(signed=1, failed=0, pending=1)


def test_local_backend_same_aggregation():
    store = _store()
    store._get_data = store._save_data = None  # 退化为纯内存后端（同无 db_path 路径）
    _append(store, 'a', 'failed', 60)
    _append(store, 'a', 'success', 10)
    page = store.list()
    assert page['total'] == 1 and page['items'][0]['status'] == 'signed'
