# -*- coding: utf-8 -*-
"""RAG/SQL 双轨数据同步：content_hash / row_hash、registry、sync_state、manifest"""

from __future__ import annotations

import hashlib
import json
import pickle
import re
import tomllib
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_TOML_PATH = PROJECT_ROOT / "config" / "config.toml"
SYNC_STATE_PATH = PROJECT_ROOT / "data" / "sync_state.json"
ORDER_ROW_REGISTRY_PATH = PROJECT_ROOT / "data" / "sync" / "order_row_registry.json"
DATA_MANIFEST_PATH = PROJECT_ROOT / "data" / "data_manifest.json"

SCAN_EXTENSIONS = {".csv", ".xlsx", ".md"}
ORDER_DATA_PREFIX = "美团/订单数据/"


def normalize_embed_text(text: str) -> str:
    """RAG content_hash 归一化"""
    t = text.replace("\r\n", "\n").replace("\r", "\n")
    t = re.sub(r"\s+", " ", t).strip()
    return t


def compute_content_hash(text: str, heading_path: str | None = None) -> str:
    """切片 embed 文本指纹；MD 额外纳入 heading_path"""
    normalized = normalize_embed_text(text)
    if heading_path and str(heading_path).strip():
        payload = f"{str(heading_path).strip()}|{normalized}"
    else:
        payload = normalized
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def normalize_row_values(values: Iterable[str]) -> str:
    parts = [re.sub(r"\s+", " ", str(v)).strip() for v in values]
    return "|".join(parts)


def compute_row_hash(table_name: str, values: Iterable[str]) -> str:
    payload = f"{table_name}|{normalize_row_values(values)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def calc_file_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _normalize_rel_path(path: Path | str) -> str:
    s = str(path).replace("\\", "/")
    if s.startswith("./"):
        s = s[2:]
    return s


def load_rag_config() -> dict[str, Any]:
    with CONFIG_TOML_PATH.open("rb") as f:
        cfg = tomllib.load(f) or {}
    return cfg.get("rag_qa", {})


def get_build_stages() -> list[str]:
    stages = load_rag_config().get("build_stages") or []
    return [_normalize_rel_path(s) for s in stages]


def get_chunk_registry_path() -> Path:
    faiss_dir = load_rag_config().get("faiss_index_path", "data/rag/faiss_index")
    return PROJECT_ROOT / faiss_dir / "chunk_registry.pkl"


@dataclass
class ChunkRegistryEntry:
    content_hash: str
    canonical_chunk_id: str
    first_seen_source: str
    first_seen_at: str


@dataclass
class ChunkRegistry:
    entries: dict[str, ChunkRegistryEntry] = field(default_factory=dict)

    def has(self, content_hash: str) -> bool:
        return content_hash in self.entries

    def register(self, content_hash: str, chunk_id: str, source_file: str) -> None:
        if content_hash in self.entries:
            return
        self.entries[content_hash] = ChunkRegistryEntry(
            content_hash=content_hash,
            canonical_chunk_id=chunk_id,
            first_seen_source=source_file,
            first_seen_at=datetime.now(timezone.utc).isoformat(),
        )

    def backfill_from_metadata(self, metadata: dict[str, Any]) -> int:
        added = 0
        for meta in metadata.values():
            text = meta.get("text", "")
            if not text.strip():
                continue
            content_hash = compute_content_hash(text, meta.get("heading_path"))
            if content_hash in self.entries:
                continue
            self.entries[content_hash] = ChunkRegistryEntry(
                content_hash=content_hash,
                canonical_chunk_id=meta.get("chunk_id", ""),
                first_seen_source=meta.get("source_file", ""),
                first_seen_at=datetime.now(timezone.utc).isoformat(),
            )
            added += 1
        return added


def load_chunk_registry(path: Path | None = None) -> ChunkRegistry:
    path = path or get_chunk_registry_path()
    if not path.exists():
        return ChunkRegistry()
    with path.open("rb") as f:
        raw = pickle.load(f)
    if isinstance(raw, ChunkRegistry):
        return raw
    entries: dict[str, ChunkRegistryEntry] = {}
    for h, item in (raw.get("entries") or {}).items():
        if isinstance(item, ChunkRegistryEntry):
            entries[h] = item
        else:
            entries[h] = ChunkRegistryEntry(**item)
    return ChunkRegistry(entries=entries)


