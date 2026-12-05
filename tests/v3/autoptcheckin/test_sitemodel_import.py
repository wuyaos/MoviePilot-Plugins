"""回归：v4.3.23 在 SiteModule 类体内误用内置 callable 做注解
（``after_login: callable | None = None``），``builtin_function | None``
在类体求值时抛 TypeError，导致 autoptcheckin.core.sitemodel 整链不可导入、
插件无法加载。此测试直接导入该模块，修复前抛 TypeError。
"""
import pytest


def test_sitemodel_importable():
    import autoptcheckin.core.sitemodel as sm  # noqa: F401

    assert callable(getattr(sm.SiteModule, "signin"))
