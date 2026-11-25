"""Materials database (sqlite) and Cantera species lookup."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from pathlib import Path

from .units import Q_, UnitError, si

SCHEMA = """
CREATE TABLE IF NOT EXISTS properties (
  material_id TEXT NOT NULL,
  kind        TEXT NOT NULL,
  property    TEXT NOT NULL,
  value       REAL NOT NULL,
  unit        TEXT NOT NULL,
  conditions  TEXT NOT NULL DEFAULT '{}',
  source      TEXT NOT NULL,
  added_by    TEXT NOT NULL,
  name        TEXT,
  added_at    TEXT DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (material_id, property, conditions)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

# Seed set. Sources were read by a lookup pass on 2026-11-23; anything that
# could not be verified on a fetched page says so in its source string rather
# than pretending to a citation. Imperial values were converted to SI.
NBM_C360 = "NBM Metals C36000 datasheet, https://cdn.shopify.com/s/files/1/0704/4335/files/NBM-Metals-C36000.pdf (68 F; converted from imperial)"
SMITH_304 = "Smith Metal 304/304L datasheet, https://www.smithmetal.com/pdf/stainless/304-304l-stainless.pdf"
ASM_6061 = "Aerospace Specification Metals 6061-T6 datasheet (Aluminum Association typicals), https://www.aerospacemetals.com/wp-content/uploads/2023/06/Aluminum-6061-T6-6061-T651.pdf"
NB_C110 = "National Bronze C11000 datasheet, https://www.nationalbronze.com/pdfs/C11000.pdf (68 F; converted from imperial)"
INCROPERA_A4 = "Incropera et al., Fundamentals of Heat and Mass Transfer, Table A.4, air at 300 K (from memory of the table; not checked against a page)"
INCROPERA_A1 = "Incropera et al., Fundamentals of Heat and Mass Transfer, Table A.1, AISI 304 at 300 K (from memory of the table; not checked against a page)"
POWERTEC_ABS = "Powertec ABS technical page (generic MatWeb-style entry), https://portal.powertec.com.au/technical-library/manufacturing/materials/abs-plastic"
IOFFE_SI = "Ioffe Institute NSM archive, Si thermal properties, https://www.ioffe.ru/SVA/NSM/Semicond/Si/thermal.html (300 K)"
IOFFE_SI_B = "Ioffe Institute NSM archive, Si basic parameters, https://www.ioffe.ru/SVA/NSM/Semicond/Si/basic.html"
GAPPAD = "Bergquist Gap Pad 3000S30 datasheet (ASTM D5470 / D792), https://static.rapidonline.com/pdf/38-1030e.pdf"
UNVERIFIED = "UNVERIFIED typical handbook value; no fetched source confirmed it. Replace via research agent."

RT = {"T": "293 K"}
SEED = [
    # brass C36000
    ("brass-c360", "solid", "Free-cutting brass C36000", "rho", 8500, "kg/m**3", RT, NBM_C360),
    ("brass-c360", "solid", None, "cp", 377, "J/(kg*K)", RT, NBM_C360),
    ("brass-c360", "solid", None, "k", 116, "W/(m*K)", RT, NBM_C360),
    ("brass-c360", "solid", None, "E", 96.5e9, "Pa", RT, NBM_C360),
    ("brass-c360", "solid", None, "alpha", 20.5e-6, "1/K", {"T": "293-373 K"}, NBM_C360),
    ("brass-c360", "solid", None, "nu", 0.31, "", RT, UNVERIFIED),
    # stainless 304
    ("steel-304", "solid", "Stainless steel AISI 304", "rho", 8000, "kg/m**3", RT, SMITH_304 + " (printed as '8.00 kg/m3', a unit typo for g/cm3)"),
    ("steel-304", "solid", None, "k", 16.2, "W/(m*K)", RT, SMITH_304),
    ("steel-304", "solid", None, "E", 193e9, "Pa", RT, SMITH_304),
    ("steel-304", "solid", None, "alpha", 17.2e-6, "1/K", RT, SMITH_304),
    ("steel-304", "solid", None, "cp", 477, "J/(kg*K)", {"T": "300 K"}, INCROPERA_A1),
    ("steel-304", "solid", None, "nu", 0.29, "", RT, UNVERIFIED),
    # aluminium 6061-T6
    ("al-6061-t6", "solid", "Aluminium 6061-T6", "rho", 2700, "kg/m**3", RT, ASM_6061),
    ("al-6061-t6", "solid", None, "cp", 896, "J/(kg*K)", RT, ASM_6061),
    ("al-6061-t6", "solid", None, "k", 167, "W/(m*K)", {"T": "298 K"}, ASM_6061),
    ("al-6061-t6", "solid", None, "E", 68.9e9, "Pa", RT, ASM_6061),
    ("al-6061-t6", "solid", None, "nu", 0.33, "", RT, ASM_6061 + " ('estimated from trends in similar Al alloys')"),
    ("al-6061-t6", "solid", None, "alpha", 23.6e-6, "1/K", {"T": "293-373 K"}, ASM_6061),
    # copper C11000
    ("copper-c110", "solid", "Copper C11000 (ETP)", "rho", 8910, "kg/m**3", RT, NB_C110),
    ("copper-c110", "solid", None, "cp", 385, "J/(kg*K)", RT, NB_C110),
    ("copper-c110", "solid", None, "k", 391, "W/(m*K)", RT, NB_C110),
    ("copper-c110", "solid", None, "E", 117e9, "Pa", RT, NB_C110),
    ("copper-c110", "solid", None, "alpha", 16.9e-6, "1/K", {"T": "293-373 K"}, NB_C110),
    ("copper-c110", "solid", None, "nu", 0.34, "", RT, UNVERIFIED),
    # air
    ("air", "fluid", "Air, 1 atm", "rho", 1.1614, "kg/m**3", {"T": "300 K", "p": "1 atm"}, INCROPERA_A4),
    ("air", "fluid", None, "cp", 1007, "J/(kg*K)", {"T": "300 K", "p": "1 atm"}, INCROPERA_A4),
    ("air", "fluid", None, "k", 0.0263, "W/(m*K)", {"T": "300 K", "p": "1 atm"}, INCROPERA_A4),
    ("air", "fluid", None, "mu", 184.6e-7, "Pa*s", {"T": "300 K", "p": "1 atm"}, INCROPERA_A4),
    # ABS
    ("abs", "solid", "ABS, generic injection moulded", "cp", 2050, "J/(kg*K)", {}, POWERTEC_ABS),
    ("abs", "solid", None, "k", 0.158, "W/(m*K)", {}, POWERTEC_ABS),
    ("abs", "solid", None, "E", 2.30e9, "Pa", {}, POWERTEC_ABS),
    ("abs", "solid", None, "rho", 1050, "kg/m**3", {}, UNVERIFIED + " (grades span about 1030-1100)"),
    ("abs", "solid", None, "nu", 0.35, "", {}, UNVERIFIED),
    # silicon
    ("silicon", "solid", "Silicon (crystalline)", "k", 130, "W/(m*K)", {"T": "300 K"}, IOFFE_SI),
    ("silicon", "solid", None, "cp", 700, "J/(kg*K)", {"T": "300 K"}, IOFFE_SI),
    ("silicon", "solid", None, "rho", 2329, "kg/m**3", {"T": "300 K"}, IOFFE_SI_B),
    # thermal interface pad
    ("gap-pad-3000s30", "solid", "Bergquist Gap Pad 3000S30 thermal pad", "k", 3.0, "W/(m*K)", {}, GAPPAD),
    ("gap-pad-3000s30", "solid", None, "rho", 3200, "kg/m**3", {}, GAPPAD),
]

# Surface conditions (contract section 51.2, kind "surface"): friction for anvil-motion. One page, read
# 2026-11-24 from its raw HTML (static column, then kinetic): The Engineering ToolBox. ET gives no test
# method and no underlying citation for its rows; each source string quotes the row it came from. Ranges
# are stored as _low/_high; the single mu_static of a range is their midpoint and says so. A value ET
# does not give is absent, never filled in.
ET_FRICTION = ("The Engineering ToolBox, Friction and Friction Coefficients, "
               "https://www.engineeringtoolbox.com/friction-coefficients-d_778.html (read 2026-11-24; ET cites "
               "no test method or underlying source)")


def _et(row: str) -> str:
    return f"{ET_FRICTION}; row '{row}'"


# Primary sources found by `anvil research` (anvil-ba's research agent) on 2026-11-24 and spot-checked
# by hand (the PLA value against the paper's own Table 3). Each source quotes what it rests on.
_PRIMARY = [
    ("pla-on-steel-dry", "PLA (FDM, 100 % infill) on 100Cr6 steel, dry", "mu_kinetic", 0.437,
     "Braileanu et al., Polymers 2025, 17(15):2159, doi:10.3390/polym17152159, "
     "https://pmc.ncbi.nlm.nih.gov/articles/PMC12349581/, Table 3, 100 % infill: '0.437 +- 0.020' "
     "(average COF). Ball-on-disc to ASTM G99-17, 6 mm 100Cr6 ball, 5 N, 150 mm/s, 300 m, 24 C, ~50 % RH, "
     "'no lubricant was introduced'. Kinetic only; the same table gives 0.108 at 90 % infill and has an "
     "inconsistent 50 % row (max 0.166 below its 0.433 average)."),
    ("abs-on-steel-dry", "ABS (FDM, unfilled) on EN 24 steel, dry", "mu_kinetic", 0.65,
     "Keshavamurthy et al., Polymers 2021, 13(17):2905, https://pmc.ncbi.nlm.nih.gov/articles/PMC8434245, "
     "section 3.1 and Conclusions: 'The coefficient of friction is lowered from 0.65 to 0.22 as a result of "
     "the 5 wt% graphite powder composition' (0.65 = unfilled ABS). Pin-on-disc to ASTM G99, tests at 5-20 N "
     "and 0.262-1.05 m/s; the paper does not tie 0.65 to one load or speed. Kinetic only."),
    ("steel-on-steel-oil-unspecified", "Steel on steel, oil (type not stated)", "mu_static", 0.16,
     "Machinery's Handbook 31st ed., p. 184, https://online.flippingbook.com/view/954192180/184, text under "
     "Table 1, after Bowden & Tabor, The Friction and Lubrication of Solids Vol. 1 (1950): 'with oil "
     "lubrication, the value will drop from 0.16 to 0.03'. Oil type, load and finish not given."),
    ("steel-on-steel-oil-unspecified", None, "mu_kinetic", 0.03,
     "Machinery's Handbook 31st ed., p. 184 (as above): 'Typically, the steel-on-steel static coefficient of "
     "0.8 unlubricated will drop to 0.4 when sliding has been initiated; with oil lubrication, the value will "
     "drop from 0.16 to 0.03'."),
]
for _mid, _name, _p, _v, _src in _PRIMARY:
    SEED.append((_mid, "surface", _name, _p, _v, "", {}, _src))

_SURF = [
    ("steel-on-steel-dry", "Steel on steel, clean and dry", "Steel | Steel | Clean and Dry | 0.5 - 0.8 | 0.42",
     {"mu_static_low": 0.5, "mu_static_high": 0.8, "mu_static": 0.65, "mu_kinetic": 0.42}),
    ("steel-on-steel-greased", "Steel on steel, greased (grease type not stated)", "Steel | Steel | Grease | 0.16",
     {"mu_static": 0.16}),
    ("steel-on-steel-oiled", "Steel on steel, light mineral oil", "Steel | Steel | Light mineral oil | 0.23",
     {"mu_static": 0.23}),
    ("steel-on-steel-castor-oil", "Steel on steel, castor oil", "Steel | Steel | Castor oil | 0.15 | 0.081",
     {"mu_static": 0.15, "mu_kinetic": 0.081}),
    ("aluminium-on-mild-steel-dry", "Aluminium on mild steel, clean and dry",
     "Aluminum | Mild Steel | Clean and Dry | 0.61 | 0.47", {"mu_static": 0.61, "mu_kinetic": 0.47}),
    ("brass-on-steel-dry", "Brass on steel, clean and dry", "Brass | Steel | Clean and Dry | 0.51 | 0.44",
     {"mu_static": 0.51, "mu_kinetic": 0.44}),
    ("brass-on-steel-greased", "Brass on steel, greased", "Brass | Steel | Grease | 0.19", {"mu_static": 0.19}),
    ("brass-on-steel-castor-oil", "Brass on steel, castor oil", "Brass | Steel | Castor oil | 0.11",
     {"mu_static": 0.11}),
    ("bronze-on-steel-greased", "Bronze on steel, greased", "Bronze | Steel | Grease | 0.16", {"mu_static": 0.16}),
    ("nylon-on-steel-dry", "Nylon on steel, clean and dry", "Nylon | Steel | Clean and Dry | 0.4",
     {"mu_static": 0.4}),
    ("ptfe-on-steel-dry", "PTFE on steel, clean and dry", "Polytetrafluoroethylene (PTFE) | Steel | Clean and Dry | 0.05 - 0.2",
     {"mu_static_low": 0.05, "mu_static_high": 0.2, "mu_static": 0.125}),
]
for _mid, _name, _row, _props in _SURF:
    _first = True
    for _p, _v in _props.items():
        _src = _et(_row)
        if _p == "mu_static" and "mu_static_low" in _props:
            _src += " (mu_static is the midpoint of the range, derived here, not published)"
        SEED.append((_mid, "surface", _name if _first else None, _p, _v, "", {}, _src))
        _first = False

SEED_VERSION = "4"


def data_dir() -> Path:
    """$ANVIL_DATA, else ${XDG_DATA_HOME:-~/.local/share}/anvil. Never inside the
    checkout: an installed tool's update/remove must not touch user data."""
    d = os.environ.get("ANVIL_DATA")
    if d:
        p = Path(d)
    else:
        xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        p = Path(xdg) / "anvil"
    p.mkdir(parents=True, exist_ok=True)
    return p


class MaterialsDB:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else data_dir() / "materials.db"
        self._lock = threading.Lock()
        # several engines (and the research agent) write one database at once: WAL lets readers proceed
        # during a write, and a 30 s busy timeout makes a writer wait for another instead of failing
        # "database is locked" (Python's default is 5 s)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30.0)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._seed()

    def _seed(self):
        cur = self.conn.execute("SELECT value FROM meta WHERE key='seed_version'").fetchone()
        if cur and cur[0] == SEED_VERSION:
            return
        names = {}
        with self.conn:
            for mid, kind, name, prop, val, unit, cond, src in SEED:
                if name:
                    names[mid] = name
                # seed rows never overwrite research/user rows
                self.conn.execute(
                    "INSERT INTO properties(material_id,kind,property,value,unit,conditions,source,added_by,name) "
                    "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(material_id,property,conditions) DO UPDATE SET "
                    "value=excluded.value, unit=excluded.unit, source=excluded.source, name=excluded.name "
                    "WHERE properties.added_by='seed'",
                    (mid, kind, prop, val, unit, json.dumps(cond, sort_keys=True), src, "seed", names.get(mid)))
            self.conn.execute("INSERT OR REPLACE INTO meta VALUES('seed_version', ?)", (SEED_VERSION,))

    def _rows(self, mid):
        return self.conn.execute("SELECT rowid AS row_id, * FROM properties WHERE material_id=? "
                                 "ORDER BY property, rowid", (mid,)).fetchall()

    @staticmethod
    def _entry(r) -> dict:
        return {"row_id": r["row_id"], "value": r["value"], "unit": r["unit"],
                "conditions": json.loads(r["conditions"]), "source": r["source"], "added_by": r["added_by"]}

    @staticmethod
    def _choose(rows: list[dict], conditions: dict | None = None) -> dict:
        """Default row (contract section 17): the row whose conditions match the
        study's stated conditions best (more matching keys; numeric ones by
        nearest value), then the newest non-seed row, then the newest seed row."""
        def recency(r):
            return (r["added_by"] != "seed", r["row_id"])

        if conditions:
            def score(r):
                hits, dist = 0, 0.0
                for k, want in conditions.items():
                    have = (r["conditions"] or {}).get(k)
                    if have is None:
                        continue
                    try:
                        qw, qh = Q_(str(want)), Q_(str(have))
                        if qw.dimensionality == qh.dimensionality and not qw.dimensionless:
                            hits += 1
                            a, b = qw.to_base_units().magnitude, qh.to_base_units().magnitude
                            dist += abs(a - b) / max(abs(a), 1e-300)
                            continue
                    except Exception:
                        pass
                    if str(want).strip().lower() == str(have).strip().lower():
                        hits += 1
                return (hits, -dist)
            best = max(score(r) for r in rows)
            if best[0] > 0:
                return max((r for r in rows if score(r) == best), key=recency)
        return max(rows, key=recency)

    def get(self, mid: str, all_rows: bool = False) -> dict | None:
        if mid.startswith("species:"):
            return species(mid.split(":", 1)[1])
        rows = self._rows(mid)
        if not rows:
            return None
        by: dict[str, list] = {}
        for r in rows:
            by.setdefault(r["property"], []).append(self._entry(r))
        props = {k: (v if all_rows else self._choose(v)) for k, v in by.items()}
        name = next((r["name"] for r in rows if r["name"]), mid)
        return {"id": mid, "name": name, "kind": rows[0]["kind"], "properties": props}

    def prop_rows(self, mid: str, prop: str) -> list[dict]:
        if mid.startswith("species:"):
            rec = self.prop(mid, prop)
            return [rec] if rec else []
        return [self._entry(r) for r in self._rows(mid) if r["property"] == prop]

    def prop(self, mid: str, prop: str, row_id: int | None = None, conditions: dict | None = None) -> dict | None:
        if mid.startswith("species:"):
            m = species(mid.split(":", 1)[1])
            return m["properties"].get(prop) if m else None
        rows = self.prop_rows(mid, prop)
        if not rows:
            return None
        if row_id is not None:
            return next((r for r in rows if r["row_id"] == row_id), None)
        return self._choose(rows, conditions)

    def search(self, q: str = "") -> list[dict]:
        like = f"%{q}%"
        rows = self.conn.execute(
            "SELECT material_id, kind, MAX(name) AS name, COUNT(*) AS n FROM properties "
            "WHERE material_id LIKE ? OR name LIKE ? OR property = ? GROUP BY material_id, kind ORDER BY material_id",
            (like, like, q)).fetchall()
        out = [{"id": r["material_id"], "kind": r["kind"], "name": r["name"] or r["material_id"], "properties": r["n"]}
               for r in rows]
        if q:
            out += species_search(q)
        return out

    def put(self, rec: dict) -> dict:
        need = ("material_id", "property", "value", "unit", "source")
        # "" is a valid unit (dimensionless, as the seed rows use it); only a missing unit is an error
        miss = [k for k in need if k not in rec or rec[k] is None or (rec[k] == "" and k != "unit")]
        if miss:
            raise ValueError(f"materials.put needs {', '.join(miss)}")
        try:
            Q_(1, rec["unit"])
        except Exception as e:
            raise ValueError(f"bad unit {rec['unit']!r}: {e}") from e
        with self._lock, self.conn:
            cur = self.conn.execute(
                "INSERT OR REPLACE INTO properties(material_id,kind,property,value,unit,conditions,source,added_by,name) "
                "VALUES(?,?,?,?,?,?,?,?,?)",
                (rec["material_id"], rec.get("kind", "solid"), rec["property"], float(rec["value"]), rec["unit"],
                 json.dumps(rec.get("conditions", {}), sort_keys=True), rec["source"],
                 rec.get("added_by", "user"), rec.get("name")))
        return {"row_id": cur.lastrowid}


# ------------------------------------------------------------------ Cantera

_CT_FILES = ("gri30.yaml", "nasa_gas.yaml")
_ct_cache: dict = {}


def _species_list():
    if "all" not in _ct_cache:
        import ruamel.yaml  # noqa: F401  (see species())
        import cantera as ct

        allsp = []
        for f in _CT_FILES:
            try:
                for s in ct.Species.list_from_file(f):
                    allsp.append((f, s))
            except Exception:
                continue
        _ct_cache["all"] = allsp
    return _ct_cache["all"]


def _find_species(name: str):
    nl = name.lower()
    for f, s in _species_list():
        parts = [p.lower() for p in s.name.split(",")]
        if s.name.lower() == nl or nl in parts[1:]:
            return f, s
    by_formula = [(f, s) for f, s in _species_list() if s.name.split(",")[0].lower() == nl]
    names = sorted({s.name for _, s in by_formula})
    if len(names) > 1:
        # e.g. C4H10 is both n-butane and isobutane in nasa_gas.yaml: never pick silently
        raise LookupError(f"species {name!r} is ambiguous: " + ", ".join(f"species:{n}" for n in names))
    return by_formula[0] if by_formula else None


def species(name: str, T: float = 298.15) -> dict | None:
    """Thermo of one species from Cantera's bundled data (ideal gas, 1 atm)."""
    import ruamel.yaml  # noqa: F401  cantera 3.2.0 segfaults when it is the first extension imported
    import cantera as ct

    hit = _find_species(name)
    if hit is None:
        return None
    f, s = hit
    gas = ct.Solution(thermo="ideal-gas", species=[s])
    gas.TP = T, ct.one_atm
    src = f"Cantera {ct.__version__} bundled {f}, species {s.name!r}"
    cond = {"T": f"{T} K", "p": "1 atm"}
    props = {
        "M": {"value": gas.mean_molecular_weight / 1000.0, "unit": "kg/mol", "conditions": {}, "source": src},
        "cp": {"value": gas.cp_mass, "unit": "J/(kg*K)", "conditions": cond, "source": src},
        "cp_mole": {"value": gas.cp_mole / 1000.0, "unit": "J/(mol*K)", "conditions": cond, "source": src},
        "h": {"value": gas.enthalpy_mass, "unit": "J/kg", "conditions": cond, "source": src + " (standard enthalpy; equals formation enthalpy at 298.15 K)"},
        "h_mole": {"value": gas.enthalpy_mole / 1000.0, "unit": "J/mol", "conditions": cond, "source": src},
        "s": {"value": gas.entropy_mass, "unit": "J/(kg*K)", "conditions": cond, "source": src},
        "rho": {"value": gas.density, "unit": "kg/m**3", "conditions": cond, "source": src + " (ideal gas)"},
    }
    return {"id": f"species:{name}", "name": s.name, "kind": "species", "composition": dict(s.composition),
            "properties": props}


def species_search(q: str) -> list[dict]:
    ql = q.lower()
    out = []
    for f, s in _species_list():
        if ql in s.name.lower():
            out.append({"id": f"species:{s.name}", "kind": "species", "name": s.name, "source": f})
        if len(out) >= 20:
            break
    return out


def prop_si(rec: dict) -> float:
    return si(f"{rec['value']} {rec['unit']}" if rec["unit"] else rec["value"])


__all__ = ["MaterialsDB", "species", "prop_si", "data_dir", "UnitError"]