def save_chunk_registry(registry: ChunkRegistry, path: Path | None = None) -> None:
    path = path or get_chunk_registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "entries": {k: asdict(v) for k, v in registry.entries.items()}}
    with path.open("wb") as f:
        pickle.dump(payload, f)


def filter_chunks_noadd(
    chunks: list[Any],
    registry: ChunkRegistry,
) -> tuple[list[Any], int]:
    """命中 content_hash 则完全跳过（NoAdd）"""
    kept: list[Any] = []
    skipped = 0
    for chunk in chunks:
        content_hash = compute_content_hash(chunk.text, chunk.heading_path)
        if registry.has(content_hash):
            skipped += 1
            continue
        kept.append(chunk)
    return kept, skipped


def register_chunks_after_persist(chunks: list[Any], registry: ChunkRegistry) -> int:
    added = 0
    for chunk in chunks:
        content_hash = compute_content_hash(chunk.text, chunk.heading_path)
        if registry.has(content_hash):
            continue
        registry.register(content_hash, chunk.chunk_id, chunk.source_file)
        added += 1
    return added


@dataclass
class RowRegistryEntry:
    row_hash: str
    table_name: str
    first_seen_source: str
    first_seen_at: str


@dataclass
class OrderRowRegistry:
    entries: dict[str, RowRegistryEntry] = field(default_factory=dict)

    def has(self, row_hash: str) -> bool:
        return row_hash in self.entries

    def register(self, row_hash: str, table_name: str, source_file: str) -> None:
        if row_hash in self.entries:
            return
        self.entries[row_hash] = RowRegistryEntry(
            row_hash=row_hash,
            table_name=table_name,
            first_seen_source=source_file,
            first_seen_at=datetime.now(timezone.utc).isoformat(),
        )

    def remove_by_source_file(self, source_file: str) -> int:
        basename = Path(source_file).name
        to_del = [
            h
            for h, e in self.entries.items()
            if Path(e.first_seen_source).name == basename
        ]
        for h in to_del:
            del self.entries[h]
        return len(to_del)


def load_order_row_registry(path: Path | None = None) -> OrderRowRegistry:
    path = path or ORDER_ROW_REGISTRY_PATH
    if not path.exists():
        return OrderRowRegistry()
    with path.open(encoding="utf-8") as f:
        raw = json.load(f)
    entries = {h: RowRegistryEntry(**item) for h, item in (raw.get("entries") or {}).items()}
    return OrderRowRegistry(entries=entries)


def save_order_row_registry(registry: OrderRowRegistry, path: Path | None = None) -> None:
    path = path or ORDER_ROW_REGISTRY_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "entries": {k: asdict(v) for k, v in registry.entries.items()},
    }
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


ROW_HASH_COLUMNS: dict[str, list[str]] = {
    "order_product_item": [
        "order_no",
        "product_sku_code",
        "order_date",
        "product_qty",
        "product_actual_sales",
    ],
    "order_after_sales": [
        "display_order_no",
        "after_sales_start_time",
        "refund_success_amount",
        "refund_type",
    ],
    "order_problem": [
        "order_no",
        "order_time",
        "order_total_amount",
        "refund_amount",
    ],
}


def row_hash_from_db_row(table_name: str, row_dict: dict[str, Any]) -> str:
    cols = ROW_HASH_COLUMNS.get(table_name, [])
    values = [str(row_dict.get(c, "") or "") for c in cols]
    return compute_row_hash(table_name, values)


@dataclass
class FileSnapshot:
    rel_path: str
    content_md5: str
    size: int
    mtime: float


@dataclass
class SyncDiff:
    changed: list[str] = field(default_factory=list)
    new: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)

    @property
    def touched(self) -> list[str]:
        return self.changed + self.new


