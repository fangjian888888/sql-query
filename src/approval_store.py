"""Persistent approval decisions for semantic metrics and join choices.

The store records WHO approved WHAT against WHICH model version, with the
snapshot evidence available at decision time. Compile-time gating consumes
these records through an injected provider; nothing here executes SQL or
touches the databases. Real business approval must come from a human; the
store only makes such decisions durable and auditable.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

_DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "approvals.sqlite3"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ApprovalStore:
    def __init__(self, path: Path | str = _DEFAULT_PATH):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS metric_approvals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    datasource TEXT NOT NULL,
                    metric TEXT NOT NULL,
                    model_version TEXT NOT NULL,
                    decided_by TEXT NOT NULL,
                    decision TEXT NOT NULL CHECK (decision IN ('approved', 'revoked')),
                    evidence TEXT,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS join_choices (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    datasource TEXT NOT NULL,
                    signature TEXT NOT NULL,
                    join_type TEXT NOT NULL CHECK (join_type IN ('left', 'inner')),
                    decided_by TEXT NOT NULL,
                    reason TEXT,
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_metric_approvals_ds_metric ON metric_approvals(datasource, metric)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_join_choices_sig ON join_choices(datasource, signature)")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def record_metric_decision(
        self,
        datasource: str,
        metric: str,
        model_version: str,
        decided_by: str,
        decision: str,
        evidence: str | None = None,
    ) -> None:
        if decision not in {"approved", "revoked"}:
            raise ValueError("decision must be 'approved' or 'revoked'")
        if not decided_by or not decided_by.strip():
            raise ValueError("decided_by is required; anonymous approvals are not auditable")
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT INTO metric_approvals (datasource, metric, model_version, decided_by, decision, evidence, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (datasource, metric, model_version, decided_by.strip(), decision, evidence, _utc_now()),
            )
            conn.commit()

    def approved_metrics(self, datasource: str, model_version: str | None = None) -> set[str]:
        """Metrics whose latest decision is 'approved'; optionally scoped to a model version."""
        with closing(self._connect()) as conn:
            if model_version is None:
                rows = conn.execute(
                    "SELECT metric, decision FROM metric_approvals WHERE datasource = ? ORDER BY id",
                    (datasource,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT metric, decision FROM metric_approvals WHERE datasource = ? AND model_version = ? ORDER BY id",
                    (datasource, model_version),
                ).fetchall()
        latest: dict[str, str] = {}
        for row in rows:
            latest[row["metric"]] = row["decision"]
        return {metric for metric, decision in latest.items() if decision == "approved"}

    def metric_records(self, datasource: str) -> list[dict]:
        """每指标最新一条审批记录（UI 展示：谁批的、依据什么、哪个版本）。"""
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT metric, model_version, decided_by, decision, evidence, created_at "
                "FROM metric_approvals WHERE datasource = ? ORDER BY id",
                (datasource,),
            ).fetchall()
        latest: dict[str, dict] = {}
        for row in rows:
            latest[row["metric"]] = dict(row)
        return list(latest.values())

    def record_join_choice(
        self,
        datasource: str,
        signature: str,
        join_type: str,
        decided_by: str,
        reason: str | None = None,
    ) -> None:
        if join_type not in {"left", "inner"}:
            raise ValueError("join_type must be 'left' or 'inner'")
        if not decided_by or not decided_by.strip():
            raise ValueError("decided_by is required; anonymous choices are not auditable")
        with closing(self._connect()) as conn:
            conn.execute(
                "INSERT INTO join_choices (datasource, signature, join_type, decided_by, reason, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (datasource, signature, join_type, decided_by.strip(), reason, _utc_now()),
            )
            conn.commit()

    def latest_join_choice(self, datasource: str, signature: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT join_type, decided_by, reason, created_at FROM join_choices WHERE datasource = ? AND signature = ? ORDER BY id DESC LIMIT 1",
                (datasource, signature),
            ).fetchone()
        return dict(row) if row else None


def recipe_signature(recipe: dict[str, Any]) -> str:
    """Order-insensitive identity of a multi-fact shape: datasource, facts, shared dimensions.

    A join choice approved for one fact combination never silently applies to
    another combination, because the fan-out semantics differ per shape.
    """
    datasource = recipe.get("datasource") or "-"
    facts = "+".join(sorted(str(fact.get("fact_table") or "?") for fact in recipe.get("facts", [])))
    dimensions = "+".join(sorted(recipe.get("shared_dimensions") or []))
    return f"{datasource}|{facts}|{dimensions}"


def approval_provider(
    store: ApprovalStore,
    model_version: str,
    join_choices: dict[str, str] | None = None,
) -> Callable[[str, str], bool]:
    """Build the compile-time gate: every metric must be approved for this model version."""
    cache: dict[str, set[str]] = {}

    def check(datasource: str, metric: str) -> bool:
        if datasource not in cache:
            cache[datasource] = store.approved_metrics(datasource, model_version)
        return metric in cache[datasource]

    return check
