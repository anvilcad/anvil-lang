"""User mechanism files (contract section 28, CR-19).

Cantera mechanisms beyond the bundled ones are stored as data, like
materials rows: `$ANVIL_DATA/mechanisms/<name>.yaml` plus `<name>.json`
metadata {source, citation, url, licence, added_by, sha256, species_count,
reaction_count}. The engine never downloads anything; the research flow
fetches a mechanism and puts it here with its citation.

A user name may not equal a bundled one. Resolution is user-first, so a
user file called gri30 would silently change every existing gri30 study.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from . import chem
from .expr import StudyError

MAX_BYTES = 20 * 1024 * 1024
SLOW_SPECIES = 500
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,79}$")
_bundled_meta: dict[str, dict] = {}


def mech_dir() -> Path:
    from .materials import data_dir

    d = Path(data_dir()) / "mechanisms"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _stem(name: str) -> str:
    n = str(name or "").strip()
    return n[:-5] if n.endswith(".yaml") else n


def _bundled_stems() -> set[str]:
    return {_stem(f) for f in chem.bundled_mechanisms()}


def _user_meta(stem: str) -> dict | None:
    f = mech_dir() / f"{stem}.json"
    if not f.exists() or not (mech_dir() / f"{stem}.yaml").exists():
        return None
    return json.loads(f.read_text())


def resolve(name: str) -> tuple[str, dict]:
    """(file to load, metadata). User files first, then bundled ones."""
    stem = _stem(name)
    meta = _user_meta(stem) if _NAME.match(stem or "") else None
    if meta is not None:
        return str(mech_dir() / f"{stem}.yaml"), meta
    if f"{stem}.yaml" in chem.bundled_mechanisms():
        return f"{stem}.yaml", _bundled(stem)
    users = sorted(p.stem for p in mech_dir().glob("*.yaml"))
    raise StudyError(f"mechanism {name!r} is neither a stored user mechanism ({', '.join(users) or 'none stored'}) "
                     f"nor one of Cantera's bundled files; store one with mechanisms.put")


def _bundled(stem: str) -> dict:
    if stem not in _bundled_meta:
        m = {"name": stem, "file": f"{stem}.yaml", "bundled": True,
             "source": f"bundled with Cantera {chem.version()}", "licence": "distributed with Cantera (BSD-3-Clause)"}
        try:
            g = chem.load_phase(f"{stem}.yaml")
            m.update(species_count=g.n_species, reaction_count=g.n_reactions)
        except StudyError:
            m.update(species_count=None, reaction_count=None, usable_as_gas=False)
        _bundled_meta[stem] = m
    return _bundled_meta[stem]


def _check_gas(path: str) -> "chem.ct.Solution":
    g = chem.load_phase(path)
    if "ideal-gas" not in str(g.thermo_model):
        raise StudyError(f"the first phase is {g.thermo_model!r}, not an ideal gas: a mixture needs a gas phase")
    if g.n_species < 1:
        raise StudyError("the mechanism defines no species")
    return g


def put(name: str, yaml: str, source: str, licence: str | None = None, url: str | None = None,
        citation: str | None = None, added_by: str = "user") -> dict:
    stem = _stem(name)
    if not _NAME.match(stem or ""):
        raise StudyError(f"mechanism name {name!r}: letters, digits, '_', '-', '.', at most 80 characters")
    if stem in _bundled_stems():
        raise StudyError(f"{stem!r} is a bundled Cantera mechanism; choose another name "
                         f"(a user file of that name would silently change every study using it)")
    if not (source or "").strip():
        raise StudyError("a mechanism needs a source (where it was published)")
    data = (yaml or "").encode()
    if len(data) > MAX_BYTES:
        raise StudyError(f"the mechanism is {len(data) / 2**20:.1f} MB; the cap is {MAX_BYTES // 2**20} MB")
    d = mech_dir()
    fd, tmp = tempfile.mkstemp(suffix=".yaml", dir=d, prefix=".put-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            g = _check_gas(tmp)
        except StudyError as e:
            raise StudyError(f"mechanism {stem!r} refused: {e}") from e
        finally:
            chem.forget(tmp)
        meta = {"name": stem, "file": f"{stem}.yaml", "bundled": False, "source": source.strip(),
                "citation": citation, "url": url, "licence": (licence or "").strip() or "unknown",
                "added_by": added_by, "sha256": hashlib.sha256(data).hexdigest(),
                "species_count": g.n_species, "reaction_count": g.n_reactions}
        os.replace(tmp, d / f"{stem}.yaml")
        tmp = None
        (d / f"{stem}.json").write_text(json.dumps(meta, indent=2))
        chem.forget(str(d / f"{stem}.yaml"))
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    return {k: meta[k] for k in ("name", "sha256", "species_count", "reaction_count", "licence")}


def list_all() -> list[dict]:
    keep = ("name", "source", "licence", "species_count", "reaction_count", "bundled")
    out = []
    for p in sorted(mech_dir().glob("*.json")):
        m = _user_meta(p.stem)
        if m:
            out.append({k: m.get(k) for k in keep})
    for stem in sorted(_bundled_stems()):
        m = _bundled(stem)
        if m.get("usable_as_gas", True):
            out.append({k: m.get(k) for k in keep})
    return out


def get(name: str) -> dict:
    path, meta = resolve(name)
    out = dict(meta)
    if not meta.get("bundled"):
        out["yaml"] = Path(path).read_text()
    return out


def users_of(stem: str, studies: dict) -> list[str]:
    hit = []
    for sid, s in studies.items():
        for q in s.get("quantities", []):
            if q.get("kind") == "mixture" and _stem(q.get("mechanism", "gri30.yaml")) == stem:
                hit.append(sid)
                break
    return hit


def delete(name: str, studies: dict) -> dict:
    stem = _stem(name)
    if _user_meta(stem) is None:
        if stem in _bundled_stems():
            raise StudyError(f"{stem!r} is bundled with Cantera; only user mechanisms can be deleted")
        raise StudyError(f"no user mechanism {stem!r}")
    users = users_of(stem, studies)
    if users:
        raise StudyError(f"mechanism {stem!r} is used by studies {users}; change them first")
    for ext in (".yaml", ".json"):
        (mech_dir() / f"{stem}{ext}").unlink(missing_ok=True)
    chem.forget(str(mech_dir() / f"{stem}.yaml"))
    return {"name": stem, "deleted": True}
