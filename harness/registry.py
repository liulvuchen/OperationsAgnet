# -*- coding: utf-8 -*-
"""Harness 约束注册表加载与覆盖率检查"""

from __future__ import annotations

import importlib
import inspect
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

HARNESS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = HARNESS_DIR.parent
REGISTRY_PATH = HARNESS_DIR / "registry.yaml"

# test_class -> (模块路径, 类名)
_TEST_MODULE_MAP: dict[str, tuple[str, str]] = {
    "TestRagQa_C1_ScanExclude": ("tests.test_harness_verify_rag", "TestRagQa_C1_ScanExclude"),
    "TestRagQa_C2_LocalRetrieval": ("tests.test_harness_verify_rag", "TestRagQa_C2_LocalRetrieval"),
    "TestRagQa_C3_HybridSearch": ("tests.test_harness_verify_rag", "TestRagQa_C3_HybridSearch"),
    "TestRagQa_C4_ParentRecall": ("tests.test_harness_verify_rag", "TestRagQa_C4_ParentRecall"),
    "TestRagQa_C5_StoreMetadata": ("tests.test_harness_verify_rag", "TestRagQa_C5_StoreMetadata"),
    "TestRagQa_C6_IntegrationGate": ("tests.test_harness_verify_rag", "TestRagQa_C6_IntegrationGate"),
    "TestSqlVanna_C1_TableWhitelist": ("tests.test_harness_verify_sql", "TestSqlVanna_C1_TableWhitelist"),
    "TestSqlVanna_C2_Readonly": ("tests.test_harness_verify_sql", "TestSqlVanna_C2_Readonly"),
    "TestSqlVanna_C3_OrderJoin": ("tests.test_harness_verify_sql", "TestSqlVanna_C3_OrderJoin"),
    "TestSqlVanna_C4_CompactPrompt": ("tests.test_harness_verify_sql", "TestSqlVanna_C4_CompactPrompt"),
    "TestSqlVanna_C5_Credentials": ("tests.test_harness_verify_sql", "TestSqlVanna_C5_Credentials"),
    "TestSqlVanna_C6_AllowLlmSeeData": ("tests.test_harness_verify_sql", "TestSqlVanna_C6_AllowLlmSeeData"),
    "TestSqlVanna_C7_ColumnWhitelist": ("tests.test_harness_verify_sql", "TestSqlVanna_C7_ColumnWhitelist"),
    "TestSqlVanna_C8_SampleCoverage": ("tests.test_harness_verify_sql", "TestSqlVanna_C8_SampleCoverage"),
    "TestSqlVanna_C9_FewShotConfig": ("tests.test_harness_verify_sql", "TestSqlVanna_C9_FewShotConfig"),
    "TestAgenticSearch_C1_DualTrack": ("tests.test_harness_verify_as", "TestAgenticSearch_C1_DualTrack"),
    "TestAgenticSearch_C2_IntentNonEmpty": ("tests.test_harness_verify_as", "TestAgenticSearch_C2_IntentNonEmpty"),
    "TestAgenticSearch_C3_EntityPreserve": ("tests.test_harness_verify_as", "TestAgenticSearch_C3_EntityPreserve"),
    "TestAgenticSearch_C4_ModuleBoundary": ("tests.test_harness_verify_as", "TestAgenticSearch_C4_ModuleBoundary"),
    "TestAgenticSearch_C5_SqsAntiFake": ("tests.test_harness_verify_as", "TestAgenticSearch_C5_SqsAntiFake"),
    "TestAgenticSearch_C6_Trace": ("tests.test_harness_verify_as", "TestAgenticSearch_C6_Trace"),
    "TestCotProtocol_C1_NoCotLeak": ("tests.test_harness_verify_agent", "TestCotProtocol_C1_NoCotLeak"),
    "TestCotProtocol_C2_ToolBeforeAnswer": ("tests.test_harness_verify_agent", "TestCotProtocol_C2_ToolBeforeAnswer"),
    "TestCotProtocol_C3_StepOrder": ("tests.test_harness_verify_agent", "TestCotProtocol_C3_StepOrder"),
    "TestCotProtocol_C4_ToolRouting": ("tests.test_harness_verify_agent", "TestCotProtocol_C4_ToolRouting"),
    "TestCotProtocol_C5_StructuredJson": ("tests.test_harness_verify_agent", "TestCotProtocol_C5_StructuredJson"),
    "TestCotProtocol_C6_PlaceholderReplace": ("tests.test_harness_verify_agent", "TestCotProtocol_C6_PlaceholderReplace"),
    "TestAgent_C1_AgenticSearchRequired": ("tests.test_harness_verify_agent", "TestAgent_C1_AgenticSearchRequired"),
    "TestAgent_C2_ToolRouting": ("tests.test_harness_verify_agent", "TestAgent_C2_ToolRouting"),
    "TestAgent_C3_AntiHallucination": ("tests.test_harness_verify_agent", "TestAgent_C3_AntiHallucination"),
    "TestAgent_C4_NoCotLeak": ("tests.test_harness_verify_agent", "TestAgent_C4_NoCotLeak"),
    "TestAgent_C5_WarmTone": ("tests.test_harness_verify_agent", "TestAgent_C5_WarmTone"),
    "TestAgent_C6_DingtalkSingleInstance": ("tests.test_harness_verify_agent", "TestAgent_C6_DingtalkSingleInstance"),
    "TestAgent_C7_SoulSync": ("tests.test_harness_verify_agent", "TestAgent_C7_SoulSync"),
    "TestAgent_C8_IntegrationGate": ("tests.test_harness_verify_agent", "TestAgent_C8_IntegrationGate"),
    "TestAgent_C9_PromptInjection": ("tests.test_harness_verify_agent", "TestAgent_C9_PromptInjection"),
    "TestDataCleaning_C1_Encoding": ("tests.test_harness_verify_cleaning", "TestDataCleaning_C1_Encoding"),
    "TestDataCleaning_C2_AtomicWrite": ("tests.test_harness_verify_cleaning", "TestDataCleaning_C2_AtomicWrite"),
    "TestDataCleaning_C3_Idempotent": ("tests.test_harness_verify_cleaning", "TestDataCleaning_C3_Idempotent"),
    "TestDataCleaning_C4_CategoryCsvToMd": ("tests.test_harness_verify_cleaning", "TestDataCleaning_C4_CategoryCsvToMd"),
    "TestDataCleaning_C5_OrderIsolation": ("tests.test_harness_verify_cleaning", "TestDataCleaning_C5_OrderIsolation"),
    "TestDataCleaning_C6_TddGate": ("tests.test_harness_verify_cleaning", "TestDataCleaning_C6_TddGate"),
    "TestDataModel_C1_TableWhitelist": ("tests.test_harness_verify_cleaning", "TestDataModel_C1_TableWhitelist"),
    "TestDataModel_C2_OrderJoin": ("tests.test_harness_verify_cleaning", "TestDataModel_C2_OrderJoin"),
    "TestDataModel_C3_RagSqlSplit": ("tests.test_harness_verify_cleaning", "TestDataModel_C3_RagSqlSplit"),
    "TestDataModel_C4_ImportIdempotent": ("tests.test_harness_verify_cleaning", "TestDataModel_C4_ImportIdempotent"),
    "TestDataModel_C5_OrderNotInRag": ("tests.test_harness_verify_cleaning", "TestDataModel_C5_OrderNotInRag"),
}


