"""tests/v3 统一路径入口。

此前各测试模块依赖同目录其他文件先执行 sys.path.insert，跨目录运行时
按字母序收集会让无插路径的模块先导入而报 ModuleNotFoundError。
在此统一把 plugins.v3 放进 sys.path，模块内各自的 insert 保留不冲突。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "plugins.v3"))
