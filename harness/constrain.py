# -*- coding: utf-8 -*-
"""
项目结构校验工具（Constrain 传感器）
遵循 Harness Engineering：文档会腐烂，lint 规则不会
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Iterable

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# 必需的项目路标文件
REQUIRED_FILES = [
    "AGENTS.md",
    "config/config.toml",
    "config/prompt.yaml",
    "config/intent_rules.yaml",
    "agent/meituan_assistant.py",
    "agent/agentic_search.py",
    "agent/tools.py",
    "agent/nanobot_config.py",
    "data/rag/rag_qa.py",
    "data/sql/sql_vanna.py",
    "data/run_data_cleaning.py",
    "harness/registry.yaml",
    "harness/run.py",
]

REQUIRED_DIRS = [
    "agent",
    "config",
    "data",
    "spec",
    "tests",
    "harness",
    "harness/verify",
]

# agentic_search 不得直接 import 的底层库（C4 模块边界）
_AGENTIC_SEARCH_FORBIDDEN_IMPORTS = frozenset({
    "faiss",
    "lancedb",
    "pymysql",
})

# prompt.yaml 必需键
_REQUIRED_PROMPT_KEYS = (
    "operations_agent",
    "rag_qa",
    "table_documentation",
)

# AGENTS.md 引用的关键路径须存在
_AGENTS_PATH_RE = re.compile(r"`([^`]+\.(?:py|md|toml|yaml))`")


class ProjectStructureLinter:
    """项目结构 Constrain 检查器"""

    def __init__(self, root: Path | None = None):
        self.root = root or PROJECT_ROOT
        self.errors: list[str] = []

    def _err(self, message: str) -> None:
        self.errors.append(f"ERROR: {message}")

    def check_required_paths(self) -> None:
        """检查必需目录与文件"""
        for d in REQUIRED_DIRS:
            path = self.root / d.replace("/", "\\")
            if not path.is_dir():
                self._err(f"目录 {d} 不存在，请创建")
        for f in REQUIRED_FILES:
            path = self.root / f.replace("/", "\\")
            if not path.is_file():
                self._err(f"必需文件 {f} 不存在，请创建")

    def check_spec_files(self) -> None:
        """spec 目录须含核心规格文档"""
        spec_dir = self.root / "spec"
        expected = {
            "rag_qa.md",
            "sql_vanna.md",
            "agentic_search.md",
            "cot_protocol.md",
            "agent.md",
            "data_cleaning.md",
            "harness_system.md",
        }
        if not spec_dir.is_dir():
            return
        existing = {p.name for p in spec_dir.glob("*.md")}
        for name in expected:
            if name not in existing:
                self._err(f"spec/ 缺少规格文件 {name}")

    def check_agents_md_paths(self) -> None:
        """AGENTS.md 中引用的路径须在磁盘存在（跳过 glob 模式）"""
        agents_path = self.root / "AGENTS.md"
        if not agents_path.is_file():
            return
        text = agents_path.read_text(encoding="utf-8")
        for match in _AGENTS_PATH_RE.finditer(text):
            rel = match.group(1).strip()
            if rel.startswith("http"):
                continue
            if "*" in rel or "?" in rel:
                continue
            target = self.root / rel.replace("/", "\\")
            if not target.exists():
                self._err(f"AGENTS.md 引用路径不存在: {rel}")

    def check_prompt_yaml_keys(self) -> None:
        """prompt.yaml 须含核心键（Guides 完整性）"""
        prompt_path = self.root / "config" / "prompt.yaml"
        if not prompt_path.is_file():
            return
        text = prompt_path.read_text(encoding="utf-8")
        for key in _REQUIRED_PROMPT_KEYS:
            if key not in text:
                self._err(f"prompt.yaml 缺少必需键 {key}")

    def check_agentic_search_import_boundary(self) -> None:
        """C4: agentic_search 不得直接 import faiss/lancedb/pymysql"""
        target = self.root / "agent" / "agentic_search.py"
        if not target.is_file():
            return
        tree = ast.parse(target.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    mod = alias.name.split(".")[0]
                    if mod in _AGENTIC_SEARCH_FORBIDDEN_IMPORTS:
                        self._err(
                            f"agentic_search.py 违反模块边界 [agentic_search.C4]: "
                            f"禁止直接 import {mod}；请通过 rag_qa/sql_vanna 接口"
                        )
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    mod = node.module.split(".")[0]
                    if mod in _AGENTIC_SEARCH_FORBIDDEN_IMPORTS:
                        self._err(
                            f"agentic_search.py 违反模块边界 [agentic_search.C4]: "
                            f"禁止直接 from {node.module} import"
                        )

    def check_no_langchain_sql_agent(self) -> None:
        """C4 sql_vanna: 禁止 LangChain SQL Agent 双路径"""
        target = self.root / "data" / "sql" / "sql_vanna.py"
        if not target.is_file():
            return
        text = target.read_text(encoding="utf-8")
        if "langchain" in text.lower() and "sqlagent" in text.lower().replace("_", ""):
            self._err(
                "[sql_vanna.C4] 检测到 LangChain SQL Agent；"
                "须统一走 Vanna generate_sql + submit_prompt"
            )

    def check_registry_constraints(self) -> None:
        """registry.yaml 每条 C 的 impl 文件须存在"""
        import sys

        root_str = str(self.root)
        if root_str not in sys.path:
            sys.path.insert(0, root_str)
        try:
            from harness.registry import load_registry

            for entry in load_registry():
                impl_path = self.root / entry.impl.replace("/", "\\")
                if not impl_path.exists():
                    self._err(f"[{entry.id}] registry impl 不存在: {entry.impl}")
        except Exception as exc:
            self._err(f"无法加载 harness/registry.yaml: {exc}")

    def run(self) -> bool:
        """运行全部 Constrain 检查"""
        print("正在进行 Harness Constrain（项目结构）校验...")
        self.check_required_paths()
        self.check_spec_files()
        self.check_agents_md_paths()
        self.check_prompt_yaml_keys()
        self.check_agentic_search_import_boundary()
        self.check_no_langchain_sql_agent()
        self.check_registry_constraints()
        if self.errors:
            print(f"\n发现 {len(self.errors)} 个 Constrain 错误：")
            for e in self.errors:
                print(f"  {e}")
            return False
        print("\nHarness Constrain 校验通过！")
        return True


def run_constrain(root: Path | None = None) -> bool:
    """对外入口"""
    return ProjectStructureLinter(root).run()


if __name__ == "__main__":
    import sys

    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    ok = run_constrain()
    sys.exit(0 if ok else 1)
