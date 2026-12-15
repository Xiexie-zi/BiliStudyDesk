"""隔离收集测试时由 app.main:app 初始化的默认数据库。"""

import os
from tempfile import TemporaryDirectory


_test_root = TemporaryDirectory(prefix="bili-pytest-")
os.environ["BILISTUDY_HOME"] = _test_root.name


def pytest_unconfigure(config):
    _test_root.cleanup()
