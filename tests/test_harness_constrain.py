# -*- coding: utf-8 -*-
"""Harness Constrain Lint 单测"""

from pathlib import Path

from harness.constrain import ProjectStructureLinter, PROJECT_ROOT


class TestHarnessConstrain:
    def test_project_structure_passes(self):
        linter = ProjectStructureLinter(PROJECT_ROOT)
        assert linter.run() is True
        assert linter.errors == []

    def test_missing_file_detected(self, tmp_path: Path):
        linter = ProjectStructureLinter(tmp_path)
        assert linter.run() is False
        assert any("不存在" in e for e in linter.errors)
