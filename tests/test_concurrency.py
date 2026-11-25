from __future__ import annotations

import multiprocessing as mp


def _writer(path: str, k: int, n: int) -> int:
    from anvil_lang.materials import MaterialsDB
    db = MaterialsDB(path)
    for i in range(n):
        db.put({"material_id": f"w{k}", "kind": "solid", "property": f"p{i}", "value": float(i), "unit": "",
                "source": "concurrency test"})
    return n


def test_three_processes_write_one_database(tmp_path) -> None:
    """anvil-ba: three engines share one materials.db. Three processes writing 200 rows each at once must
    all succeed (no 'database is locked') and every row must be there."""
    path = str(tmp_path / "m.db")
    from anvil_lang.materials import MaterialsDB
    MaterialsDB(path)  # seed once first, as an installed anvil does
    ctx = mp.get_context("spawn")
    with ctx.Pool(3) as pool:
        done = pool.starmap(_writer, [(path, k, 200) for k in range(3)])
    assert done == [200, 200, 200]
    db = MaterialsDB(path)
    rows = db.conn.execute("SELECT COUNT(*) FROM properties WHERE source='concurrency test'").fetchone()[0]
    assert rows == 600
    assert db.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
