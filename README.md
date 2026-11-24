# anvil-lang

The anvil study language as a library: parsing equations with units, dimension
checks, materials and Cantera chemistry. It is shared by the anvil FEM engine
and anvil-motion, and provides one command, `anvil-lang check`, which lints a
study file offline.

## How it works

A study is JSON: quantities with units, parameters, constants, definitions and
equations written as text (`rho*cp*dt(T) = div(k*grad(T)) + q`). This package
holds everything about that language that does not need a mesh or a solver:

| Module | What |
|---|---|
| `units` | pint registry, quantity parsing, SI conversion, dimension formatting |
| `expr` | the grammar: parse to sympy (placeholders for domain functions such as `area()` and `flux()`), `check()` for dimensions, `Sym`, `StudyError` |
| `chem` | Cantera phases and mixtures (thermo), with the import-order workaround described in the module |
| `mechanisms` | bundled and user mechanism files |
| `materials` | the materials database (SQLite in `$ANVIL_DATA`, seeded with cited records) |
| `lint` | the offline checks behind `anvil-lang check` |

What stays in the consumers: the anvil engine keeps weak-form lowering (`lower`),
meshes, FEM solves and the domain checks (energy and force balance); anvil-motion
keeps the rigid-body stepping and its own balance. Each consumer owns its clock.

This is step 1 of the split agreed on 2026-11-24: the five modules moved
unchanged from the engine (source at anvil commit 6ddfda0), and the engine
re-exports them. Step 2 extracts the symbol resolution (`symbols`, with a
provider hook for domain symbols such as `angle(hinge1)` or `area(part.face)`)
and the compiled equation system (`system`, with `evaluate`/`rhs` as fused numpy
callables for anvil-motion's 1 ms loop).

## Install

With [ownbox](https://github.com/BogdanStamenovic/ownbox):

```
ownbox install anvil-lang
```

Manually:

```
uv venv -p 3.14 .venv
uv pip install -p .venv/bin/python -e ".[dev]"
```

As a library dependency, consumers pin a git revision in their `pyproject.toml`
(`anvil-lang @ git+ssh://git@github.com/BogdanStamenovic/anvil-lang.git@<rev>`: SSH, never HTTPS with a token, by Bogdan's rule of 2026-11-24), and
the engine and anvil-motion pin the same one.

## Usage

```
anvil-lang check STUDY.json [--json] [-v] [-q]
```

| Option | Meaning |
|---|---|
| `--json` | print the findings as one JSON list (for tools and Ask's authoring loop) |
| `-v` | also print `info` findings (what was left to the engine and why) |
| `-q` | no summary line on stderr |

Findings go to stdout, one per line: `error: equations.heat: 'kk' is not a quantity, ...`.
Exit codes: `0` the study has no errors, `1` it has errors or could not be read,
`2` usage error.

### Examples

```
anvil-lang check examples/torch/studies/torch-heat.json
anvil-lang check --json my-study.json | jq '.[] | select(.level == "error")'
```

## Limitations

- **Offline means partial.** The lint cannot see the project: material values,
  geometry functions (`area`, `volume`, `inside`), field reductions and
  boundary regions are resolved only by the engine. Names that only the engine
  can resolve are reported as `info`, never as `error`. So a clean lint does not
  mean the engine will accept the study, and an `error` is a real error.
- **Dimension checks only on fully declared equations.** PDEs (operators
  need the mesh's region dimensions), equations using definitions or material
  properties, and equations with geometry or field functions are left to the
  engine (`info`). Step 2's symbol resolution widens this.
- **Material property names** are recognised from the seed records
  (`k`, `rho`, `cp`, `E`, `nu`, `alpha`, ...). A property that exists only in
  a user's database is reported as unresolved.
- **Cantera on CPython 3.14.** `import cantera` segfaults when it is the first
  extension module imported in a process, so `chem` imports `ruamel.yaml`
  first. Keep that order.
