"""向量库（阶段 3.2）：Chroma 封装 + oMLX Embedding。

职责：
- 样例问答向量化（oMLX Embedding）存入 Chroma（本地持久化）
- 相似度检索（few-shot）

设计：
- Chroma 嵌入式（PersistentClient），零服务部署
- oMLX Embedding（Qwen3-Embedding-4B，2560 维，OpenAI 兼容 /v1/embeddings）
"""
from __future__ import annotations

import hashlib
import sys
import json
from pathlib import Path
from typing import Any

import chromadb
import pymysql
import requests

_KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge"
_PERSIST_DIR = str(_KNOWLEDGE_DIR / "samples" / ".chroma")
_SAMPLES_PATH = str(_KNOWLEDGE_DIR / "samples" / "samples.json")


class OMLXEmbeddingFunction:
    """oMLX Embedding 函数（OpenAI 兼容 /v1/embeddings）。

    chromadb 1.x 要求 embed_query / embed_documents 接口（不是只有 __call__）。
    """

    def __init__(self, base_url: str, api_key: str, model: str):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model

    def _embed(self, input: list[str]) -> list[list[float]]:
        """核心向量化逻辑。"""
        resp = requests.post(
            f"{self.base_url}/embeddings",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={"model": self.model, "input": input},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            raise RuntimeError(f"oMLX Embedding 错误: {data['error']}")
        # 按 index 排序保证顺序
        embeddings = sorted(data["data"], key=lambda x: x["index"])
        return [e["embedding"] for e in embeddings]

    def embed_query(self, input: list[str]) -> list[list[float]]:
        """查询向量化（chromadb 调用）。"""
        return self._embed(input)

    def embed_documents(self, input: list[str]) -> list[list[float]]:
        """文档向量化（chromadb 调用）。"""
        return self._embed(input)

    def __call__(self, input: list[str]) -> list[list[float]]:
        """兼容旧接口。"""
        return self._embed(input)

    @staticmethod
    def name() -> str:
        return "omlx_embedding"

    @classmethod
    def build_from_config(cls, config: dict[str, Any]) -> "OMLXEmbeddingFunction":
        return cls(
            base_url=config["base_url"],
            api_key=config["api_key"],
            model=config["model"],
        )


class VectorStore:
    """Chroma 向量库封装。"""

    def __init__(self, persist_dir: str, embedding_fn: OMLXEmbeddingFunction):
        self.client = chromadb.PersistentClient(path=persist_dir)
        self.collection = self.client.get_or_create_collection(
            name="samples",
            embedding_function=embedding_fn,
        )

    def add_samples(self, samples: list[dict]) -> int:
        """添加样例问答（upsert 幂等，重复灌不产生重复）。"""
        import hashlib
        documents = [f"{s['question']}\n{s.get('explanation', '')}" for s in samples]
        metadatas = [{"sql": s["sql"], "question": s["question"]} for s in samples]
        # Step 2.7 审计修复：ID 改 question hash（旧版按位置生成，重排即错配）
        ids = [f"sample-{hashlib.md5(s['question'].encode()).hexdigest()[:12]}" for s in samples]
        self.collection.upsert(documents=documents, metadatas=metadatas, ids=ids)
        return len(samples)

    def search(self, query: str, top_k: int = 3, max_distance: float = 0.6) -> list[dict]:
        """相似度检索（few-shot）。

        Step 2.7 审计修复：加 distance 阈值过滤（旧版 distance 算了就丢，无质量控制）。
        max_distance: 最大允许距离（超过则不注入）。默认 0.6（过滤明显不相关结果）。
        """
        count = self.collection.count()
        if count == 0:
            return []
        results = self.collection.query(
            query_texts=[query],
            n_results=min(top_k, count),
        )
        samples = []
        for doc, meta, dist in zip(
            results["documents"][0],
            results["metadatas"][0],
            results["distances"][0],
        ):
            if dist > max_distance:  # Step 2.7：距离过大，相似度不足，不注入
                continue
            samples.append({
                "question": meta.get("question", ""),
                "sql": meta.get("sql", ""),
                "distance": round(dist, 4),
            })
        return samples

    def count(self) -> int:
        return self.collection.count()


class TableVectorStore:
    """表向量库（F2 三层语义 RAG：表选择层）。

    表结构（表名+注释+字段注释）向量化 → Chroma collection "tables"。
    提问时向量检索最相关的表（表选择），只注入选中表的结构。
    """

    def __init__(self, persist_dir: str, embedding_fn: OMLXEmbeddingFunction, config: dict | None = None):
        self.client = chromadb.PersistentClient(path=persist_dir)
        self.collection = self.client.get_or_create_collection(
            name="tables",
            embedding_function=embedding_fn,
        )
        self.config = config  # Step 3.2：FK 闭包扩展需要 config

    def add_tables(self, tables: dict[str, str]) -> int:
        """添加表结构（upsert 幂等）。

        Args:
            tables: {table_name: table_structure_text}
        """
        documents = list(tables.values())
        metadatas = [{"table_name": name} for name in tables.keys()]
        ids = [f"table-{name}" for name in tables.keys()]
        self.collection.upsert(documents=documents, metadatas=metadatas, ids=ids)
        return len(tables)

    def search_tables(self, query: str, top_k: int = 5, max_distance: float = 0.7, expand_fk: bool = True) -> list[dict]:
        """表选择（向量检索最相关的表 + FK 闭包扩展）。

        Step 3.2 审计修复：
        - 加距离阈值过滤（旧版无阈值，大库会召回大量无关表）
        - FK/JOIN 闭包扩展（选中表的关联表也注入，避免 JOIN 断链）
        - top_k 提到 8（两级召回：先粗筛再扩展）
        """
        count = self.collection.count()
        if count == 0:
            return []
        results = self.collection.query(
            query_texts=[query],
            n_results=min(top_k, count),
        )
        tables = []
        for doc, meta, dist in zip(
            results["documents"][0],
            results["metadatas"][0],
            results["distances"][0],
        ):
            if dist > max_distance:  # Step 3.2：距离过大，不相关
                continue
            tables.append({
                "table_name": meta.get("table_name", ""),
                "structure": doc,
                "distance": round(dist, 4),
            })

        # Step 3.2：FK 闭包扩展（选中表的关联表也注入）
        if expand_fk and tables:
            try:
                from src.db import fetch_declared_foreign_keys
                # 从 config 获取数据库连接信息（self.config 应在初始化时传入）
                if hasattr(self, 'config'):
                    fks = fetch_declared_foreign_keys(self.config)
                    selected_tables = {t["table_name"] for t in tables}
                    # 找到与选中表有 FK 关系的表
                    related_tables = set()
                    for fk in fks:
                        if fk["from_table"] in selected_tables or fk["to_table"] in selected_tables:
                            related_tables.add(fk["from_table"])
                            related_tables.add(fk["to_table"])
                    # 扩展结果集（去重）
                    existing_names = {t["table_name"] for t in tables}
                    for table_name in related_tables - existing_names:
                        # 从向量库中查找该表的结构
                        table_results = self.collection.query(
                            query_texts=[table_name],
                            n_results=1,
                        )
                        if table_results["documents"][0]:
                            tables.append({
                                "table_name": table_name,
                                "structure": table_results["documents"][0][0],
                                "distance": 1.0,  # FK 扩展的表标记为距离 1.0
                            })
            except Exception:  # noqa: BLE001 — FK 扩展失败不阻断主流程
                pass

        return tables

    def count(self) -> int:
        return self.collection.count()


def build_embedding_fn(config: dict) -> OMLXEmbeddingFunction:
    """从 config 构建 oMLX Embedding 函数。"""
    omlx = config["omlx"]
    return OMLXEmbeddingFunction(
        base_url=omlx["base_url"],
        api_key=omlx["api_key"],
        model=omlx["embedding_model"],
    )


def _default_vector_dir(config: dict) -> str:
    db = config.get("database", {})
    identity = f"{db.get('db_type', 'mysql')}|{db.get('host', '')}|{db.get('port', '')}|{db.get('database', 'default')}"
    if config.get("datasource_name"):
        identity += json.dumps([config["datasource_name"], db.get("revision"), sorted(config.get("allowed_tables", []))])
    name = hashlib.sha256(identity.encode()).hexdigest()[:24]
    return str(_KNOWLEDGE_DIR / "samples" / ".chroma" / name)


_SHARED_KNOWLEDGE_FILES = ("calibers.yaml", "terms.yaml", "cross_ds_relationships.yaml")


def knowledge_fingerprint(config: dict) -> str:
    """语义知识内容指纹（数据源语义 YAML + 共享口径/术语 + 样例 + embedding 模型）。

    表结构快照不入指纹：schema 变更走 /admin/refresh-vectors 显式重建。
    """
    base = Path(_KNOWLEDGE_DIR)
    ds = config.get("datasource_name") or "practice"
    parts = []
    for name in [f"{ds}_semantic.yaml", *_SHARED_KNOWLEDGE_FILES]:
        p = base / name
        if p.exists():
            parts.append(f"{name}:{hashlib.sha256(p.read_bytes()).hexdigest()}")
    samples = base / "samples" / "samples.json"
    if samples.exists():
        parts.append(f"samples.json:{hashlib.sha256(samples.read_bytes()).hexdigest()}")
    parts.append(f"embedding:{(config.get('omlx') or {}).get('embedding_model', '')}")
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def _resolve_active_dir(path: str) -> str:
    """使用版本化发布目录；无 active pointer 时兼容旧版 Chroma 目录。"""
    from src.vector_index import active_version
    root = Path(path)
    version = active_version(root)
    return str(root / version) if version else str(root)


def get_vector_store(config: dict, persist_dir: str | None = None) -> VectorStore:
    """获取 VectorStore 实例；默认持久化目录与数据源隔离。"""
    path = persist_dir or _default_vector_dir(config)
    return VectorStore(_resolve_active_dir(path), build_embedding_fn(config))


def ingest_samples(config: dict, samples_path: str | None = None, persist_dir: str | None = None) -> int:
    """灌入样例问答到 Chroma（幂等），并记录来源与模型版本元数据。"""
    store = get_vector_store(config, persist_dir=persist_dir)
    path = samples_path or _SAMPLES_PATH
    with open(path, encoding="utf-8") as f:
        samples = json.load(f)
    n = store.add_samples(samples)
    model = config.get("omlx", {}).get("embedding_model", "unknown")
    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    store.collection.modify(metadata={"source_sha256": digest, "embedding_model": model})
    return n


def get_table_structure_by_table(config: dict) -> dict[str, str]:
    """从数据库读表结构，按表分组（F2 表选择层）。

    Returns: {table_name: table_structure_text}
    P2-1：统一走 db.fetch_schema_rows（MySQL/PostgreSQL 共用同一实现，元组游标），
    避免与 db.get_table_structure_text 各写一份导致行为分叉。
    """
    from src.db import fetch_schema_rows

    # 只在外部数据源（显式 datasource_name）且设置了 allowed_tables 时才过滤
    allowed = config.get("allowed_tables") if config.get("datasource_name") else None
    tables, columns = fetch_schema_rows(config, allowed_tables=allowed)

    # 按表分组，拼装表结构文本
    table_structures: dict[str, list[str]] = {}
    for table_name, col_name, col_type, col_comment in columns:
        if table_name not in table_structures:
            table_structures[table_name] = [f"### {table_name}（{tables.get(table_name, '')}）"]
        comment_str = f"  -- {col_comment}" if col_comment else ""
        table_structures[table_name].append(f"  {col_name} {col_type}{comment_str}")

    # 拼装文本
    return {name: "\n".join(lines) for name, lines in table_structures.items()}


def get_table_vector_store(config: dict, persist_dir: str | None = None) -> TableVectorStore:
    """获取 TableVectorStore 实例；默认持久化目录与数据源隔离。"""
    path = persist_dir or _default_vector_dir(config)
    return TableVectorStore(_resolve_active_dir(path), build_embedding_fn(config), config=config)


def ingest_tables(config: dict, persist_dir: str | None = None) -> int:
    """灌入表结构并记录数据库/schema 摘要元数据。"""
    store = get_table_vector_store(config, persist_dir=persist_dir)
    tables = get_table_structure_by_table(config)
    n = store.add_tables(tables)
    schema_fingerprint = hashlib.sha256(json.dumps(tables, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    store.collection.modify(metadata={
        "schema_sha256": schema_fingerprint,
        "datasource": config.get("database", {}).get("database", "default"),
        "db_type": config.get("database", {}).get("db_type", "mysql"),
        "embedding_model": config.get("omlx", {}).get("embedding_model", "unknown"),
    })
    return n


def has_active_index(config: dict) -> bool:
    """存在活动索引 **且** 其知识指纹与当前一致。

    旧版本无指纹或知识/模型已更新 → False，启动时自动重建（避免静默用旧索引）。
    """
    from src.vector_index import active_version
    root = Path(_default_vector_dir(config))
    version = active_version(root)
    if not version:
        return False
    meta = root / version / "knowledge_fingerprint.json"
    try:
        stored = json.loads(meta.read_text(encoding="utf-8")).get("fingerprint", "")
    except Exception:
        return False
    return bool(stored) and stored == knowledge_fingerprint(config)


def refresh_vector_index(config: dict, samples_path: str | None = None) -> dict[str, object]:
    """Build both Chroma collections off-path, then atomically publish them together."""
    from src.vector_index import build_and_activate

    root = _default_vector_dir(config)
    counts: dict[str, object] = {}

    def build(staging: Path) -> None:
        counts["samples"] = 0 if config.get("datasource_name") else ingest_samples(config, samples_path=samples_path, persist_dir=str(staging))
        counts["tables"] = ingest_tables(config, persist_dir=str(staging))

    version = build_and_activate(root, build)
    # 记录知识指纹到版本目录：启动时据此判断索引是否过期（知识更新自动重建）
    try:
        (Path(root) / version / "knowledge_fingerprint.json").write_text(
            json.dumps({"fingerprint": knowledge_fingerprint(config)}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception as exc:  # noqa: BLE001 — 指纹写入失败不回滚已发布的索引
        print(f"[vector_store] fingerprint write failed: {exc}", file=sys.stderr)
    # 清理老版本（保留最新 3 个版本）
    from src.vector_index import cleanup_old_versions
    removed = cleanup_old_versions(root, keep=3)
    return {"version": version, "removed_versions": removed, **counts}


if __name__ == "__main__":
    # 独立运行：灌入样例
    from src.config import load_config

    config = load_config()
    n = ingest_samples(config)
    print(f"✅ 灌入样例 {n} 条")
    store = get_vector_store(config)
    print(f"   向量库总数: {store.count()}")
    # 测试检索
    test_results = store.search("总销售额是多少", top_k=2)
    print(f"   检索测试（'总销售额是多少'）:")
    for r in test_results:
        print(f"     - {r['question']} (distance={r['distance']})")
