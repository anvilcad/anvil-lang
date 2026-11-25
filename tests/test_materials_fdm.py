from __future__ import annotations

import sqlite3

import pytest

from anvil_lang.materials import CLASSES, MaterialsDB


def test_fdm_plastics_seeded_with_orientation_and_classes(tmp_path) -> None:
    """exo-trial M2: no FDM plastics were seeded, so a part's "petg" resolved to nothing and Ask used an
    unverified density. Seven are seeded from manufacturer sheets, mechanical rows in X-Y/Z pairs."""
    db = MaterialsDB(str(tmp_path / "m.db"))
    for mid, cls in (("pla-fdm", "polymer"), ("petg-fdm", "polymer"), ("abs-fdm", "polymer"), ("asa-fdm", "polymer"),
                     ("pc-fdm", "polymer"), ("pa-copa-fdm", "polymer"), ("tpu-95a-fdm", "elastomer")):
        g = db.get(mid)
        assert g is not None and g["class"] == cls and g["properties"].get("rho"), mid
    rows = {r["conditions"].get("orientation", "")[:3] if isinstance(r["conditions"], dict) else ""
            for r in db.prop_rows("petg-fdm", "E")}
    assert len(db.prop_rows("petg-fdm", "E")) == 2, rows
    assert db.prop("petg-fdm", "rho")["value"] == 1.25 and db.get("steel-304")["class"] == "metal"
    for mid in ("pa6-cf20-fiberon-fdm", "pa6-cf-polymide-fdm", "pa12-cf-bambu-paht-cf-fdm"):
        g = db.get(mid)  # the PA-CF records (2026-11-26, from PDF data sheets, checked by hand)
        assert g["class"] == "composite" and g["class_source"] and "carbon fiber" in g["class_source"], mid
    states = {r["conditions"]["state"].split(":")[0] for r in db.prop_rows("pa6-cf-polymide-fdm", "E")}
    assert states == {"dry", "conditioned"}, states


def test_seed_upgrade_keeps_user_rows_and_adds_classes(tmp_path) -> None:
    """An existing v4 database (ownbox update): the plastics and classes arrive, a user's own row survives."""
    path = str(tmp_path / "m.db")
    db = MaterialsDB(path)
    db.put({"material_id": "my-resin", "kind": "solid", "property": "rho", "value": 1100.0, "unit": "kg/m**3",
            "source": "my scale"})
    con = sqlite3.connect(path)
    con.execute("UPDATE meta SET value='4' WHERE key='seed_version'")
    con.execute("DELETE FROM material_class")
    con.execute("DELETE FROM properties WHERE material_id='pla-fdm'")
    con.commit()
    con.close()
    db2 = MaterialsDB(path)
    assert db2.get("pla-fdm")["class"] == "polymer" and db2.get("abs")["class"] == "polymer"
    assert db2.prop("my-resin", "rho")["value"] == 1100.0 and db2.get("my-resin")["class"] is None


def test_set_class() -> None:
    db = MaterialsDB(":memory:")
    db.set_class("abs", "composite", "test")
    assert db.material_class("abs") == "composite"
    with pytest.raises(ValueError, match="class is one of"):
        db.set_class("abs", "plastic", "test")
    with pytest.raises(LookupError):
        db.set_class("nope", "metal", "test")
    assert "polymer" in CLASSES


def test_no_seed_record_mixes_grades(tmp_path) -> None:
    """anvil-ba (2026-11-26): tpu-95a-fdm held two TPU95-HF rows (a sibling grade). Every FDM record's rows
    name one grade; the HF rows are their own record."""
    db = MaterialsDB(str(tmp_path / "m.db"))
    for mid in ("pla-fdm", "petg-fdm", "abs-fdm", "pc-fdm", "pa-copa-fdm", "tpu-95a-fdm", "tpu-95a-hf-fdm"):
        grades = {str(r["conditions"].get("grade")) for p in db.get(mid, all_rows=True)["properties"]
                  for r in db.prop_rows(mid, p) if isinstance(r["conditions"], dict) and r["conditions"].get("grade")}
        assert len(grades) <= 1, (mid, grades)  # never two grades in one record (some name none)
    assert db.prop("tpu-95a-hf-fdm", "sigma_uts")["value"] == 26.6 and db.prop("tpu-95a-fdm", "sigma_uts") is None


def test_upgrade_removes_moved_seed_rows_only(tmp_path) -> None:
    """A v5 database: the HF rows still under tpu-95a-fdm (seed-owned) go on upgrade; a user's row stays."""
    path = str(tmp_path / "m.db")
    MaterialsDB(path)  # create and seed it
    con = sqlite3.connect(path)
    con.execute("INSERT INTO properties(material_id,kind,property,value,unit,conditions,source,added_by) "
                "VALUES('tpu-95a-fdm','solid','sigma_uts',26.6,'MPa','{\"grade\": \"TPU95-HF\"}','old seed','seed')")
    con.execute("INSERT INTO properties(material_id,kind,property,value,unit,conditions,source,added_by) "
                "VALUES('tpu-95a-fdm','solid','hardness',95,'','{}','my durometer','user')")
    con.execute("UPDATE meta SET value='5' WHERE key='seed_version'")
    con.commit()
    con.close()
    db2 = MaterialsDB(path)
    assert db2.prop("tpu-95a-fdm", "sigma_uts") is None
    assert db2.prop("tpu-95a-fdm", "hardness")["value"] == 95
