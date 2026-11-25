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
CREATE TABLE IF NOT EXISTS material_class (
  material_id TEXT PRIMARY KEY,
  class       TEXT NOT NULL,
  source      TEXT NOT NULL,
  added_by    TEXT NOT NULL
);
"""

# What a material IS, for routing a part to a process (exo-trial M22: an aluminium slot was routed to the FDM
# printer, PETG plates to bar stock). A fact about the material, kept beside its property rows.
CLASSES = ("metal", "polymer", "elastomer", "composite", "ceramic", "semiconductor", "fluid")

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

# FDM printing plastics (exo-trial M2), found by `anvil research` on 2026-11-26 from Polymaker's technical
# data sheets (and Stratasys for ASA). Mechanical rows come in pairs by print orientation (X-Y, Z), as the
# sheets give them; conditions keep orientation, infill, temperatures and test method. The PLA and PETG values
# were checked against the pages by hand (14 of 14 match). The sheets call these typical values, not for
# design. Carbon-filled nylons (PA-CF) followed once research could read PDFs: see _PACF below.
_FDM = [
    ('abs-fdm', 'solid', 'ABS, FDM (Polymaker PolyLite ABS)', 'E', 2246.6, 'MPa', {'bed_T': '90 degC', 'chamber_T': '90 degC', 'fan': 'off', 'grade': 'Polymaker PolyLite ABS', 'infill': '100%', 'method': 'ISO 527, GB/T 1040', 'nozzle_T': '260 degC', 'orientation': 'X-Y (in-plane direction, as labelled by the source)', 'shells': '2', 'std_dev': '58.2 MPa', 'top_bottom_layers': '3'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-abs (TDS V5.4, Mechanical: Young's modulus (X-Y) 2246.6 ± 58.2 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)"),
    ('abs-fdm', 'solid', None, 'E', 2080.9, 'MPa', {'bed_T': '90 degC', 'chamber_T': '90 degC', 'fan': 'off', 'grade': 'Polymaker PolyLite ABS', 'infill': '100%', 'method': 'ISO 527, GB/T 1040', 'nozzle_T': '260 degC', 'orientation': 'Z (build direction / upright, as labelled by the source)', 'shells': '2', 'std_dev': '92.7 MPa', 'top_bottom_layers': '3'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-abs (TDS V5.4, Mechanical: Young's modulus (Z) 2080.9 ± 92.7 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)"),
    ('abs-fdm', 'solid', None, 'Tg', 101.0, 'degC', {'grade': 'Polymaker PolyLite ABS', 'method': 'DSC, 10 °C/min', 'property_meaning': 'glass transition temperature'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-abs (TDS V5.4, Thermal: Glass transition temperature 101 ℃) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('abs-fdm', 'solid', None, 'elongation_break', 17.9, 'percent', {'bed_T': '90 degC', 'chamber_T': '90 degC', 'fan': 'off', 'grade': 'Polymaker PolyLite ABS', 'infill': '100%', 'method': 'ISO 527, GB/T 1040', 'nozzle_T': '260 degC', 'orientation': 'X-Y (as labelled by the source)', 'property_meaning': 'tensile elongation at break', 'shells': '2', 'std_dev': '1.3 %', 'top_bottom_layers': '3'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-abs (TDS V5.4, Mechanical: Elongation at break (X-Y) 17.9 ± 1.3 %) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('abs-fdm', 'solid', None, 'elongation_break', 3.1, 'percent', {'bed_T': '90 degC', 'chamber_T': '90 degC', 'fan': 'off', 'grade': 'Polymaker PolyLite ABS', 'infill': '100%', 'method': 'ISO 527, GB/T 1040', 'nozzle_T': '260 degC', 'orientation': 'Z (build direction / upright, as labelled by the source)', 'property_meaning': 'tensile elongation at break', 'shells': '2', 'std_dev': '0.3 %', 'top_bottom_layers': '3'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-abs (TDS V5.4, Mechanical: Elongation at break (Z) 3.1 ± 0.3 %) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('abs-fdm', 'solid', None, 'hdt', 100.0, 'degC', {'grade': 'Polymaker PolyLite ABS', 'load': '0.45 MPa', 'method': 'ISO 75', 'property_meaning': 'heat deflection temperature', 'specimen_note': 'the source gives no specimen orientation for HDT; its printed specimens use 100% infill'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-abs (TDS V5.4, Thermal: Heat deflection temperature ISO 75 0.45MPa 100℃) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('abs-fdm', 'solid', None, 'hdt', 98.0, 'degC', {'grade': 'Polymaker PolyLite ABS', 'load': '1.8 MPa', 'method': 'ISO 75', 'property_meaning': 'heat deflection temperature', 'specimen_note': 'the source gives no specimen orientation for HDT; its printed specimens use 100% infill'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-abs (TDS V5.4, Thermal: Heat deflection temperature ISO 75 1.8MPa 98℃) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('abs-fdm', 'solid', None, 'rho', 1.12, 'g/cm**3', {'T': '23 degC', 'basis': 'filament material density (not a printed-part density, so it does not include voids or infill)', 'grade': 'Polymaker PolyLite ABS', 'method': 'ISO 1183, GB/T 1033'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-abs (Polymaker PolyLite ABS TDS V5.4, Physical properties: Density 1.12 g/cm3 at 23 °C) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('abs-fdm', 'solid', None, 'sigma_uts', 33.4, 'MPa', {'bed_T': '90 degC', 'caveat': "the source has two rows labelled 'Tensile strength (X-Y)': 33.4 ± 0.6 MPa and 29.7 ± 0.3 MPa. The second matches the Z row exactly, so it is probably a labelling error, but this is not certain", 'chamber_T': '90 degC', 'fan': 'off', 'grade': 'Polymaker PolyLite ABS', 'infill': '100%', 'method': 'ISO 527, GB/T 1040', 'nozzle_T': '260 degC', 'orientation': 'X-Y (as labelled by the source)', 'property_meaning': 'tensile strength (ultimate)', 'shells': '2', 'std_dev': '0.6 MPa', 'top_bottom_layers': '3'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-abs (TDS V5.4, Mechanical: Tensile strength (X-Y) 33.4 ± 0.6 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('abs-fdm', 'solid', None, 'sigma_uts', 29.7, 'MPa', {'bed_T': '90 degC', 'chamber_T': '90 degC', 'fan': 'off', 'grade': 'Polymaker PolyLite ABS', 'infill': '100%', 'method': 'ISO 527, GB/T 1040', 'nozzle_T': '260 degC', 'orientation': 'Z (build direction / upright, as labelled by the source)', 'property_meaning': 'tensile strength (ultimate)', 'shells': '2', 'std_dev': '0.3 MPa', 'top_bottom_layers': '3'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-abs (TDS V5.4, Mechanical: Tensile strength (Z) 29.7 ± 0.3 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('asa-fdm', 'solid', 'ASA, FDM (Polymaker PolyLite ASA; Stratasys ASA)', 'E', 2379.0, 'MPa', {'infill': '100 %', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y (flat)', 'print': '260 degC nozzle, 90 degC bed, 90 degC environment, fan off', 'product': 'Polymaker PolyLite ASA', 'scatter': '+/- 157 MPa', 'shells': '2', 'top_bottom_layers': '3'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-asa (Mechanical properties: Young's modulus X-Y 2379 +/- 157 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)"),
    ('asa-fdm', 'solid', None, 'E', 1965.0, 'MPa', {'infill': '100 %', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z (upright)', 'print': '260 degC nozzle, 90 degC bed, 90 degC environment, fan off', 'product': 'Polymaker PolyLite ASA', 'scatter': '+/- 136 MPa', 'shells': '2', 'top_bottom_layers': '3'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-asa (Mechanical properties: Young's modulus Z 1965 +/- 136 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)"),
    ('asa-fdm', 'solid', None, 'Tg', 98.0, 'degC', {'meaning': 'glass transition temperature', 'method': 'DSC, 10 degC/min', 'product': 'Polymaker PolyLite ASA'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-asa (Thermal properties: Glass transition temperature 98 degC, DSC 10 degC/min) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('asa-fdm', 'solid', None, 'elongation_break', 6.7, 'percent', {'infill': '100 %', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y (flat)', 'print': '260 degC nozzle, 90 degC bed, 90 degC environment, fan off', 'product': 'Polymaker PolyLite ASA', 'scatter': '+/- 0.6 %', 'shells': '2', 'top_bottom_layers': '3'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-asa (Mechanical properties: Elongation at break X-Y 6.7 +/- 0.6 %) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('asa-fdm', 'solid', None, 'elongation_break', 1.65, 'percent', {'infill': '100 %', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z (upright)', 'print': '260 degC nozzle, 90 degC bed, 90 degC environment, fan off', 'product': 'Polymaker PolyLite ASA', 'scatter': '+/- 0.2 %', 'shells': '2', 'top_bottom_layers': '3'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-asa (Mechanical properties: Elongation at break Z 1.65 +/- 0.2 %) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('asa-fdm', 'solid', None, 'elongation_break', 9.0, 'percent', {'infill': 'not stated on page', 'meaning': 'elongation at break', 'method': 'not stated on page', 'orientation': 'not stated on page', 'product': 'Stratasys FDM ASA'},
     'https://www.stratasys.com/en/materials/materials-catalog/fdm-materials/asa/ (Stratasys ASA catalogue page, property comparison: Elongation at break 9%) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('asa-fdm', 'solid', None, 'hdt', 103.0, 'degC', {'load': '0.45 MPa', 'meaning': 'heat deflection temperature', 'method': 'ISO 75', 'product': 'Polymaker PolyLite ASA', 'specimen': 'printed per TDS specimen settings (100 % infill); orientation not stated'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-asa (Thermal properties: HDT 0.45 MPa, ISO 75, 103 degC) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('asa-fdm', 'solid', None, 'hdt', 100.0, 'degC', {'load': '1.8 MPa', 'meaning': 'heat deflection temperature', 'method': 'ISO 75', 'product': 'Polymaker PolyLite ASA', 'specimen': 'printed per TDS specimen settings (100 % infill); orientation not stated'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-asa (Thermal properties: HDT 1.8 MPa, ISO 75, 100 degC) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('asa-fdm', 'solid', None, 'rho', 1130.0, 'kg/m**3', {'T': '23 degC', 'basis': '1.13 g/cm3 as stated', 'method': 'ISO 1183 / GB/T 1033', 'state': 'filament (Polymaker PolyLite ASA)'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-asa (Polymaker PolyLite ASA TDS, Physical properties: Density 1.13 g/cm3 at 23 degC) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('asa-fdm', 'solid', None, 'sigma_uts', 43.8, 'MPa', {'infill': '100 %', 'meaning': 'tensile strength (ultimate)', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y (flat)', 'print': '260 degC nozzle, 90 degC bed, 90 degC environment, fan off', 'product': 'Polymaker PolyLite ASA', 'scatter': '+/- 0.8 MPa', 'shells': '2', 'top_bottom_layers': '3'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-asa (Mechanical properties: Tensile strength X-Y 43.8 +/- 0.8 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('asa-fdm', 'solid', None, 'sigma_uts', 32.0, 'MPa', {'infill': '100 %', 'meaning': 'tensile strength (ultimate)', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z (upright)', 'print': '260 degC nozzle, 90 degC bed, 90 degC environment, fan off', 'product': 'Polymaker PolyLite ASA', 'scatter': '+/- 1.8 MPa', 'shells': '2', 'top_bottom_layers': '3'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/abs-asa/polylite-tm-asa (Mechanical properties: Tensile strength Z 32 +/- 1.8 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('asa-fdm', 'solid', None, 'sigma_uts', 33.0, 'MPa', {'infill': 'not stated on page', 'meaning': 'ultimate tensile strength', 'method': 'not stated on page', 'orientation': 'not stated on page', 'product': 'Stratasys FDM ASA'},
     'https://www.stratasys.com/en/materials/materials-catalog/fdm-materials/asa/ (Stratasys ASA catalogue page, property comparison: Ultimate tensile strength 33 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pa-copa-fdm', 'solid', 'Nylon PA6/66 copolymer, FDM (Polymaker PolyMide CoPA)', 'E', 2703.0, 'MPa', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y test direction (in-plane); build orientation of specimen not stated', 'scatter': '+/- 259 MPa', 'specimen': 'FDM printed, 100% infill, 2 shells, 3 top/bottom layers, nozzle 260 degC, bed 50 degC, fan off', 'state': 'dry: annealed 80 degC 6 h, dried 48 h'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, mechanical properties dry, Young's modulus X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26)"),
    ('pa-copa-fdm', 'solid', None, 'E', 724.0, 'MPa', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y test direction; build orientation not stated', 'scatter': '+/- 61 MPa', 'specimen': 'FDM printed, 100% infill, 2 shells, 3 top/bottom layers', 'state': 'wet: annealed 80 degC 6 h then water 60 degC 48 h, 6.16 % moisture'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, mechanical properties wet, Young's modulus X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26)"),
    ('pa-copa-fdm', 'solid', None, 'E', 2209.0, 'MPa', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z test direction (across layers); build orientation of specimen not stated', 'scatter': '+/- 59 MPa', 'specimen': 'FDM printed, 100% infill, 2 shells, 3 top/bottom layers, nozzle 260 degC, bed 50 degC, fan off', 'state': 'dry: annealed 80 degC 6 h, dried 48 h'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, mechanical properties dry, Young's modulus Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26)"),
    ('pa-copa-fdm', 'solid', None, 'E', 660.0, 'MPa', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z test direction; build orientation not stated', 'scatter': '+/- 29 MPa', 'specimen': 'FDM printed, 100% infill, 2 shells, 3 top/bottom layers', 'state': 'wet: annealed 80 degC 6 h then water 60 degC 48 h, 6.16 % moisture'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, mechanical properties wet, Young's modulus Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26)"),
    ('pa-copa-fdm', 'solid', None, 'elongation_break', 12.7, 'percent', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y test direction; build orientation not stated', 'scatter': '+/- 2.1 %', 'specimen': 'FDM printed, 100% infill', 'state': 'dry: annealed 80 degC 6 h, dried 48 h'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, mechanical properties dry, elongation at break X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pa-copa-fdm', 'solid', None, 'elongation_break', 13.2, 'percent', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y test direction; build orientation not stated', 'scatter': '+/- 2.3 %', 'specimen': 'FDM printed, 100% infill', 'state': 'wet: water 60 degC 48 h, 6.16 % moisture'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, mechanical properties wet, elongation at break X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pa-copa-fdm', 'solid', None, 'elongation_break', 1.3, 'percent', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z test direction; build orientation not stated', 'scatter': '+/- 0.1 %', 'specimen': 'FDM printed, 100% infill', 'state': 'dry: annealed 80 degC 6 h, dried 48 h'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, mechanical properties dry, elongation at break Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pa-copa-fdm', 'solid', None, 'elongation_break', 1.7, 'percent', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z test direction; build orientation not stated', 'scatter': '+/- 0.2 %', 'specimen': 'FDM printed, 100% infill', 'state': 'wet: water 60 degC 48 h, 6.16 % moisture'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, mechanical properties wet, elongation at break Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pa-copa-fdm', 'solid', None, 'hdt', 111.0, 'degC', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'load': '0.45 MPa', 'meaning': 'heat deflection temperature', 'method': 'ISO 75', 'specimen': 'preparation/orientation not stated in TDS'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, thermal properties, HDT 0.45 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pa-copa-fdm', 'solid', None, 'hdt', 70.0, 'degC', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'load': '1.8 MPa', 'meaning': 'heat deflection temperature', 'method': 'ISO 75', 'specimen': 'preparation/orientation not stated in TDS'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, thermal properties, HDT 1.8 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pa-copa-fdm', 'solid', None, 'rho', 1.12, 'g/cm**3', {'T': '23 degC', 'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'method': 'ISO 1183 / GB/T 1033', 'specimen': 'material density; TDS does not say printed parts (a printed part with voids is lower)'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, physical properties, density) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pa-copa-fdm', 'solid', None, 'sigma_uts', 34.3, 'MPa', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'meaning': 'tensile strength (ultimate)', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y test direction; build orientation not stated', 'scatter': '+/- 2.5 MPa', 'specimen': 'FDM printed, 100% infill', 'state': 'wet: water 60 degC 48 h, 6.16 % moisture'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, mechanical properties wet, tensile strength X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pa-copa-fdm', 'solid', None, 'sigma_uts', 13.7, 'MPa', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'meaning': 'tensile strength (ultimate)', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z test direction; build orientation not stated', 'scatter': '+/- 1.2 MPa', 'specimen': 'FDM printed, 100% infill', 'state': 'wet: water 60 degC 48 h, 6.16 % moisture'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, mechanical properties wet, tensile strength Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pa-copa-fdm', 'solid', None, 'sigma_uts', 78.0, 'MPa', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'meaning': 'tensile strength (ultimate); no separate yield value given', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y test direction; build orientation not stated', 'scatter': '+/- 0.7 MPa', 'specimen': 'FDM printed, 100% infill, 2 shells, 3 top/bottom layers', 'state': 'dry: annealed 80 degC 6 h, dried 48 h'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, mechanical properties dry, tensile strength X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pa-copa-fdm', 'solid', None, 'sigma_uts', 45.8, 'MPa', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'meaning': 'tensile strength (ultimate); no separate yield value given', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z test direction; build orientation not stated', 'scatter': '+/- 1.5 MPa', 'specimen': 'FDM printed, 100% infill, 2 shells, 3 top/bottom layers', 'state': 'dry: annealed 80 degC 6 h, dried 48 h'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, mechanical properties dry, tensile strength Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pa-copa-fdm', 'solid', None, 'Tg', 66.0, 'degC', {'grade': 'Polymaker PolyMide CoPA (PA6/PA66 copolymer, NOT PA12), TDS V5.4', 'meaning': 'glass transition temperature', 'method': 'DSC, 10 degC/min', 'specimen': 'material property (not orientation dependent)'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/nylon/polymide-tm-copa (Polymaker TDS, thermal properties, glass transition temperature) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pc-fdm', 'solid', 'Polycarbonate, FDM (Polymaker PolyMax PC)', 'E', 2435.0, 'MPa', {'grade': 'Polymaker PolyMax PC', 'infill': '100%, 2 shells, 3 top/bottom layers', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y (source label; specimen orientation shown only in TDS image)', 'print': '260 degC nozzle, 100 degC bed, 90 degC chamber, fan off', 'scatter': '+/- 63 MPa'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/polycarbonate/polymax-tm-pc (Mechanical Properties: Young's modulus (X-Y) 2435 +/- 63 MPa; specimen conditions under 'How to make specimens') (typical values, the sheet says not for design; found by anvil research 2026-11-26)"),
    ('pc-fdm', 'solid', None, 'E', 2149.0, 'MPa', {'grade': 'Polymaker PolyMax PC', 'infill': '100%, 2 shells, 3 top/bottom layers', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z (upright, source label)', 'print': '260 degC nozzle, 100 degC bed, 90 degC chamber, fan off', 'scatter': '+/- 119 MPa'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/polycarbonate/polymax-tm-pc (Mechanical Properties: Young's modulus (Z) 2149 +/- 119 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)"),
    ('pc-fdm', 'solid', None, 'Tg', 113.0, 'degC', {'grade': 'Polymaker PolyMax PC', 'meaning': 'glass transition temperature', 'method': 'DSC, 10 degC/min'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/polycarbonate/polymax-tm-pc (Thermal Properties: Glass transition temperature 113 degC) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pc-fdm', 'solid', None, 'elongation_break', 4.53, 'percent', {'grade': 'Polymaker PolyMax PC', 'infill': '100%, 2 shells, 3 top/bottom layers', 'meaning': 'tensile elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y (source label)', 'scatter': '+/- 0.45 %'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/polycarbonate/polymax-tm-pc (Mechanical Properties: Elongation at break (X-Y) 4.53 +/- 0.45 %) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pc-fdm', 'solid', None, 'elongation_break', 2.79, 'percent', {'grade': 'Polymaker PolyMax PC', 'infill': '100%, 2 shells, 3 top/bottom layers', 'meaning': 'tensile elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z (upright, source label)', 'scatter': '+/- 0.21 %'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/polycarbonate/polymax-tm-pc (Mechanical Properties: Elongation at break (Z) 2.79 +/- 0.21 %) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pc-fdm', 'solid', None, 'hdt', 114.0, 'degC', {'grade': 'Polymaker PolyMax PC', 'load': '0.45 MPa', 'meaning': 'heat deflection temperature', 'method': 'ISO 75'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/polycarbonate/polymax-tm-pc (Thermal Properties: HDT ISO 75 0.45 MPa 114 degC) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pc-fdm', 'solid', None, 'hdt', 99.0, 'degC', {'grade': 'Polymaker PolyMax PC', 'load': '1.8 MPa', 'meaning': 'heat deflection temperature', 'method': 'ISO 75'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/polycarbonate/polymax-tm-pc (Thermal Properties: HDT ISO 75 1.8 MPa 99 degC) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pc-fdm', 'solid', None, 'rho', 1190.0, 'kg/m**3', {'T': '23 degC', 'basis': 'filament material density (1.19 g/cm3), not printed-part density', 'grade': 'Polymaker PolyMax PC', 'method': 'ISO 1183 / GB/T 1033'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/polycarbonate/polymax-tm-pc (Polymaker PolyMax PC TDS, Physical Properties: Density 1.19 g/cm3 at 23 degC) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pc-fdm', 'solid', None, 'sigma_uts', 53.44, 'MPa', {'grade': 'Polymaker PolyMax PC', 'infill': '100%, 2 shells, 3 top/bottom layers', 'meaning': 'ultimate tensile strength', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y (source label)', 'print': '260 degC nozzle, 100 degC bed, 90 degC chamber, fan off', 'scatter': '+/- 0.60 MPa'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/polycarbonate/polymax-tm-pc (Mechanical Properties: Tensile strength (X-Y) 53.44 +/- 0.60 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('pc-fdm', 'solid', None, 'sigma_uts', 41.43, 'MPa', {'grade': 'Polymaker PolyMax PC', 'infill': '100%, 2 shells, 3 top/bottom layers', 'meaning': 'ultimate tensile strength', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z (upright, source label)', 'print': '260 degC nozzle, 100 degC bed, 90 degC chamber, fan off', 'scatter': '+/- 1.50 MPa'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/polycarbonate/polymax-tm-pc (Mechanical Properties: Tensile strength (Z) 41.43 +/- 1.50 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('petg-fdm', 'solid', 'PETG, FDM (Polymaker PolyLite PETG)', 'E', 2116.8, 'MPa', {'bed': '80 degC', 'fan': 'off', 'infill': '100 %', 'method': 'ISO 527 / GB/T 1040', 'nozzle': '240 degC', 'orientation': 'X-Y (flat)', 'product': 'Polymaker PolyLite PETG', 'scatter': '+/- 68.1 MPa', 'shells': '2', 'top_bottom_layers': '3'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/petg-pet/polylite-tm-petg (Polymaker PolyLite PETG TDS V5.4, Mechanical properties: Young's modulus X-Y 2116.8 +/- 68.1 MPa; specimen conditions from 'How to make specimens') (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)"),
    ('petg-fdm', 'solid', None, 'E', 1898.7, 'MPa', {'bed': '80 degC', 'fan': 'off', 'infill': '100 %', 'method': 'ISO 527 / GB/T 1040', 'nozzle': '240 degC', 'orientation': 'Z (upright, load across layers)', 'product': 'Polymaker PolyLite PETG', 'scatter': '+/- 98.5 MPa', 'shells': '2', 'top_bottom_layers': '3'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/petg-pet/polylite-tm-petg (Polymaker PolyLite PETG TDS V5.4, Mechanical properties: Young's modulus Z 1898.7 +/- 98.5 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)"),
    ('petg-fdm', 'solid', None, 'elongation_break', 8.4, 'percent', {'bed': '80 degC', 'fan': 'off', 'infill': '100 %', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'nozzle': '240 degC', 'orientation': 'X-Y (flat)', 'product': 'Polymaker PolyLite PETG', 'scatter': '+/- 1.7 %', 'shells': '2', 'top_bottom_layers': '3'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/petg-pet/polylite-tm-petg (Polymaker PolyLite PETG TDS V5.4, Mechanical properties: Elongation at break X-Y 8.4 +/- 1.7 %) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('petg-fdm', 'solid', None, 'elongation_break', 3.3, 'percent', {'bed': '80 degC', 'fan': 'off', 'infill': '100 %', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'nozzle': '240 degC', 'orientation': 'Z (upright, load across layers)', 'product': 'Polymaker PolyLite PETG', 'scatter': '+/- 0.2 %', 'shells': '2', 'top_bottom_layers': '3'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/petg-pet/polylite-tm-petg (Polymaker PolyLite PETG TDS V5.4, Mechanical properties: Elongation at break Z 3.3 +/- 0.2 %) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('petg-fdm', 'solid', None, 'hdt', 78.0, 'degC', {'load': '0.45 MPa', 'meaning': 'heat deflection temperature', 'method': 'ISO 75', 'note': 'TDS does not state specimen print orientation', 'product': 'Polymaker PolyLite PETG'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/petg-pet/polylite-tm-petg (Polymaker PolyLite PETG TDS V5.4, Thermal properties: HDT 78 degC, ISO 75 0.45 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('petg-fdm', 'solid', None, 'hdt', 75.0, 'degC', {'load': '1.8 MPa', 'meaning': 'heat deflection temperature', 'method': 'ISO 75', 'note': 'TDS does not state specimen print orientation', 'product': 'Polymaker PolyLite PETG'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/petg-pet/polylite-tm-petg (Polymaker PolyLite PETG TDS V5.4, Thermal properties: HDT 75 degC, ISO 75 1.8 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('petg-fdm', 'solid', None, 'rho', 1.25, 'g/cm**3', {'T': '23 degC', 'method': 'ISO 1183 / GB/T 1033', 'note': 'material density; TDS does not state it was measured on printed specimens', 'product': 'Polymaker PolyLite PETG'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/petg-pet/polylite-tm-petg (Polymaker PolyLite PETG TDS V5.4, Physical properties: Density 1.25 g/cm3 at 23 degC) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('petg-fdm', 'solid', None, 'sigma_uts', 50.8, 'MPa', {'bed': '80 degC', 'fan': 'off', 'infill': '100 %', 'meaning': 'ultimate tensile strength', 'method': 'ISO 527 / GB/T 1040', 'nozzle': '240 degC', 'orientation': 'X-Y (flat)', 'product': 'Polymaker PolyLite PETG', 'scatter': '+/- 0.9 MPa', 'shells': '2', 'top_bottom_layers': '3'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/petg-pet/polylite-tm-petg (Polymaker PolyLite PETG TDS V5.4, Mechanical properties: Tensile strength X-Y 50.8 +/- 0.9 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('petg-fdm', 'solid', None, 'sigma_uts', 42.8, 'MPa', {'bed': '80 degC', 'fan': 'off', 'infill': '100 %', 'meaning': 'ultimate tensile strength', 'method': 'ISO 527 / GB/T 1040', 'nozzle': '240 degC', 'orientation': 'Z (upright, load across layers)', 'product': 'Polymaker PolyLite PETG', 'scatter': '+/- 2.8 MPa', 'shells': '2', 'top_bottom_layers': '3'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/petg-pet/polylite-tm-petg (Polymaker PolyLite PETG TDS V5.4, Mechanical properties: Tensile strength Z 42.8 +/- 2.8 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('petg-fdm', 'solid', None, 'Tg', 81.0, 'degC', {'meaning': 'glass transition temperature', 'method': 'DSC, 10 degC/min', 'product': 'Polymaker PolyLite PETG'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/petg-pet/polylite-tm-petg (Polymaker PolyLite PETG TDS V5.4, Thermal properties: Glass transition temperature 81 degC, DSC 10 degC/min) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('pla-fdm', 'solid', 'PLA, FDM (Polymaker PolyLite PLA)', 'E', 3426.9, 'MPa', {'infill': '100 %', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y (as labelled by source)', 'product': 'Polymaker PolyLite PLA (TDS V5.4)', 'scatter': '+/- 64.8 MPa', 'specimen_print': '230 degC nozzle, 50 degC bed, 2 shells, 3 top/bottom layers, fan on, 0.4 mm nozzle'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/pla/polylite-tm-pla (Mechanical properties: Young's modulus X-Y 3426.9 ± 64.8 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)"),
    ('pla-fdm', 'solid', None, 'E', 3064.9, 'MPa', {'infill': '100 %', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z (upright)', 'product': 'Polymaker PolyLite PLA (TDS V5.4)', 'scatter': '+/- 83.4 MPa', 'specimen_print': '230 degC nozzle, 50 degC bed, 2 shells, 3 top/bottom layers, fan on, 0.4 mm nozzle'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/pla/polylite-tm-pla (Mechanical properties: Young's modulus Z 3064.9 ± 83.4 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)"),
    ('pla-fdm', 'solid', None, 'elongation_break', 6.3, 'percent', {'infill': '100 %', 'meaning': 'tensile elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y (as labelled by source)', 'product': 'Polymaker PolyLite PLA (TDS V5.4)', 'scatter': '+/- 0.6 %', 'specimen_print': '230 degC nozzle, 50 degC bed, 2 shells, 3 top/bottom layers, fan on, 0.4 mm nozzle'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/pla/polylite-tm-pla (Mechanical properties: Elongation at break X-Y 6.3 ± 0.6 %) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('pla-fdm', 'solid', None, 'elongation_break', 1.8, 'percent', {'infill': '100 %', 'meaning': 'tensile elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z (upright)', 'product': 'Polymaker PolyLite PLA (TDS V5.4)', 'scatter': '+/- 0.1 %', 'specimen_print': '230 degC nozzle, 50 degC bed, 2 shells, 3 top/bottom layers, fan on, 0.4 mm nozzle'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/pla/polylite-tm-pla (Mechanical properties: Elongation at break Z 1.8 ± 0.1 %) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('pla-fdm', 'solid', None, 'hdt', 60.0, 'degC', {'load': '0.45 MPa', 'meaning': 'heat deflection temperature', 'method': 'ISO 75', 'product': 'Polymaker PolyLite PLA (TDS V5.4)'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/pla/polylite-tm-pla (Thermal properties: HDT ISO 75 0.45MPa, 60 °C) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('pla-fdm', 'solid', None, 'hdt', 58.0, 'degC', {'load': '1.8 MPa', 'meaning': 'heat deflection temperature', 'method': 'ISO 75', 'product': 'Polymaker PolyLite PLA (TDS V5.4)'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/pla/polylite-tm-pla (Thermal properties: HDT ISO 75 1.8MPa, 58 °C) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('pla-fdm', 'solid', None, 'rho', 1.17, 'g/cm**3', {'T': '23 degC', 'method': 'ISO 1183 / GB/T 1033', 'product': 'Polymaker PolyLite PLA (TDS V5.4)', 'state': 'material density (not a printed part)'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/pla/polylite-tm-pla (Physical properties: Density 1.17 g/cm3 at 23°C) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('pla-fdm', 'solid', None, 'sigma_uts', 52.3, 'MPa', {'infill': '100 %', 'meaning': 'tensile strength', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y (as labelled by source)', 'product': 'Polymaker PolyLite PLA (TDS V5.4)', 'scatter': '+/- 0.3 MPa', 'specimen_print': '230 degC nozzle, 50 degC bed, 2 shells, 3 top/bottom layers, fan on, 0.4 mm nozzle'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/pla/polylite-tm-pla (Mechanical properties: Tensile strength X-Y 52.3 ± 0.3 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('pla-fdm', 'solid', None, 'sigma_uts', 40.5, 'MPa', {'infill': '100 %', 'meaning': 'tensile strength', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z (upright)', 'product': 'Polymaker PolyLite PLA (TDS V5.4)', 'scatter': '+/- 0.5 MPa', 'specimen_print': '230 degC nozzle, 50 degC bed, 2 shells, 3 top/bottom layers, fan on, 0.4 mm nozzle'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/pla/polylite-tm-pla (Mechanical properties: Tensile strength Z 40.5 ± 0.5 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('pla-fdm', 'solid', None, 'Tg', 61.0, 'degC', {'meaning': 'glass transition temperature', 'method': 'DSC, 10 degC/min', 'product': 'Polymaker PolyLite PLA (TDS V5.4)'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/pla/polylite-tm-pla (Thermal properties: Glass transition temperature 61 °C) (typical values, the sheet says not for design; found by anvil research 2026-11-26; spot-checked against the page by hand)'),
    ('tpu-95a-fdm', 'solid', 'TPU 95A, FDM (Polymaker PolyFlex TPU95)', 'E', 33.6, 'MPa', {'grade': 'Polymaker PolyFlex TPU95 (TDS V5.4)', 'infill': '100%', 'orientation': 'XY (flat)', 'scatter': '+/- 0.9 MPa', 'specimen': 'FDM printed, 230 degC nozzle, 50 degC bed, 2 shells, 3 top/bottom layers, fan on', 'test': 'ISO 37 / GB/T 528'},
     "https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/tpu/polyflex-tm-tpu95 (Mechanical Properties: Young's modulus (X-Y) 33.6 ± 0.9 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)"),
    ('tpu-95a-fdm', 'solid', None, 'elongation_break', 551.2, 'percent', {'description': 'tensile elongation at break', 'grade': 'Polymaker PolyFlex TPU95 (TDS V5.4)', 'infill': '100%', 'orientation': 'XY (flat)', 'scatter': '+/- 23.5 %', 'specimen': 'FDM printed, 230 degC nozzle, 50 degC bed, 2 shells, 3 top/bottom layers, fan on', 'test': 'ISO 37 / GB/T 528'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/tpu/polyflex-tm-tpu95 (Mechanical Properties: Elongation at break (X-Y) 551.2 ± 23.5%) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('tpu-95a-hf-fdm', 'solid', 'TPU 95A high-flow, FDM (Polymaker PolyFlex TPU95-HF)', 'elongation_break', 495.8, 'percent', {'description': 'tensile elongation at break', 'grade': 'Polymaker PolyFlex TPU95-HF (high-flow variant, Shore 95A; TDS V5.4)', 'infill': '100%', 'orientation': 'XY (flat)', 'scatter': '+/- 16.2 %', 'specimen': 'FDM printed, 230 degC nozzle, 50 degC bed, 2 shells, 3 top/bottom layers, fan on', 'test': 'ISO 37 / GB/T 528'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/tpu/polyflex-tm-tpu95-hf (Mechanical Properties: Elongation at break (X-Y) 495.8 ± 16.2 %) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('tpu-95a-fdm', 'solid', None, 'rho_low', 1.2, 'g/cm**3', {'T': '23 degC', 'grade': 'Polymaker PolyFlex TPU95 (TDS V5.4)'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/tpu/polyflex-tm-tpu95 (Physical Properties: Density 1.20-1.24 g/cm3 at 23 °C) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('tpu-95a-fdm', 'solid', None, 'rho_high', 1.24, 'g/cm**3', {'T': '23 degC', 'grade': 'Polymaker PolyFlex TPU95 (TDS V5.4)'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/tpu/polyflex-tm-tpu95 (Physical Properties: Density 1.20-1.24 g/cm3 at 23 °C) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('tpu-95a-hf-fdm', 'solid', None, 'sigma_uts', 26.6, 'MPa', {'description': 'tensile strength', 'grade': 'Polymaker PolyFlex TPU95-HF (high-flow variant, Shore 95A; TDS V5.4)', 'infill': '100%', 'orientation': 'XY (flat)', 'scatter': '+/- 0.6 MPa', 'specimen': 'FDM printed, 230 degC nozzle, 50 degC bed, 2 shells, 3 top/bottom layers, fan on', 'test': 'ISO 37 / GB/T 528'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/tpu/polyflex-tm-tpu95-hf (Mechanical Properties: Tensile strength (X-Y) 26.6 ± 0.6 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('tpu-95a-fdm', 'solid', None, 'rho', 1.22, 'g/cm**3', {'T': '23 degC', 'basis': 'midpoint of the stated 1.20-1.24 range (derived)', 'grade': 'Polymaker PolyFlex TPU95 (TDS V5.4)'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/tpu/polyflex-tm-tpu95 (Physical Properties: Density 1.20-1.24 g/cm3 at 23 °C) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
    ('tpu-95a-hf-fdm', 'solid', None, 'rho', 1.16, 'g/cm**3', {'T': '23 degC', 'grade': 'Polymaker PolyFlex TPU95-HF (high-flow variant, Shore 95A; TDS V5.4)', 'specimen': 'not stated (material density, not printed-part density)', 'test': 'ISO 1183 / GB/T 1033'},
     'https://wiki.polymaker.com/polymaker-products/more-about-our-products/documents/technical-data-sheets/tpu/polyflex-tm-tpu95-hf (Physical Properties: Density 1.16 g/cm3 at 23 °C) (typical values, the sheet says not for design; found by anvil research 2026-11-26)'),
]
for _mid, _kind, _name, _p, _v, _u, _c, _src in _FDM:
    SEED.append((_mid, _kind, _name, _p, _v, _u, _c, _src))

# Carbon-fibre nylons (PA-CF), found by `anvil research` on 2026-11-26 from the manufacturers' PDF data sheets
# (pdftotext, cited by page). Dry and wet/conditioned states as the sheets give them, X-Y/Z pairs. Every value
# was checked by hand against the PDF text; PolyMide's dry and conditioned tables were told apart by their own
# footnotes, because the headings did not survive the text extraction.
_PACF = [
    ('pa12-cf-bambu-paht-cf-fdm', 'solid', 'PA12 + carbon fibre, FDM (Bambu Lab PAHT-CF; composition: "PA 12 and other long-chain PA, carbon fiber")', 'rho', 1.06, 'g/cm**3', {'grade': "Bambu Lab PAHT-CF (CF-reinforced 'aromatic nylon'; composition: PA 12 and other long-chain PA, carbon fiber), TDS V2.0", 'method': 'ISO 1183', 'specimen': 'material density as stated; a printed part with voids is lower'},
     "https://cdn.shopify.com/s/files/1/0380/5149/files/Bambu_PAHT-CF_Technical_Data_Sheet.pdf#page=2 (Physical Properties, Density) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: all values match (TDS V2.0); typical values, 'for design reference and comparison only')"),
    ('pa12-cf-bambu-paht-cf-fdm', 'solid', None, 'E', 3860.0, 'MPa', {'grade': 'Bambu Lab PAHT-CF (PA 12 and other long-chain PA, carbon fiber), TDS V2.0', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 230 MPa', 'specimen': 'FDM printed, 100% infill, nozzle 290 degC, bed 100 degC, 100 mm/s', 'state': 'dry: annealed and dried 80 degC 12 h'},
     "https://cdn.shopify.com/s/files/1/0380/5149/files/Bambu_PAHT-CF_Technical_Data_Sheet.pdf#page=2 (Mechanical Properties (Dry state), Young's Modulus X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: all values match (TDS V2.0); typical values, 'for design reference and comparison only')"),
    ('pa12-cf-bambu-paht-cf-fdm', 'solid', None, 'E', 2180.0, 'MPa', {'grade': 'Bambu Lab PAHT-CF (PA 12 and other long-chain PA, carbon fiber), TDS V2.0', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 130 MPa', 'specimen': 'FDM printed, 100% infill, nozzle 290 degC, bed 100 degC, 100 mm/s', 'state': 'dry: annealed and dried 80 degC 12 h'},
     "https://cdn.shopify.com/s/files/1/0380/5149/files/Bambu_PAHT-CF_Technical_Data_Sheet.pdf#page=2 (Mechanical Properties (Dry state), Young's Modulus Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: all values match (TDS V2.0); typical values, 'for design reference and comparison only')"),
    ('pa12-cf-bambu-paht-cf-fdm', 'solid', None, 'sigma_uts', 88.0, 'MPa', {'grade': 'Bambu Lab PAHT-CF (PA 12 and other long-chain PA, carbon fiber), TDS V2.0', 'meaning': 'tensile strength', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 7 MPa', 'specimen': 'FDM printed, 100% infill, nozzle 290 degC, bed 100 degC', 'state': 'dry: annealed and dried 80 degC 12 h'},
     "https://cdn.shopify.com/s/files/1/0380/5149/files/Bambu_PAHT-CF_Technical_Data_Sheet.pdf#page=2 (Mechanical Properties (Dry state), Tensile Strength X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: all values match (TDS V2.0); typical values, 'for design reference and comparison only')"),
    ('pa12-cf-bambu-paht-cf-fdm', 'solid', None, 'sigma_uts', 64.0, 'MPa', {'grade': 'Bambu Lab PAHT-CF (PA 12 and other long-chain PA, carbon fiber), TDS V2.0', 'meaning': 'tensile strength', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 3 MPa', 'specimen': 'FDM printed, 100% infill, nozzle 290 degC, bed 100 degC', 'state': 'dry: annealed and dried 80 degC 12 h'},
     "https://cdn.shopify.com/s/files/1/0380/5149/files/Bambu_PAHT-CF_Technical_Data_Sheet.pdf#page=2 (Mechanical Properties (Dry state), Tensile Strength Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: all values match (TDS V2.0); typical values, 'for design reference and comparison only')"),
    ('pa12-cf-bambu-paht-cf-fdm', 'solid', None, 'elongation_break', 10.4, 'percent', {'grade': 'Bambu Lab PAHT-CF (PA 12 and other long-chain PA, carbon fiber), TDS V2.0', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 0.7 %', 'specimen': 'FDM printed, 100% infill', 'state': 'dry: annealed and dried 80 degC 12 h'},
     "https://cdn.shopify.com/s/files/1/0380/5149/files/Bambu_PAHT-CF_Technical_Data_Sheet.pdf#page=2 (Mechanical Properties (Dry state), Breaking Elongation Rate X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: all values match (TDS V2.0); typical values, 'for design reference and comparison only')"),
    ('pa12-cf-bambu-paht-cf-fdm', 'solid', None, 'elongation_break', 5.2, 'percent', {'grade': 'Bambu Lab PAHT-CF (PA 12 and other long-chain PA, carbon fiber), TDS V2.0', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 0.5 %', 'specimen': 'FDM printed, 100% infill', 'state': 'dry: annealed and dried 80 degC 12 h'},
     "https://cdn.shopify.com/s/files/1/0380/5149/files/Bambu_PAHT-CF_Technical_Data_Sheet.pdf#page=2 (Mechanical Properties (Dry state), Breaking Elongation Rate Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: all values match (TDS V2.0); typical values, 'for design reference and comparison only')"),
    ('pa12-cf-bambu-paht-cf-fdm', 'solid', None, 'hdt', 170.0, 'degC', {'grade': 'Bambu Lab PAHT-CF (PA 12 and other long-chain PA, carbon fiber), TDS V2.0', 'meaning': 'heat deflection temperature', 'method': 'ISO 75', 'load': '1.8 MPa', 'specimen': 'printed, annealed 80 degC 12 h (orientation not stated)'},
     "https://cdn.shopify.com/s/files/1/0380/5149/files/Bambu_PAHT-CF_Technical_Data_Sheet.pdf#page=2 (Physical Properties, HDT ISO 75 1.8 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: all values match (TDS V2.0); typical values, 'for design reference and comparison only')"),
    ('pa12-cf-bambu-paht-cf-fdm', 'solid', None, 'hdt', 194.0, 'degC', {'grade': 'Bambu Lab PAHT-CF (PA 12 and other long-chain PA, carbon fiber), TDS V2.0', 'meaning': 'heat deflection temperature', 'method': 'ISO 75', 'load': '0.45 MPa', 'specimen': 'printed, annealed 80 degC 12 h (orientation not stated)'},
     "https://cdn.shopify.com/s/files/1/0380/5149/files/Bambu_PAHT-CF_Technical_Data_Sheet.pdf#page=2 (Physical Properties, HDT ISO 75 0.45 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: all values match (TDS V2.0); typical values, 'for design reference and comparison only')"),
    ('pa6-cf20-fiberon-fdm', 'solid', 'PA6 + 20 % carbon fibre, FDM (Polymaker Fiberon PA6-CF20)', 'rho', 1.17, 'g/cm**3', {'grade': 'Polymaker Fiberon PA6-CF20 (20% carbon fiber reinforced PA6), TDS V1.1', 'T': '23 degC', 'method': 'ISO 1183 / GB/T 1033', 'specimen': 'material density; a printed part with voids is lower'},
     'https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Physical properties, Density) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))'),
    ('pa6-cf20-fiberon-fdm', 'solid', None, 'E', 8636.5, 'MPa', {'grade': 'Polymaker Fiberon PA6-CF20 (20% CF PA6), TDS V1.1', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 211.4 MPa', 'specimen': 'FDM printed, 100% infill, 2 shells, 3 top/bottom, nozzle 300 degC, bed 50 degC, fan off', 'state': 'dry: annealed 100 degC 16 h'},
     "https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Mechanical properties - dry status, Young's modulus X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))"),
    ('pa6-cf20-fiberon-fdm', 'solid', None, 'E', 3759.5, 'MPa', {'grade': 'Polymaker Fiberon PA6-CF20 (20% CF PA6), TDS V1.1', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 118.5 MPa', 'specimen': 'FDM printed, 100% infill, 2 shells, 3 top/bottom, nozzle 300 degC, bed 50 degC, fan off', 'state': 'dry: annealed 100 degC 16 h'},
     "https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Mechanical properties - dry status, Young's modulus Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))"),
    ('pa6-cf20-fiberon-fdm', 'solid', None, 'sigma_uts', 109.3, 'MPa', {'grade': 'Polymaker Fiberon PA6-CF20 (20% CF PA6), TDS V1.1', 'meaning': 'tensile strength', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 2.4 MPa', 'specimen': 'FDM printed, 100% infill', 'state': 'dry: annealed 100 degC 16 h'},
     'https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Mechanical properties - dry status, Tensile strength X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))'),
    ('pa6-cf20-fiberon-fdm', 'solid', None, 'sigma_uts', 54.0, 'MPa', {'grade': 'Polymaker Fiberon PA6-CF20 (20% CF PA6), TDS V1.1', 'meaning': 'tensile strength', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 5.2 MPa', 'specimen': 'FDM printed, 100% infill', 'state': 'dry: annealed 100 degC 16 h'},
     'https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Mechanical properties - dry status, Tensile strength Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))'),
    ('pa6-cf20-fiberon-fdm', 'solid', None, 'elongation_break', 2.1, 'percent', {'grade': 'Polymaker Fiberon PA6-CF20 (20% CF PA6), TDS V1.1', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 0.2 %', 'specimen': 'FDM printed, 100% infill', 'state': 'dry: annealed 100 degC 16 h'},
     'https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Mechanical properties - dry status, Elongation at break X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))'),
    ('pa6-cf20-fiberon-fdm', 'solid', None, 'elongation_break', 1.9, 'percent', {'grade': 'Polymaker Fiberon PA6-CF20 (20% CF PA6), TDS V1.1', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 0.4 %', 'specimen': 'FDM printed, 100% infill', 'state': 'dry: annealed 100 degC 16 h'},
     'https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Mechanical properties - dry status, Elongation at break Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))'),
    ('pa6-cf20-fiberon-fdm', 'solid', None, 'hdt', 173.0, 'degC', {'grade': 'Polymaker Fiberon PA6-CF20 (20% CF PA6), TDS V1.1', 'meaning': 'heat deflection temperature', 'method': 'ISO 75', 'load': '1.8 MPa', 'specimen': 'preparation/orientation not stated'},
     'https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Thermal properties, HDT ISO 75 1.8 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))'),
    ('pa6-cf20-fiberon-fdm', 'solid', None, 'hdt', 215.0, 'degC', {'grade': 'Polymaker Fiberon PA6-CF20 (20% CF PA6), TDS V1.1', 'meaning': 'heat deflection temperature', 'method': 'ISO 75', 'load': '0.45 MPa', 'specimen': 'preparation/orientation not stated'},
     'https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Thermal properties, HDT ISO 75 0.45 MPa) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))'),
    ('pa6-cf20-fiberon-fdm', 'solid', None, 'E', 2508.1, 'MPa', {'grade': 'Polymaker Fiberon PA6-CF20 (20% CF PA6), TDS V1.1', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 82.6 MPa', 'specimen': 'FDM printed, 100% infill', 'state': 'wet: annealed 100 degC 16 h then water 60 degC 48 h, 5.30 % moisture'},
     "https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Mechanical properties - wet status, Young's modulus X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))"),
    ('pa6-cf20-fiberon-fdm', 'solid', None, 'E', 1056.1, 'MPa', {'grade': 'Polymaker Fiberon PA6-CF20 (20% CF PA6), TDS V1.1', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 127.9 MPa', 'specimen': 'FDM printed, 100% infill', 'state': 'wet: annealed 100 degC 16 h then water 60 degC 48 h, 5.30 % moisture'},
     "https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Mechanical properties - wet status, Young's modulus Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))"),
    ('pa6-cf20-fiberon-fdm', 'solid', None, 'sigma_uts', 54.7, 'MPa', {'grade': 'Polymaker Fiberon PA6-CF20 (20% CF PA6), TDS V1.1', 'meaning': 'tensile strength', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 1.1 MPa', 'specimen': 'FDM printed, 100% infill', 'state': 'wet: annealed 100 degC 16 h then water 60 degC 48 h, 5.30 % moisture'},
     'https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Mechanical properties - wet status, Tensile strength X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))'),
    ('pa6-cf20-fiberon-fdm', 'solid', None, 'sigma_uts', 25.5, 'MPa', {'grade': 'Polymaker Fiberon PA6-CF20 (20% CF PA6), TDS V1.1', 'meaning': 'tensile strength', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 1.2 MPa', 'specimen': 'FDM printed, 100% infill', 'state': 'wet: annealed 100 degC 16 h then water 60 degC 48 h, 5.30 % moisture'},
     'https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Mechanical properties - wet status, Tensile strength Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))'),
    ('pa6-cf20-fiberon-fdm', 'solid', None, 'elongation_break', 7.0, 'percent', {'grade': 'Polymaker Fiberon PA6-CF20 (20% CF PA6), TDS V1.1', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 0.9 %', 'specimen': 'FDM printed, 100% infill', 'state': 'wet: annealed 100 degC 16 h then water 60 degC 48 h, 5.30 % moisture'},
     'https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Mechanical properties - wet status, Elongation at break X-Y) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))'),
    ('pa6-cf20-fiberon-fdm', 'solid', None, 'elongation_break', 6.7, 'percent', {'grade': 'Polymaker Fiberon PA6-CF20 (20% CF PA6), TDS V1.1', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 1.7 %', 'specimen': 'FDM printed, 100% infill', 'state': 'wet: annealed 100 degC 16 h then water 60 degC 48 h, 5.30 % moisture'},
     'https://fiberon.polymaker.com/wp-content/uploads/TDS_FIBERON-PA6-CF20_V1.1_EN.pdf#page=1 (Mechanical properties - wet status, Elongation at break Z) (typical values, the sheet says not for design; found by anvil research 2026-11-26; checked against the PDF text by hand: the dry/wet values, density and HDT match (V1.1))'),
    ('pa6-cf-polymide-fdm', 'solid', 'PA6 + carbon fibre, FDM (Polymaker PolyMide PA6-CF)', 'rho', 1.17, 'g/cm**3', {'grade': 'Polymaker PolyMide PA6-CF (carbon fiber reinforced PA6), TDS V5.2', 'T': '23 degC', 'method': 'ISO 1183 / GB/T 1033', 'specimen': 'material density; a printed part with voids is lower'},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=2 (Physical properties, Density) (Polymaker TDS hosted on a reseller's Shopify CDN) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
    ('pa6-cf-polymide-fdm', 'solid', None, 'E', 7453.0, 'MPa', {'grade': 'Polymaker PolyMide PA6-CF (CF PA6), TDS V5.2', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 656 MPa', 'specimen': 'FDM printed, 100% infill, 2 shells, 4 top/bottom, nozzle 300 degC, bed 45 degC, enclosure 50 degC, fan off', 'state': 'dry: annealed 80 degC 6 h, dried 48 h'},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=4 (Mechanical properties, first (dry) table, Young's modulus X-Y) (reseller-hosted Polymaker TDS; typical values, not for design) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
    ('pa6-cf-polymide-fdm', 'solid', None, 'E', 4354.0, 'MPa', {'grade': 'Polymaker PolyMide PA6-CF (CF PA6), TDS V5.2', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 206 MPa', 'specimen': 'FDM printed, 100% infill, nozzle 300 degC, enclosure 50 degC', 'state': 'dry: annealed 80 degC 6 h, dried 48 h'},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=4 (Mechanical properties, first (dry) table, Young's modulus Z) (reseller-hosted Polymaker TDS; typical values, not for design) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
    ('pa6-cf-polymide-fdm', 'solid', None, 'sigma_uts', 105.0, 'MPa', {'grade': 'Polymaker PolyMide PA6-CF (CF PA6), TDS V5.2', 'meaning': "tensile strength (sheet prints '105.')", 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 5.0 MPa', 'specimen': 'FDM printed, 100% infill', 'state': 'dry: annealed 80 degC 6 h, dried 48 h'},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=4 (Mechanical properties, first (dry) table, Tensile strength X-Y) (reseller-hosted Polymaker TDS; typical values, not for design) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
    ('pa6-cf-polymide-fdm', 'solid', None, 'sigma_uts', 67.7, 'MPa', {'grade': 'Polymaker PolyMide PA6-CF (CF PA6), TDS V5.2', 'meaning': 'tensile strength', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 4.7 MPa', 'specimen': 'FDM printed, 100% infill', 'state': 'dry: annealed 80 degC 6 h, dried 48 h'},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=4 (Mechanical properties, first (dry) table, Tensile strength Z) (reseller-hosted Polymaker TDS; typical values, not for design) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
    ('pa6-cf-polymide-fdm', 'solid', None, 'elongation_break', 3.0, 'percent', {'grade': 'Polymaker PolyMide PA6-CF (CF PA6), TDS V5.2', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 0.3 %', 'specimen': 'FDM printed, 100% infill', 'state': 'dry: annealed 80 degC 6 h, dried 48 h'},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=4 (Mechanical properties, first (dry) table, Elongation at break X-Y) (reseller-hosted Polymaker TDS; typical values, not for design) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
    ('pa6-cf-polymide-fdm', 'solid', None, 'elongation_break', 2.5, 'percent', {'grade': 'Polymaker PolyMide PA6-CF (CF PA6), TDS V5.2', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 0.7 %', 'specimen': 'FDM printed, 100% infill', 'state': 'dry: annealed 80 degC 6 h, dried 48 h'},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=4 (Mechanical properties, first (dry) table, Elongation at break Z) (reseller-hosted Polymaker TDS; typical values, not for design) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
    ('pa6-cf-polymide-fdm', 'solid', None, 'hdt', 173.0, 'degC', {'grade': 'Polymaker PolyMide PA6-CF (CF PA6), TDS V5.2', 'meaning': 'heat deflection temperature', 'method': 'ISO 75', 'load': '1.8 MPa', 'specimen': 'preparation/orientation not stated'},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=3 (Thermal properties, HDT ISO 75 1.8 MPa) (reseller-hosted Polymaker TDS; typical values, not for design) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
    ('pa6-cf-polymide-fdm', 'solid', None, 'hdt', 215.0, 'degC', {'grade': 'Polymaker PolyMide PA6-CF (CF PA6), TDS V5.2', 'meaning': 'heat deflection temperature', 'method': 'ISO 75', 'load': '0.45 MPa', 'specimen': 'preparation/orientation not stated'},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=3 (Thermal properties, HDT ISO 75 0.45 MPa) (reseller-hosted Polymaker TDS; typical values, not for design) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
    ('pa6-cf-polymide-fdm', 'solid', None, 'E', 5666.0, 'MPa', {'grade': 'Polymaker PolyMide PA6-CF (CF PA6), TDS V5.2', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 469 MPa', 'specimen': 'FDM printed, 100% infill', 'state': 'conditioned: annealed 80 degC 6 h, then 70 % RH ambient temperature 15 days'},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=4 (Mechanical properties, second (conditioned) table, Young's modulus X-Y) (reseller-hosted Polymaker TDS; typical values, not for design) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
    ('pa6-cf-polymide-fdm', 'solid', None, 'E', 4713.0, 'MPa', {'grade': 'Polymaker PolyMide PA6-CF (CF PA6), TDS V5.2', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 282 MPa', 'specimen': 'FDM printed, 100% infill', 'state': 'conditioned: annealed 80 degC 6 h, then 70 % RH ambient temperature 15 days', 'note': "sheet's conditioned Z modulus is higher than its dry Z value (4354 MPa); quoted as printed"},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=4 (Mechanical properties, second (conditioned) table, Young's modulus Z) (reseller-hosted Polymaker TDS; typical values, not for design) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
    ('pa6-cf-polymide-fdm', 'solid', None, 'sigma_uts', 81.7, 'MPa', {'grade': 'Polymaker PolyMide PA6-CF (CF PA6), TDS V5.2', 'meaning': 'tensile strength', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 6.0 MPa', 'specimen': 'FDM printed, 100% infill', 'state': 'conditioned: annealed 80 degC 6 h, then 70 % RH ambient temperature 15 days'},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=4 (Mechanical properties, second (conditioned) table, Tensile strength X-Y) (reseller-hosted Polymaker TDS; typical values, not for design) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
    ('pa6-cf-polymide-fdm', 'solid', None, 'sigma_uts', 64.4, 'MPa', {'grade': 'Polymaker PolyMide PA6-CF (CF PA6), TDS V5.2', 'meaning': 'tensile strength', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 5.6 MPa', 'specimen': 'FDM printed, 100% infill', 'state': 'conditioned: annealed 80 degC 6 h, then 70 % RH ambient temperature 15 days'},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=4 (Mechanical properties, second (conditioned) table, Tensile strength Z) (reseller-hosted Polymaker TDS; typical values, not for design) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
    ('pa6-cf-polymide-fdm', 'solid', None, 'elongation_break', 4.6, 'percent', {'grade': 'Polymaker PolyMide PA6-CF (CF PA6), TDS V5.2', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'X-Y', 'scatter': '+/- 0.5 %', 'specimen': 'FDM printed, 100% infill', 'state': 'conditioned: annealed 80 degC 6 h, then 70 % RH ambient temperature 15 days'},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=4 (Mechanical properties, second (conditioned) table, Elongation at break X-Y) (reseller-hosted Polymaker TDS; typical values, not for design) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
    ('pa6-cf-polymide-fdm', 'solid', None, 'elongation_break', 1.8, 'percent', {'grade': 'Polymaker PolyMide PA6-CF (CF PA6), TDS V5.2', 'meaning': 'elongation at break', 'method': 'ISO 527 / GB/T 1040', 'orientation': 'Z', 'scatter': '+/- 0.4 %', 'specimen': 'FDM printed, 100% infill', 'state': 'conditioned: annealed 80 degC 6 h, then 70 % RH ambient temperature 15 days'},
     "https://cdn.shopify.com/s/files/1/0548/7299/7945/files/PolyMide_PA6_CF_TDS_V5.2.pdf#page=4 (Mechanical properties, second (conditioned) table, Elongation at break Z) (reseller-hosted Polymaker TDS; typical values, not for design) (typical values, the sheet says not for design; found by anvil research 2026-11-26; reseller-hosted copy, file named V5.2 (the version is not in the extracted text), not compared with Polymaker's own V5.4, which was unreachable (404); checked against this PDF's text by hand: the dry table (footnote: annealed 80 C 6 h, dried 48 h) and the conditioned table (70 % RH, 15 days) match, including the conditioned Z modulus above the dry one, as printed)"),
]
for _mid, _kind, _name, _p, _v, _u, _c, _src in _PACF:
    SEED.append((_mid, _kind, _name, _p, _v, _u, _c, _src))

SEED_CLASSES = {"steel-304": "metal", "al-6061-t6": "metal", "brass-c360": "metal", "copper-c110": "metal",
                "air": "fluid", "gap-pad-3000s30": "elastomer", "silicon": "semiconductor", "abs": "polymer",
                "pla-fdm": "polymer", "petg-fdm": "polymer", "abs-fdm": "polymer", "asa-fdm": "polymer",
                "pc-fdm": "polymer", "pa-copa-fdm": "polymer", "tpu-95a-fdm": "elastomer",
                "tpu-95a-hf-fdm": "elastomer",
                # (class, source): the family as each sheet states it
                "pa6-cf20-fiberon-fdm": ("composite", "Fiberon PA6-CF20 TDS V1.1: \"a carbon fiber reinforced PA6 "
                                                       "(Nylon 6) filament\""),
                "pa6-cf-polymide-fdm": ("composite", "PolyMide PA6-CF TDS: \"a carbon fiber reinforced PA6 (Nylon 6) "
                                                      "filament\""),
                "pa12-cf-bambu-paht-cf-fdm": ("composite", "Bambu PAHT-CF TDS V2.0, Composition: \"PA 12 and other "
                                                            "long-chain PA, carbon fiber\"")}

SEED_VERSION = "7"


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
            # a seed row the seed no longer has (a correction moved or dropped it) goes; only seed-owned rows,
            # never research or user rows (SEED_VERSION 6: TPU95-HF rows had sat under tpu-95a-fdm)
            want = {(mid, prop, json.dumps(cond, sort_keys=True)) for mid, _k, _n, prop, _v, _u, cond, _s in SEED}
            for mid, prop, cond in self.conn.execute(
                    "SELECT material_id, property, conditions FROM properties WHERE added_by='seed'").fetchall():
                if (mid, prop, cond) not in want:
                    self.conn.execute("DELETE FROM properties WHERE material_id=? AND property=? AND conditions=? "
                                      "AND added_by='seed'", (mid, prop, cond))
            for mid, cls in SEED_CLASSES.items():
                cls, csrc = cls if isinstance(cls, tuple) else (cls, "seed: by composition")
                self.conn.execute(
                    "INSERT INTO material_class(material_id,class,source,added_by) VALUES(?,?,?,?) "
                    "ON CONFLICT(material_id) DO UPDATE SET class=excluded.class, source=excluded.source "
                    "WHERE material_class.added_by='seed'", (mid, cls, csrc, "seed"))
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
        cr = self.conn.execute("SELECT class, source, added_by FROM material_class WHERE material_id=?",
                               (mid,)).fetchone()
        return {"id": mid, "name": name, "kind": rows[0]["kind"], "class": cr[0] if cr else None,
                "class_source": cr[1] if cr else None, "class_added_by": cr[2] if cr else None,
                "properties": props}

    def material_class(self, mid: str) -> str | None:
        r = self.conn.execute("SELECT class FROM material_class WHERE material_id=?", (mid,)).fetchone()
        return r[0] if r else None

    def set_class(self, mid: str, cls: str, source: str, added_by: str = "user") -> None:
        if cls not in CLASSES:
            raise ValueError(f"class is one of {', '.join(CLASSES)}, not {cls!r}")
        if not self._rows(mid):
            raise LookupError(f"no material {mid!r}")
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO material_class(material_id,class,source,added_by) "
                              "VALUES(?,?,?,?)", (mid, cls, source, added_by))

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
