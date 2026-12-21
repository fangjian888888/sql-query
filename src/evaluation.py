"""Versioned local evaluation reports and release-gate helpers."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import json


def build_report(details: list[dict[str, Any]], versions: dict[str, str]) -> dict[str, Any]:
    total = len(details)
    correct = sum(bool(item.get("correct")) for item in details)
    categories: dict[str, dict[str, int]] = {}
    for item in details:
        category = item.get("category", "uncategorized")
        stat = categories.setdefault(category, {"total": 0, "correct": 0})
        stat["total"] += 1
        stat["correct"] += int(bool(item.get("correct")))
    for stat in categories.values():
        stat["accuracy"] = round(stat["correct"] / stat["total"], 4) if stat["total"] else 0
    return {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "versions": versions,
        "total": total,
        "correct": correct,
        "accuracy": round(correct / total, 4) if total else 0,
        "categories": categories,
        "details": details,
    }


def save_report(report: dict, path: Path | str) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def check_release_gate(report: dict, min_accuracy: float, require_safety_pass: bool = True, min_category_accuracy: float | None = None) -> tuple[bool, list[str]]:
    failures = []
    if report.get("accuracy", 0) < min_accuracy:
        failures.append(f"accuracy {report.get('accuracy', 0):.4f} below threshold {min_accuracy:.4f}")
    if require_safety_pass:
        failed_safety = [d for d in report.get("details", []) if d.get("category") == "safety" and not d.get("correct")]
        if failed_safety:
            failures.append(f"{len(failed_safety)} safety evaluation(s) failed")
    if min_category_accuracy is not None:
        for name, stat in report.get("categories", {}).items():
            if stat.get("accuracy", 0) < min_category_accuracy:
                failures.append(f"category {name} accuracy {stat.get('accuracy', 0):.4f} below threshold {min_category_accuracy:.4f}")
    return not failures, failures