def _scan_root() -> Path:
    return PROJECT_ROOT / load_rag_config().get("scan_root", "美团")


def _rag_scan_excludes() -> list[str]:
    return [_normalize_rel_path(x) for x in load_rag_config().get("scan_exclude") or []]


def iter_scan_files() -> list[Path]:
    """扫描 RAG 报表 + 订单 CSV"""
    root = _scan_root()
    excludes = _rag_scan_excludes()
    files: dict[str, Path] = {}

    if root.exists():
        for fp in root.rglob("*"):
            if not fp.is_file() or fp.suffix.lower() not in SCAN_EXTENSIONS:
                continue
            rel = _normalize_rel_path(fp.relative_to(PROJECT_ROOT))
            if any(rel.startswith(ex + "/") or rel == ex for ex in excludes):
                continue
            files[rel] = fp

    order_root = PROJECT_ROOT / ORDER_DATA_PREFIX.rstrip("/")
    if order_root.exists():
        for fp in order_root.rglob("*.csv"):
            if fp.is_file():
                rel = _normalize_rel_path(fp.relative_to(PROJECT_ROOT))
                files[rel] = fp

    return [files[k] for k in sorted(files.keys())]


def build_file_snapshots(files: list[Path] | None = None) -> dict[str, FileSnapshot]:
    files = files or iter_scan_files()
    out: dict[str, FileSnapshot] = {}
    for fp in files:
        rel = _normalize_rel_path(fp.relative_to(PROJECT_ROOT))
        stat = fp.stat()
        out[rel] = FileSnapshot(
            rel_path=rel,
            content_md5=calc_file_md5(fp),
            size=stat.st_size,
            mtime=stat.st_mtime,
        )
    return out


def load_sync_state(path: Path | None = None) -> dict[str, Any]:
    path = path or SYNC_STATE_PATH
    if not path.exists():
        return {"version": 1, "files": {}}
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def save_sync_state(snapshots: dict[str, FileSnapshot], path: Path | None = None) -> None:
    path = path or SYNC_STATE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "files": {k: asdict(v) for k, v in snapshots.items()},
    }
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def diff_sync_state(
    current: dict[str, FileSnapshot],
    previous: dict[str, Any] | None,
) -> SyncDiff:
    prev_files = (previous or {}).get("files") or {}
    diff = SyncDiff()
    all_keys = set(current.keys()) | set(prev_files.keys())
    for rel in sorted(all_keys):
        cur = current.get(rel)
        old = prev_files.get(rel)
        if cur and not old:
            diff.new.append(rel)
        elif old and not cur:
            diff.deleted.append(rel)
        elif cur and old:
            if cur.content_md5 != old.get("content_md5"):
                diff.changed.append(rel)
            else:
                diff.unchanged.append(rel)
    return diff


def map_files_to_stages(file_paths: list[str], stages: list[str] | None = None) -> list[str]:
    stages = stages or get_build_stages()
    matched: list[str] = []
    for rel in file_paths:
        if rel.startswith(ORDER_DATA_PREFIX):
            continue
        rel_norm = _normalize_rel_path(rel)
        for stage in stages:
            stage_norm = _normalize_rel_path(stage)
            if rel_norm == stage_norm or rel_norm.startswith(stage_norm + "/"):
                if stage_norm not in matched:
                    matched.append(stage_norm)
                break
    return matched


def filter_order_csv_paths(file_paths: list[str]) -> list[str]:
    return [p for p in file_paths if p.startswith(ORDER_DATA_PREFIX) and p.lower().endswith(".csv")]


@dataclass
class SyncReport:
    changed_files: int = 0
    rag_stages: list[str] = field(default_factory=list)
    sql_files: list[str] = field(default_factory=list)
    rag_added: int = 0
    rag_skipped: int = 0
    sql_added: int = 0
    sql_skipped: int = 0


