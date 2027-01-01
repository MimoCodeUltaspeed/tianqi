"""全局测试夹具：确认回调状态隔离。"""
from __future__ import annotations

import pytest

from agent import permissions as perm


@pytest.fixture(autouse=True)
def _reset_confirmer():
    perm.set_confirmer(None)
    yield
    perm.set_confirmer(None)
