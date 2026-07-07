# -*- coding: utf-8 -*-
"""读取美团商品分类热销榜 CSV，批量导出层次化 Markdown 供切片使用，成功后删除源 CSV"""

import re
from pathlib import Path
from typing import Any

import pandas as pd

from read_common import read_csv_file

CSV_DIR = Path(__file__).resolve().parent.parent / "美团" / "商品数据" / "商品分类销售"

METRIC_COLUMNS = [
    "原价销售额（元）",
    "原价销售额占比(%)",
    "实际销售额（元）",
    "实际销售额占比(%)",
    "总销量",
    "总销量占比",
    "商品曝光率(%)",
    "商品动销率(%)",
    "商品售罄率(%)",
]


def csv_to_md_path(csv_path: Path) -> Path:
    """根据 CSV 文件名生成对应的 MD 文件路径"""
    stem = re.sub(r"\s*\(\d+\)$", "", csv_path.stem)
    md_stem = re.sub(r"-二级类目-商品分类热销榜\d+$", "-商品分类热销榜", stem)
    return csv_path.parent / f"{md_stem}.md"


def extract_date_range(csv_path: Path) -> str:
    """从文件名提取日期范围"""
    match = re.match(r"^(\d{8}-\d{8})", csv_path.name)
    return match.group(1) if match else csv_path.stem


def parse_category_name(name: str) -> tuple[str, str]:
    """清洗类目名称并按 > 拆分为一级、二级类目"""
    cleaned = str(name).strip().strip('"').replace("\t", "")
    if ">" not in cleaned:
        raise ValueError(f"类目名称格式异常: {name!r}")
    level1, level2 = cleaned.split(">", 1)
    return level1.strip(), level2.strip()


def format_metric_value(value: Any) -> str:
    """格式化指标值，避免科学计数法"""
    if pd.isna(value):
        return ""
    if isinstance(value, float):
        if value == int(value):
            return str(int(value))
        return format(value, "f").rstrip("0").rstrip(".")
    return str(value)


def build_category_tree(df: pd.DataFrame) -> dict[str, list[dict[str, Any]]]:
    """按一级类目分组，同一一级下相同二级类目仅保留最后一条（避免 MD 重复标题）"""
    tree: dict[str, dict[str, dict[str, Any]]] = {}
    for _, row in df.iterrows():
        try:
            level1, level2 = parse_category_name(row["类目名称"])
        except ValueError as exc:
            print(f"警告: 跳过异常行 - {exc}")
            continue

        metrics = {col: format_metric_value(row[col]) for col in METRIC_COLUMNS}
        tree.setdefault(level1, {})[level2] = {"level2": level2, "metrics": metrics}
    return {level1: list(entries.values()) for level1, entries in tree.items()}


def export_category_sales_md(
    df: pd.DataFrame, output_path: Path, date_range: str
) -> dict[str, int]:
    """生成层次化 Markdown 并写入文件"""
    tree = build_category_tree(df)
    lines: list[str] = [
        f"# 商品分类热销榜（{date_range}）",
        "",
        "> 门店：鲸条甄选超市（大居店） | 数据来源：二级类目-商品分类热销榜 | 共 {} 条".format(len(df)),
        "",
        "> 层次切片说明：按 `# 一级类目` 切一级块，按 `## 二级类目` 切二级块。",
        "",
    ]

    level2_count = 0
    for level1, entries in tree.items():
        lines.append(f"# 一级类目：{level1}")
        lines.append("")
        for entry in entries:
            level2_count += 1
            lines.append(f"## 二级类目：{entry['level2']}")
            lines.append("")
            lines.append("| 指标 | 值 |")
            lines.append("|------|-----|")
            for col in METRIC_COLUMNS:
                lines.append(f"| {col} | {entry['metrics'][col]} |")
            lines.append("")

    output_path.write_text("\n".join(lines), encoding="utf-8")
    return {"level1_count": len(tree), "level2_count": level2_count}


def process_csv_file(csv_path: Path) -> dict[str, int]:
    """读取单个 CSV 并导出对应 MD 文件"""
    md_path = csv_to_md_path(csv_path)
    date_range = extract_date_range(csv_path)
    df = read_csv_file(csv_path)
    stats = export_category_sales_md(df, md_path, date_range)
    csv_path.unlink()

    print(f"\nCSV: {csv_path.name}（已删除）")
    print(f"MD:  {md_path.name}")
    print(f"数据行: {len(df)} | 一级类目: {stats['level1_count']} | 二级类目: {stats['level2_count']}")
    return stats


def main() -> None:
    csv_files = sorted(CSV_DIR.glob("*.csv"))
    if not csv_files:
        print(f"未找到 CSV 文件: {CSV_DIR}")
        return

    print(f"扫描目录: {CSV_DIR}")
    print(f"共 {len(csv_files)} 个 CSV 文件")

    for csv_path in csv_files:
        process_csv_file(csv_path)

    print(f"\n全部导出完成，共生成 {len(csv_files)} 个 MD 文件")


if __name__ == "__main__":
    main()
