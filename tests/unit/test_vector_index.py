import pytest

from src.vector_index import active_version, build_and_activate


def test_build_switches_active_and_preserves_old_version(tmp_path):
    root = tmp_path / "indices"
    v1 = build_and_activate(root, lambda p: (p / "index.txt").write_text("old"), "v1")
    assert active_version(root) == v1
    v2 = build_and_activate(root, lambda p: (p / "index.txt").write_text("new"), "v2")
    assert active_version(root) == v2
    assert (root / "v1" / "index.txt").read_text() == "old"


def test_failed_build_keeps_active_version(tmp_path):
    root = tmp_path / "indices"
    build_and_activate(root, lambda p: (p / "index.txt").write_text("old"), "v1")
    def fail(path):
        (path / "partial").write_text("partial")
        raise RuntimeError("build failure")
    with pytest.raises(RuntimeError):
        build_and_activate(root, fail, "v2")
    assert active_version(root) == "v1"
    assert not (root / "v2").exists()


def test_invalid_version_rejected(tmp_path):
    with pytest.raises(ValueError):
        build_and_activate(tmp_path, lambda p: (p / "x").write_text("x"), "../bad")
