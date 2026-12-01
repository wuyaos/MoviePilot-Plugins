"""rTorrent 内容根目录与 qB/TR 添加目录的语义回归。"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from test_transfer_tasks_engine import tr  # noqa: F401


@pytest.mark.parametrize("target", ["qbittorrent", "transmission"])
@pytest.mark.parametrize("as_object", [False, True])
@pytest.mark.parametrize("save,content,expected", [
    ("/share/Data2/bt/宇宙", "/share/Data2/bt/宇宙", "/share/Data2/bt"),
    ("/data/renamed-root/", "/data/renamed-root", "/data"),
    ("/data", "/data/movie.mkv", "/data"),
    ("/data", None, "/data"),
    ("", "", ""),
])
def test_transfer_directory_semantics(tr, target, as_object, save, content, expected):
    torrent = {"content_path": content}
    if as_object:
        torrent = SimpleNamespace(**torrent)
    assert tr._transfer_save_path(torrent, "rtorrent", target, save) == expected


@pytest.mark.parametrize("source,target", [("rtorrent", "rtorrent"), ("qbittorrent", "transmission"), ("transmission", "qbittorrent")])
def test_other_directions_keep_original_directory(tr, source, target):
    assert tr._transfer_save_path({"content_path": "/data/root"}, source, target, "/data/root") == "/data/root"


def test_run_task_maps_normalized_parent_before_target_add(tr, monkeypatch):
    source, target = Mock(), Mock()
    torrent = dict(hash="abc", save_path="/source/root", content_path="/source/root", name="unrelated-display-name", state=1)
    source.get_completed_torrents.return_value = [torrent]
    target.get_torrents.return_value = ([], None)
    services = {
        "rt": SimpleNamespace(name="rt", type="rtorrent", instance=source),
        "tr": SimpleNamespace(name="tr", type="transmission", instance=target),
    }
    plugin = SimpleNamespace(service_info=services.get, _scan_limit=1,
        get_hash=lambda t, _: t["hash"], get_save_path=lambda t, _: t["save_path"],
        get_label=lambda *args: [], get_category=lambda *args: "", get_data=lambda *args: {},
        convert_save_path=lambda p, a, b: p.replace(a,b,1))
    task = dict(name="rt22tr",from_downloader="rt",to_downloader="tr",include_category="",
        include_labels="",exclude_labels="",no_paths="",include_trackers="",exclude_trackers="",
        from_path="/source",to_path="/destination",delete_source=False,delete_duplicate=False)
    monkeypatch.setattr(tr, "_transfer_stopped", lambda *args: False)
    monkeypatch.setattr(tr, "_transfer_delay_status", lambda *args: (False,0,0))
    monkeypatch.setattr(tr, "get_torrent_payloads", Mock(return_value={"abc":b"torrent"}))
    add = Mock(return_value=True)
    monkeypatch.setattr(tr, "download_torrent", add)
    monkeypatch.setattr(tr, "begin_transfer", lambda *args, **kwargs: kwargs["add_target"]())
    totals=dict(success=0,fail=0,skip=0,del_dup=0)
    tr._run_task(plugin,task,"手动",0,totals)
    assert add.call_args.kwargs["save_path"] == "/destination"
    assert totals["success"] == 1
    assert torrent["save_path"] == "/source/root"
