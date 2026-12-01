"""转移规则 tracker 域名筛选；真实入口，下载器 IO 全部为替身。"""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_transfer_tasks_engine import tr, tt  # noqa: F401


@pytest.mark.parametrize("source_type", ["qbittorrent", "transmission", "rtorrent"])
@pytest.mark.parametrize("include,exclude,urls,expected", [
    ("shadowthein.net", "", ["https://shadowthein.net/key/announce"], True),
    ("SHADOWTHEIN.NET.", "", ["https://SHADOWTHEIN.NET.:443/key/announce"], True),
    ("other.net,shadowthein.net", "", ["udp://shadowthein.net:80/announce"], True),
    ("shadowthein.net", "shadowthein.net", ["https://shadowthein.net/key"], False),
    ("shadowthein.net", "blocked.net", ["https://shadowthein.net/a", "https://blocked.net/b"], False),
    ("shadowthein.net", "", ["https://sub.shadowthein.net/a"], False),
    ("shadowthein.net", "", ["https://shadowthein.net.evil.net/a"], False),
    ("shadowthein.net", "", ["https://shadowthein.net@evil.net/a"], False),
    ("", "blocked.net", ["https://shadowthein.net/a"], True),
    ("", "shadowthein.net", ["https://shadowthein.net/a"], False),
    ("shadowthein.net", "", [], False),
    ("", "blocked.net", [], False),
    ("shadowthein.net", "", ["http://[invalid/a"], False),
    ("shadowthein.net", "", ["https://shadowthein.net/a", "invalid"], True),
    ("", "", [], True),
    ("", "", ["http://[invalid/a"], True),
    ("https://shadowthein.net/private-key/announce", "", ["https://shadowthein.net/a"], False),
])
def test_run_tracker_filter(tr, monkeypatch, source_type, include, exclude, urls, expected):
    source, target = Mock(), Mock()
    # 两个源类型分别走真实 URL 提取逻辑，不依赖站点识别。
    field = "url" if source_type == "qbittorrent" else "announce"
    torrent = dict(hash="accepted", state="pausedUP", trackers=[{field: url, "tier": 0} for url in urls])
    if source_type == "rtorrent":
        torrent.pop("trackers")  # 与现场宿主一致：任务信息没有 tracker 字段。
        source._proxy.d.multicall2.return_value = [["ACCEPTED", [[url] for url in urls]]]
    source.get_completed_torrents.return_value = [torrent]
    target.get_torrents.return_value = ([], None)
    services = {
        "source": SimpleNamespace(name="source", type=source_type, instance=source),
        "target": SimpleNamespace(name="target", type="qbittorrent", instance=target),
    }
    plugin = SimpleNamespace(
        service_info=services.get, _scan_limit=1, get_hash=lambda t, _: t["hash"],
        get_save_path=lambda *a: "/data", get_label=lambda *a: ["已转移"],
        get_category=lambda *a: "seed", get_data=lambda *a: {}, save_data=Mock(),
        convert_save_path=lambda *a: "/data",
    )
    task = dict(name="Tracker", from_downloader="source", to_downloader="target",
                no_paths="", include_category="seed", include_labels="已转移", exclude_labels="",
                include_trackers=include, exclude_trackers=exclude, from_path="", to_path="",
                delete_source=False, delete_duplicate=False)
    monkeypatch.setattr(tr, "_transfer_stopped", lambda *a: False)
    monkeypatch.setattr(tr, "_transfer_delay_status", lambda *a: (False, 0, 0))
    monkeypatch.setattr(tr, "get_torrent_payloads", Mock(return_value={"accepted": b"torrent"}))
    monkeypatch.setattr(tr, "begin_transfer", Mock(return_value=True))
    if not include and not exclude:
        monkeypatch.setattr(tr, "get_tracker_urls", Mock(side_effect=AssertionError("留空不应读取 tracker")))
    totals = dict(success=0, fail=0, skip=0, del_dup=0)

    tr._run_task(plugin, task, "兜底扫描", 0, totals)

    assert totals["success"] == int(expected)
    assert tr.get_torrent_payloads.call_count == int(expected)
    assert target.get_torrents.call_count == int(expected)
    if source_type == "rtorrent" and (include or exclude) and not include.startswith("https://"):
        source._proxy.d.multicall2.assert_called_once_with("", "main", "d.hash=", "t.multicall=,t.url=")
    else:
        source._proxy.d.multicall2.assert_not_called()
    source.delete_torrents.assert_not_called()
    target.delete_torrents.assert_not_called()
    assert "private-key" not in str(tr.logger.mock_calls)


