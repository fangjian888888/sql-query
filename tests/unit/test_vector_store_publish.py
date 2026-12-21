from src import vector_store
from src.vector_index import active_version


def test_refresh_vector_index_builds_both_collections_and_publishes(tmp_path, monkeypatch):
    root = tmp_path / "vectors"
    monkeypatch.setattr(vector_store, "_default_vector_dir", lambda config: str(root))
    calls = []

    def samples(config, samples_path=None, persist_dir=None):
        calls.append(("samples", persist_dir))
        ( __import__('pathlib').Path(persist_dir) / "samples.marker").write_text("ok")
        return 3

    def tables(config, persist_dir=None):
        calls.append(("tables", persist_dir))
        (__import__('pathlib').Path(persist_dir) / "tables.marker").write_text("ok")
        return 5

    monkeypatch.setattr(vector_store, "ingest_samples", samples)
    monkeypatch.setattr(vector_store, "ingest_tables", tables)
    result = vector_store.refresh_vector_index({})
    assert result["samples"] == 3 and result["tables"] == 5
    assert active_version(root) == result["version"]
    active = root / result["version"]
    assert (active / "samples.marker").exists()
    assert (active / "tables.marker").exists()
    assert len({path for _, path in calls}) == 1
