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
        documents = [f"{s['question']}\n{s.get('explanation', '')}" for s in samples]
        metadatas = [{"sql": s["sql"], "question": s["question"]} for s in samples]
        ids = [f"sample-{i:04d}" for i in range(len(samples))]
        self.collection.upsert(documents=documents, metadatas=metadatas, ids=ids)
        return len(samples)

    def search(self, query: str, top_k: int = 3) -> list[dict]:
        """相似度检索（few-shot）。"""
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

    def __init__(self, persist_dir: str, embedding_fn: OMLXEmbeddingFunction):
        self.client = chromadb.PersistentClient(path=persist_dir)
        self.collection = self.client.get_or_create_collection(
            name="tables",
            embedding_function=embedding_fn,
        )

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

    def search_tables(self, query: str, top_k: int = 5) -> list[dict]:
        """表选择（向量检索最相关的表）。"""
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
            tables.append({
                "table_name": meta.get("table_name", ""),
                "structure": doc,
                "distance": round(dist, 4),
            })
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
    P2-1：用数据库抽象层（get_connection），支持 MySQL/PostgreSQL。
    """
    from src.db import get_connection
    import pymysql

    db = config["database"]
    # 用 TupleCursor（非 DictCursor），使 fetchall 返回元组（供解包）
    conn = get_connection(config, cursor_class=None if db.get("db_type") == "postgres" else pymysql.cursors.Cursor)
    try:
        with conn.cursor() as cur:
            tables = {}
            if db.get("db_type") == "postgres":
                cur.execute("SELECT table_name, column_name, data_type FROM information_schema.columns "
                            "WHERE table_schema='public' ORDER BY table_name, ordinal_position")
            else:
                cur.execute("SELECT TABLE_NAME, TABLE_COMMENT FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s", (db["database"],))
                tables = dict(cur.fetchall())
                cur.execute("SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, COLUMN_COMMENT "
                            "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=%s ORDER BY TABLE_NAME, ORDINAL_POSITION",
                            (db["database"],))
            columns = []
            for row in cur.fetchall():
                values = tuple(row.values()) if isinstance(row, dict) else tuple(row)
                columns.append(values if len(values) == 4 else (*values, ""))
    finally:
        conn.close()
    if config.get("datasource_name"):
        allowed = config.get("allowed_tables")
        if allowed is not None:  # 只在 allowed_tables 设置时才过滤
            columns = [row for row in columns if row[0] in allowed]

    # 按表分组，拼装表结构文本
    table_structures: dict[str, list[str]] = {}
    for table_name, col_name, col_type, col_comment in columns:
        if table_name not in table_structures:
            table_comment = tables.get(table_name, "")
            table_structures[table_name] = [f"### {table_name}（{table_comment}）"]
        comment_str = f"  -- {col_comment}" if col_comment else ""
        table_structures[table_name].append(f"  {col_name} {col_type}{comment_str}")

    # 拼装文本
    return {name: "\n".join(lines) for name, lines in table_structures.items()}


def get_table_vector_store(config: dict, persist_dir: str | None = None) -> TableVectorStore:
    """获取 TableVectorStore 实例；默认持久化目录与数据源隔离。"""
    path = persist_dir or _default_vector_dir(config)
    return TableVectorStore(_resolve_active_dir(path), build_embedding_fn(config))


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


def refresh_vector_index(config: dict, samples_path: str | None = None) -> dict[str, object]:
    """Build both Chroma collections off-path, then atomically publish them together."""
    from src.vector_index import build_and_activate

    root = _default_vector_dir(config)
    counts: dict[str, object] = {}

    def build(staging: Path) -> None:
        counts["samples"] = 0 if config.get("datasource_name") else ingest_samples(config, samples_path=samples_path, persist_dir=str(staging))
        counts["tables"] = ingest_tables(config, persist_dir=str(staging))

    version = build_and_activate(root, build)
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
