"""ptnewswatch V3 测试的 sys.modules 桩作用域隔离。"""
from __future__ import annotations

import logging
import sys
import types
from pathlib import Path

import pytest

_DIR_REL = "tests/v3/ptnewswatch"
_PRE = None
_DELTA: dict = {}
_SENTINEL = object()


def _in_dir(collector):
    path = getattr(collector, "path", None)
    if path is None:
        return False
    posix = Path(str(path)).as_posix()
    return posix.endswith(_DIR_REL) or f"/{_DIR_REL}/" in posix


def _install_v3_sdk_stubs():
    """在离线单测中提供最小 app.sdk / app.schemas 桩，避免污染其他测试目录。"""
    if "app.sdk.plugin" in sys.modules:
        return
    app_mod = sys.modules.setdefault("app", types.ModuleType("app"))
    sdk_mod = sys.modules.setdefault("app.sdk", types.ModuleType("app.sdk"))
    setattr(app_mod, "sdk", sdk_mod)

    plugin_mod = types.ModuleType("app.sdk.plugin")

    class _PluginBase:
        def __init__(self):
            self._super_inited = True
            self._stored_data: dict = {}
            self._saved_configs: list = []
            self._sent_messages: list = []

        def get_data(self, key: str):
            return self._stored_data.get(key)

        def save_data(self, key: str, value):
            self._stored_data[key] = value

        def update_config(self, config: dict):
            self._saved_configs.append(dict(config))

        def post_message(self, **kwargs):
            self._sent_messages.append(kwargs)

    plugin_mod._PluginBase = _PluginBase
    sys.modules["app.sdk.plugin"] = plugin_mod
    sdk_mod.plugin = plugin_mod

    config_mod = types.ModuleType("app.sdk.config")
    config_mod.settings = types.SimpleNamespace(
        TZ="Asia/Shanghai",
        PROXY=None,
        COOKIECLOUD_KEY="",
        COOKIECLOUD_PASSWORD="",
        COOKIECLOUD_ENABLE_LOCAL=False,
        COOKIECLOUD_HOST="",
        COOKIE_PATH="",
    )
    sys.modules["app.sdk.config"] = config_mod
    sdk_mod.config = config_mod

    logging_mod = types.ModuleType("app.sdk.logging")
    logging_mod.logger = logging.getLogger("PTNewsWatch.test")
    sys.modules["app.sdk.logging"] = logging_mod
    sdk_mod.logging = logging_mod

    schemas_mod = types.ModuleType("app.schemas")

    class NotificationType:
        Plugin = "Plugin"

    schemas_mod.NotificationType = NotificationType
    sys.modules["app.schemas"] = schemas_mod
    app_mod.schemas = schemas_mod


def pytest_collectstart(collector):
    global _PRE
    if _PRE is None and _in_dir(collector):
        _PRE = dict(sys.modules)
        _install_v3_sdk_stubs()


def pytest_collection_finish(session):
    global _DELTA
    if _PRE is None:
        return
    _DELTA = {}
    for key, value in list(sys.modules.items()):
        if key not in _PRE:
            _DELTA[key] = value
            sys.modules.pop(key, None)
        elif value is not _PRE[key]:
            _DELTA[key] = value
            sys.modules[key] = _PRE[key]


@pytest.fixture(autouse=True)
def _ptnewswatch_stubs():
    saved = {key: sys.modules.get(key, _SENTINEL) for key in _DELTA}
    for key, value in _DELTA.items():
        sys.modules[key] = value
    yield
    for key, value in saved.items():
        if value is _SENTINEL:
            sys.modules.pop(key, None)
        else:
            sys.modules[key] = value
