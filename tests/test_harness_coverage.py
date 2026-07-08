# -*- coding: utf-8 -*-
"""Harness registry 覆盖率门禁：每条 C 约束须有对应 pytest 类"""

from harness.registry import check_registry_coverage, check_impl_paths, load_registry


class TestHarnessCoverage:
    def test_all_constraints_have_test_class(self):
        missing = check_registry_coverage()
        assert missing == [], "缺少测试类:\n" + "\n".join(missing)

    def test_registry_count(self):
        entries = load_registry()
        assert len(entries) >= 43

    def test_impl_paths_exist(self):
        errors = check_impl_paths()
        assert errors == [], "impl 路径不存在:\n" + "\n".join(errors)

    def test_each_entry_has_priority(self):
        for entry in load_registry():
            assert entry.priority in ("P0", "P1", "P2"), entry.id