def backfill_chunk_registry_from_index() -> tuple[int, int]:
    meta_path = get_chunk_registry_path().parent / "metadata.pkl"
    if not meta_path.exists():
        raise FileNotFoundError(f"索引 metadata 不存在: {meta_path}")
    with meta_path.open("rb") as f:
        metadata = pickle.load(f)
    registry = load_chunk_registry()
    before = len(registry.entries)
    added = registry.backfill_from_metadata(metadata)
    save_chunk_registry(registry)
    return before, added


def init_sync_state_baseline() -> int:
    snaps = build_file_snapshots()
    save_sync_state(snaps)
    return len(snaps)


def backfill_order_row_registry_from_mysql(conn: Any) -> tuple[int, int]:
    """从 MySQL 三表回填 row_hash registry（需 pymysql 连接）"""
    registry = load_order_row_registry()
    before = len(registry.entries)
    tables = list(ROW_HASH_COLUMNS.keys())
    with conn.cursor() as cursor:
        for table in tables:
            cols = ROW_HASH_COLUMNS[table]
            col_sql = ", ".join(f"`{c}`" for c in cols + ["source_file"])
            cursor.execute(f"SELECT {col_sql} FROM `{table}`")
            for row in cursor.fetchall():
                row_dict = dict(zip(cols + ["source_file"], row))
                row_hash = row_hash_from_db_row(table, row_dict)
                registry.register(row_hash, table, row_dict["source_file"])
    save_order_row_registry(registry)
    return before, len(registry.entries) - before


