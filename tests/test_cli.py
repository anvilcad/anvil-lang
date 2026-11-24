from __future__ import annotations

import json

from anvil_lang.cli import main


def test_version(capsys) -> None:
    try:
        main(["--version"])
    except SystemExit:
        pass
    assert "anvil-lang" in capsys.readouterr().out


def test_check_exit_codes_and_json(tmp_path, capsys) -> None:
    good = {"parameters": {"a": "2 m"}, "quantities": [{"name": "b", "kind": "scalar", "unit": "m"}],
            "equations": [{"id": "e", "kind": "algebraic", "expr": "b = 2*a"}]}
    bad = {**good, "equations": [{"id": "e", "kind": "algebraic", "expr": "b = 2*a*a"}]}
    (tmp_path / "good.json").write_text(json.dumps(good))
    (tmp_path / "bad.json").write_text(json.dumps(bad))
    assert main(["check", str(tmp_path / "good.json")]) == 0
    capsys.readouterr()
    assert main(["check", "--json", "-q", str(tmp_path / "bad.json")]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out and out[0]["level"] == "error" and out[0]["where"] == "equations.e"


def test_usage_and_unreadable_file(tmp_path, capsys) -> None:
    assert main(["frobnicate"]) == 2
    assert main(["check", str(tmp_path / "missing.json")]) == 1
    assert "anvil-lang: error" in capsys.readouterr().err
