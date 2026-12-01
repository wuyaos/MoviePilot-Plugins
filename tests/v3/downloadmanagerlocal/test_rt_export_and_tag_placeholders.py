"""现场回归：ruTorrent 导出 hash、qB 虚拟 tracker 与单下载器日志计数。"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_transfer_tasks_engine import pe  # noqa: F401
from test_sitetag_execution_history import sitetag_history  # noqa: F401


@pytest.mark.parametrize("post_ok", [True, False])
def test_rt_source_export_uses_uppercase_hash(pe, monkeypatch, post_ok):
    post = Mock(return_value=SimpleNamespace(status_code=200, content=b"d4:infodee" if post_ok else b"not torrent"))
    get = Mock(return_value=SimpleNamespace(status_code=200, content=b"d4:infodee"))
    monkeypatch.setattr(pe.requests, "post", post)
    monkeypatch.setattr(pe.requests, "get", get)
    h = "c0d4ca78f82e240ef9d6bb9b75f7804ea196d52f"
    assert pe._rt_export_one({"webui_url": "http://rt.example", "source_plugin": "plugins/source"}, h)
    assert post.call_args.kwargs["data"]["hash"] == h.upper()
    assert post.call_args.args[0] == "http://rt.example/plugins/source/action.php"
    if not post_ok:
        assert get.call_args.kwargs["params"]["hash"] == h.upper()
    else:
        get.assert_not_called()


@pytest.mark.parametrize("value", ["** [DHT] **", "** [PeX] **", "** [LSD] **"])
def test_virtual_trackers_are_silently_ignored(sitetag_history, monkeypatch, value):
    tag = sitetag_history.tag
    parser = Mock(side_effect=ValueError("Invalid IPv6 URL"))
    monkeypatch.setattr(tag, "get_url_domain", parser)
    assert tag._safe_url_domain(value) == ""
    parser.assert_not_called()
    tag.logger.warning.assert_not_called()


def test_real_tracker_still_parsed(sitetag_history, monkeypatch):
    tag = sitetag_history.tag
    parser = Mock(return_value="tracker.example")
    monkeypatch.setattr(tag, "get_url_domain", parser)
    assert tag._safe_url_domain("https://tracker.example/announce") == "tracker.example"
    parser.assert_called_once()


def test_complement_logs_each_downloader_count(sitetag_history, monkeypatch):
    tag = sitetag_history.tag
    services = [SimpleNamespace(name=name, instance=Mock()) for name in ["first", "second"]]
    services[0].instance.get_torrents.return_value = ([{}, {}], False)
    services[1].instance.get_torrents.return_value = ([{}], False)
    monkeypatch.setattr(tag, "_selected_services", lambda *args: services)
    monkeypatch.setattr(tag, "_module_state", lambda *args: {"matched": {}})
    monkeypatch.setattr(tag, "_apply_metadata", lambda *args: {"ok": True, "changed": False})
    monkeypatch.setattr(tag, "_save_module_state", Mock(), raising=False)
    plugin = Mock(_site_tag_config={})
    result = tag.complement_history(plugin, {})
    messages = [str(call.args[0]) for call in tag.logger.info.call_args_list]
    assert any("first 扫描 2 条，补全 0 条，无变更 2 条" in m for m in messages)
    assert any("second 扫描 1 条，补全 0 条，无变更 1 条" in m for m in messages)
    assert result["round"]["no_update"] == 3