def build_data_manifest(
    *,
    chunk_registry: ChunkRegistry | None = None,
    row_registry: OrderRowRegistry | None = None,
    dedup_stats: dict[str, int] | None = None,
    mysql_conn: Any | None = None,
) -> dict[str, Any]:
    """生成 data_manifest.json 内容"""
    chunk_registry = chunk_registry or load_chunk_registry()
    row_registry = row_registry or load_order_row_registry()
    build_meta_path = get_chunk_registry_path().parent / "build_meta.json"
    build_meta: dict[str, Any] = {}
    if build_meta_path.exists():
        with build_meta_path.open(encoding="utf-8") as f:
            build_meta = json.load(f)

    month_tokens: set[str] = set()
    meta_path = get_chunk_registry_path().parent / "metadata.pkl"
    if meta_path.exists():
        with meta_path.open("rb") as f:
            metadata = pickle.load(f)
        for meta in metadata.values():
            sf = meta.get("source_file", "")
            dr = meta.get("date_range", "")
            for token in re.findall(r"20\d{4}", sf + dr):
                month_tokens.add(token)

    sql_month_tokens: set[str] = set()
    sql_tables: dict[str, Any] = {}
    if mysql_conn is not None:
        with mysql_conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT MIN(order_date), MAX(order_date), COUNT(*)
                FROM order_product_item
                """
            )
            row = cursor.fetchone()
            if row and row[2]:
                sql_tables["order_product_item"] = {
                    "min_date": str(row[0] or ""),
                    "max_date": str(row[1] or ""),
                    "row_count": int(row[2]),
                }
                for token in re.findall(r"20\d{4}", str(row[0] or "") + str(row[1] or "")):
                    sql_month_tokens.add(token)
    else:
        for entry in row_registry.entries.values():
            for token in re.findall(r"20\d{4}", entry.first_seen_source):
                sql_month_tokens.add(token)

    aligned_months = sorted(month_tokens & sql_month_tokens)
    manifest = {
        "version": datetime.now(timezone.utc).isoformat(),
        "store_id": load_rag_config().get("default_store_id", "29800447"),
        "coverage": {
            "rag": {
                "stages_completed": build_meta.get("completed_stages", []),
                "month_tokens": sorted(month_tokens),
                "total_chunks": build_meta.get("total_chunks", 0),
                "unique_content_hashes": len(chunk_registry.entries),
                "last_build_time": build_meta.get("build_time", ""),
            },
            "sql": {
                "month_tokens": sorted(sql_month_tokens),
                "tables": sql_tables,
                "unique_row_hashes": len(row_registry.entries),
            },
        },
        "dedup_stats": dedup_stats or {},
        "freshness": {
            "aligned_months": aligned_months,
            "rag_latest_file_mtime": build_meta.get("build_time", ""),
        },
    }
    return manifest


def save_data_manifest_atomic(manifest: dict[str, Any] | None = None, path: Path | None = None) -> Path:
    """原子写入 manifest（temp -> rename）"""
    path = path or DATA_MANIFEST_PATH
    if manifest is None:
        manifest = build_data_manifest()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    tmp.replace(path)
    return path


def save_data_manifest(manifest: dict[str, Any] | None = None, path: Path | None = None) -> Path:
    return save_data_manifest_atomic(manifest, path)


def load_data_manifest(path: Path | None = None) -> dict[str, Any] | None:
    path = path or DATA_MANIFEST_PATH
    if not path.exists():
        return None
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def crosscheck_manifest(
    current: dict[str, Any],
    previous: dict[str, Any] | None = None,
) -> list[str]:
    """CrossCheck 规则：aligned_months 非空、历史计数不回退"""
    errors: list[str] = []
    aligned = current.get("freshness", {}).get("aligned_months", [])
    if not aligned:
        errors.append("aligned_months 为空，RAG 与 SQL 月份未对齐")
    if previous:
        prev_rag = int(previous.get("coverage", {}).get("rag", {}).get("total_chunks", 0))
        cur_rag = int(current.get("coverage", {}).get("rag", {}).get("total_chunks", 0))
        if cur_rag < prev_rag:
            errors.append(f"RAG chunk 数回退: {prev_rag} -> {cur_rag}")
        prev_sql = int(previous.get("coverage", {}).get("sql", {}).get("unique_row_hashes", 0))
        cur_sql = int(current.get("coverage", {}).get("sql", {}).get("unique_row_hashes", 0))
        if cur_sql < prev_sql:
            errors.append(f"SQL row_hash 数回退: {prev_sql} -> {cur_sql}")
    return errors


def extract_month_tokens_from_text(text: str) -> set[str]:
    return set(re.findall(r"20\d{4}", text or ""))


def check_freshness_warnings(
    time_start: str,
    time_end: str,
    manifest: dict[str, Any] | None = None,
) -> list[str]:
    """mixed 场景：查询月份不在 aligned_months 时生成 freshness_warning"""
    manifest = manifest or load_data_manifest()
    if not manifest:
        return []
    query_months = extract_month_tokens_from_text(time_start) | extract_month_tokens_from_text(time_end)
    if not query_months:
        return []
    aligned = set(manifest.get("freshness", {}).get("aligned_months", []))
    rag_months = set(manifest.get("coverage", {}).get("rag", {}).get("month_tokens", []))
    sql_months = set(manifest.get("coverage", {}).get("sql", {}).get("month_tokens", []))
    warnings: list[str] = []
    for month in sorted(query_months):
        if month in aligned:
            continue
        if month in rag_months and month not in sql_months:
            warnings.append(f"{month} 报表已索引但订单未导入")
        elif month in sql_months and month not in rag_months:
            warnings.append(f"{month} 订单已导入但报表未索引")
        else:
            warnings.append(f"{month} 双轨均未覆盖")
    return warnings


def check_partition_gate_thresholds(
    *,
    chunk_count: int | None = None,
    last_apply_seconds: float | None = None,
    chunk_threshold: int = 50_000,
    duration_threshold_sec: float = 900.0,
) -> dict[str, Any]:
    """Phase3：评估是否启动分区方案（只读门禁）"""
    if chunk_count is None:
        build_meta_path = get_chunk_registry_path().parent / "build_meta.json"
        if build_meta_path.exists():
            with build_meta_path.open(encoding="utf-8") as f:
                chunk_count = int(json.load(f).get("total_chunks", 0))
        else:
            chunk_count = 0
    recommend = chunk_count >= chunk_threshold or (
        last_apply_seconds is not None and last_apply_seconds >= duration_threshold_sec
    )
    return {
        "chunk_count": chunk_count,
        "chunk_threshold": chunk_threshold,
        "duration_threshold_sec": duration_threshold_sec,
        "last_apply_seconds": last_apply_seconds,
        "recommend_partition_scheme": recommend,
    }
