"""pttaskflow 测试的 sys.modules 桩作用域隔离。

本目录各测试模块在模块体（收集期）直接向 sys.modules 注入（或覆盖）apscheduler /
app.* / pttaskflow_* 假包，供插件源码相对导入使用。这些条目不清理会污染
同一会话中其他目录的测试（整目录 `pytest tests/v3` 时，pytest 先收集全部模块再跑）：
- 假 apscheduler 无 schedulers 子模块 → downloadmanagerlocal 导入失败；
- 假 CronTrigger.from_crontab 从不抛错 → autoptcheckin 非法 cron 用例失效；
- 假 app.sdk.config 可导入 → forumsignin 走 ImportError 分支的契约失效。

方案：本目录第一个子节点开始收集时（早于测试模块导入）记录 sys.modules 基线；
全局收集结束时求差异（新增键 + 同键被覆盖的项）并还原，使其他目录看到干净状态；
再由 autouse fixture 在本目录每个测试 setup 时重装差异项、teardown 时还原，
保证桩仅在 pttaskflow 测试运行期间存在。

注意：目录级 pytest_collectstart 在本 conftest 加载前就已发生，因此基线只能在
本目录第一个子节点（测试模块路径）的 collectstart 上记录。
"""
import sys
from pathlib import Path

import pytest

_DIR_REL = "tests/v3/pttaskflow"
_PRE = None
_DELTA = {}
_SENTINEL = object()


def _in_dir(collector):
    path = getattr(collector, "path", None)
    if path is None:
        return False
    posix = Path(str(path)).as_posix()
    return posix.endswith(_DIR_REL) or f"/{_DIR_REL}/" in posix


def pytest_collectstart(collector):
    """本目录第一个子节点开始收集（早于其测试模块导入）时记录基线。"""
    global _PRE
    if _PRE is None and _in_dir(collector):
        _PRE = dict(sys.modules)


def pytest_collection_finish(session):
    """全局收集结束、执行测试前：摘除本目录注入/覆盖的条目（覆盖项还原原值）。"""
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
def _pttaskflow_stubs():
    """本目录测试运行期间重装收集期注入的桩，结束后还原。"""
    saved = {key: sys.modules.get(key, _SENTINEL) for key in _DELTA}
    for key, value in _DELTA.items():
        sys.modules[key] = value
    yield
    for key, value in saved.items():
        if value is _SENTINEL:
            sys.modules.pop(key, None)
        else:
            sys.modules[key] = value
