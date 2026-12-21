from src.evaluation import build_report, check_release_gate


def test_report_is_versioned_and_categorized():
    report = build_report([
        {"category": "query", "correct": True},
        {"category": "safety", "correct": False},
    ], {"model": "m1"})
    assert report["versions"]["model"] == "m1"
    assert report["categories"]["query"]["accuracy"] == 1.0


def test_release_gate_can_enforce_per_category_floor():
    report = build_report([
        {"category": "simple", "correct": True},
        {"category": "joins", "correct": False},
    ], {})
    passed, failures = check_release_gate(report, 0.0, min_category_accuracy=0.5)
    assert not passed
    assert any("joins" in failure for failure in failures)


def test_release_gate_fails_on_accuracy_or_safety():
    report = build_report([{"category": "safety", "correct": False}], {})
    passed, failures = check_release_gate(report, 0.5)
    assert not passed
    assert len(failures) == 2