@pytest.mark.parametrize("value,expected", [
    ("", ""), ("ShadowTheIn.Net., other.net\nshadowthein.net", "other.net,shadowthein.net"),
    ("https://shadowthein.net/key/announce", None), ("*.shadowthein.net", None),
    ("shadowthein.net/path", None), ("bad..net", None), (["shadowthein.net"], None),
])
def test_tracker_filter_round_trip(tt, value, expected):
    raw = dict(name="保存", from_downloader="TR", to_downloader="QB",
               include_trackers=value, exclude_trackers="")
    normalized = tt._normalize_task(raw, 0)
    if expected is None:
        assert normalized is None
    else:
        assert normalized["include_trackers"] == expected
        tasks = tt.load_transfer_tasks(SimpleNamespace(_transfer_tasks=json.dumps([normalized])))
        assert tasks[0]["include_trackers"] == expected
        assert tasks[0]["exclude_trackers"] == ""


def test_legacy_task_does_not_enable_tracker_filter(tt):
    task = tt._normalize_task(dict(name="旧规则", from_downloader="TR", to_downloader="QB"), 0)
    assert task["include_trackers"] == task["exclude_trackers"] == ""


def test_post_transfer_does_not_invoke_site_tag(tr, monkeypatch):
    target = Mock()
    target.get_torrents.return_value = ([dict(hash="abc", name="data.mkv", tags="", save_path="/data", trackers=[])], None)
    plugin = SimpleNamespace(_tag_enabled=True, _tag_torrent=Mock())
    monkeypatch.setattr(tr, "_transfer_stopped", lambda *a: False)
    outcome = {}
    assert tr.post_transfer_process(plugin, SimpleNamespace(instance=target, type="qbittorrent"), "abc", 0, outcome)
    assert "site_tag_result" not in outcome
    plugin._tag_torrent.assert_not_called()
    target.delete_torrents.assert_not_called()


@pytest.mark.parametrize("rows", [None, {}, [["HASH"]], [["HASH", None]], [["HASH", [[None]]]]])
def test_rt_tracker_rejects_malformed_response(tr, rows):
    instance = Mock()
    instance._proxy.d.multicall2.return_value = rows
    with pytest.raises(ValueError):
        tr._rt_tracker_urls(instance)


def test_rt_tracker_missing_connection(tr):
    with pytest.raises(RuntimeError):
        tr._rt_tracker_urls(SimpleNamespace(_proxy=None))


def test_rt_tracker_reads_supplied_hash_in_one_batch(tr):
    instance = Mock()
    torrent_hash = "C0D4CA78F82E240EF9D6BB9B75F7804EA196D52F"
    instance._proxy.d.multicall2.return_value = [
        [torrent_hash, [["https://tracker.colapt.com/test/announce"]]],
        ["OTHER", [["https://other.example/announce"]]],
    ]
    result = tr._rt_tracker_urls(instance)
    assert tr._tracker_domain(result[torrent_hash.lower()][0]) == "tracker.colapt.com"
    instance._proxy.d.multicall2.assert_called_once()


def test_rt_tracker_rpc_failure_preserves_source_and_does_not_export(tr, monkeypatch):
    source, target = Mock(), Mock()
    source.get_completed_torrents.return_value = [dict(hash="accepted")]
    source._proxy.d.multicall2.side_effect = RuntimeError("secret-passkey")
    services = {
        "source": SimpleNamespace(name="source", type="rtorrent", instance=source),
        "target": SimpleNamespace(name="target", type="transmission", instance=target),
    }
    plugin = SimpleNamespace(service_info=services.get)
    task = dict(name="rt22tr", from_downloader="source", to_downloader="target",
                include_trackers="tracker.colapt.com", exclude_trackers="",
                delete_source=False, delete_duplicate=False)
    monkeypatch.setattr(tr, "_transfer_stopped", lambda *a: False)
    monkeypatch.setattr(tr, "get_torrent_payloads", Mock())
    monkeypatch.setattr(tr, "begin_transfer", Mock())
    totals = dict(success=0, fail=0, skip=0, del_dup=0)
    tr._run_task(plugin, task, "手动", 0, totals)
    assert totals["fail"] == 1
    assert totals["success"] == 0
    tr.get_torrent_payloads.assert_not_called()
    tr.begin_transfer.assert_not_called()
    source.stop_torrents.assert_not_called()
    source.delete_torrents.assert_not_called()
    assert target.mock_calls == []
    assert "secret-passkey" not in str(tr.logger.mock_calls)
