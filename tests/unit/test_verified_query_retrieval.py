

def test_vqr_id_not_reused_after_delete():
    """审计修复回归：next_key 取最大序号+1，删除条目后不得复用 id。"""
    import tempfile, pathlib
    from src.verified_query_store import save_vqr, _store, _VQR_KIND
    with tempfile.TemporaryDirectory() as td:
        # 用临时库替代共享 store
        import src.verified_query_store as vqs
        orig_store = vqs._store
        class _TmpStore:
            def __init__(self):
                from src.records import RecordStore
                self._rs = RecordStore(path=pathlib.Path(td) / "records.sqlite3")
            def load(self, kind): return self._rs.load(kind)
            def save_all(self, kind, entries): return self._rs.save_all(kind, entries)
        vqs._store = lambda: _TmpStore()
        try:
            v1 = save_vqr("q1", "SELECT 1", status="approved", model_version="test")
            v2 = save_vqr("q2", "SELECT 2", status="approved", model_version="test")
            # 删掉第二条 → len(entries)=1，旧逻辑 next_key=2 复用 vqr-0002
            entries = vqs._store().load(vqs._VQR_KIND)
            vqs._store().save_all(vqs._VQR_KIND, [e for e in entries if e["id"] != v2["id"]])
            v3 = save_vqr("q3", "SELECT 3", status="approved", model_version="test")
            ids = [e["id"] for e in vqs._store().load(vqs._VQR_KIND)]
            assert len(ids) == len(set(ids)) == 2, ids
            assert v3["id"] != v1["id"]  # 不与幸存条目冲突
        finally:
            vqs._store = orig_store