@dataclass(frozen=True)
class ConstraintEntry:
    """单条约束注册项"""

    id: str
    spec: str
    title: str
    priority: str
    impl: str
    lint_rule: str | None
    test_class: str
    integration: bool = False


def load_registry() -> list[ConstraintEntry]:
    """加载 harness/registry.yaml"""
    with REGISTRY_PATH.open(encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    entries: list[ConstraintEntry] = []
    for item in raw.get("constraints", []):
        entries.append(
            ConstraintEntry(
                id=str(item["id"]),
                spec=str(item["spec"]),
                title=str(item["title"]),
                priority=str(item.get("priority", "P2")),
                impl=str(item["impl"]),
                lint_rule=item.get("lint_rule"),
                test_class=str(item["test_class"]),
                integration=bool(item.get("integration", False)),
            )
        )
    return entries


def resolve_test_class(test_class: str) -> type | None:
    """解析 test_class 名称到 pytest 类"""
    mapping = _TEST_MODULE_MAP.get(test_class)
    if mapping is None:
        return None
    mod_name, cls_name = mapping
    try:
        mod = importlib.import_module(mod_name)
        return getattr(mod, cls_name, None)
    except ImportError:
        return None


def check_registry_coverage(entries: list[ConstraintEntry] | None = None) -> list[str]:
    """检查 registry 中每条 C 是否有对应 pytest 测试类；返回缺失列表"""
    entries = entries or load_registry()
    missing: list[str] = []
    for entry in entries:
        cls = resolve_test_class(entry.test_class)
        if cls is None:
            missing.append(f"{entry.id}: 缺少测试类 {entry.test_class}")
            continue
        if not inspect.isclass(cls):
            missing.append(f"{entry.id}: {entry.test_class} 不是有效类")
    return missing


def check_impl_paths(entries: list[ConstraintEntry] | None = None) -> list[str]:
    """检查 impl 文件是否存在"""
    entries = entries or load_registry()
    errors: list[str] = []
    for entry in entries:
        path = PROJECT_ROOT / entry.impl.replace("/", "\\").replace("\\", "/")
        if not path.exists():
            errors.append(f"{entry.id}: 实现文件不存在 {entry.impl}")
    return errors
