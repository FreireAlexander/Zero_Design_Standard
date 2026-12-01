# Zero Design Standard

> Work in progress — pre-release (`v0.x`). Interfaces and file formats may change.

**Zero** is a generic toolkit to standardize, check and automate road and infrastructure design in
**Autodesk Civil 3D 2026**. The organization's vocabulary and prefix are configuration, not code:
the same toolkit can serve any design office.

## What it contains

| Component | Purpose | Status |
|---|---|---|
| `schemas/` | JSON Schemas of the **dictionary** (single source of truth for names) and of the **WBS catalog** | v0.1 draft |
| `tools/wbs_importer/` | Reads a hierarchical WBS spreadsheet (`.xlsx`) and produces a normalized catalog plus a mapping report | v0.1 draft |
| `tools/dictionary_check/` | Prototype validator: schema checks, broken WBS references, short-form uniqueness | v0.1 draft |
| `tools/civil3d_manifest/` | Template manifest (Dynamo) and manifest comparison report | v0.1 draft (untested) |
| `docs/en/` | Technical documentation (architecture, conventions) | in progress |
| `src/` | Core library and Civil 3D plugin (C#/.NET) | planned (v0.2) |
| `templates/` | Generic Civil 3D template (`.dwt`) | planned (v0.1) |

## Principles

- **The dictionary rules**: layer, style and object names are generated from it.
- **Transparency**: tools always show what they do, what they change and why, and write a report.
- **Human-verified automation**: everything generated (including AI-generated content) is reviewed by a person before it is accepted.
- **Modular monolith**: one robust core library, thin clients (Civil 3D first; AutoCAD, other CAD and Revit later).
- **Generic code**: prefix and vocabulary are configuration.

## Quick start (tools)

Requires Python 3.10+.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r tools/requirements.txt

# 1. Import a WBS spreadsheet
python tools/wbs_importer/wbs_importer.py \
  --mapping my_mapping.json --input my_wbs.xlsx \
  --out wbs_catalog.json --report wbs_report.md

# 2. Check a dictionary against the catalog
python tools/dictionary_check/dictionary_check.py \
  --dictionary my_dictionary.json --catalog wbs_catalog.json --schemas schemas
```

See `examples/` for a mapping and a dictionary with a neutral `ZERO_` prefix.

## Repository conventions

- Default branch: `main`. Work in short-lived branches `feat/…`, `fix/…`, `docs/…`.
- Commit messages: [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `chore:`…).
- Versions: [Semantic Versioning](https://semver.org/) tags `vMAJOR.MINOR.PATCH`; changes in `CHANGELOG.md`.
- Line endings: LF (enforced by `.gitattributes`).
- **Always `git pull` before starting work.**
- No organization data in this repository: real catalogs, dictionaries and mappings stay private.

## Documentation

- English: `docs/en/` (reference). Italian and Spanish versions will follow.

## Author

Freire Palomino Palma — [@FreireAlexander](https://github.com/FreireAlexander)

## License

Not yet defined. Until a license is published, all rights are reserved by the author.
