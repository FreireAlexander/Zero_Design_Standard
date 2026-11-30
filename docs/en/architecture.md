# Architecture

> Status: **draft v0.1** — Phase 0. Decisions marked *(proposed)* may still change.

## 1. Goal and scope

Zero turns a design office's naming and modelling rules into **data** (a dictionary) and **tools**
that apply and check those rules inside Autodesk Civil 3D 2026. It covers:

- names of layers, styles and Civil 3D objects;
- subassembly codes and code set styles;
- links between model objects and the office's **WBS** (Work Breakdown Structure), **property sets (PSET)** and **cost items**, so quantities can flow to cost estimating software through **IFC** (Industry Foundation Classes).

Out of scope: a CAD platform of its own, Revit templates, changes to cost estimating software beyond IFC import.

## 2. Overview

```
                 ┌────────────────────────────┐
 WBS .xlsx ─────►│ WBS importer (Python)      │──► wbs_catalog.json ──┐
 (external,      │ mapping.json + overrides   │──► import report      │
  evolving)      └────────────────────────────┘                       │ references
                                                                      ▼
                 ┌────────────────────────────────────────────────────────────┐
                 │ dictionary.json  (single source of truth)                  │
                 │ config · states · roots · short/readable forms · codes ·  │
                 │ WBS path · PSET · cost item · legacy layers               │
                 └───────────────┬────────────────────────────────────────────┘
                                 │ loaded by
                 ┌───────────────▼────────────────────────────────────────────┐
                 │ Core library (C#/.NET, no CAD dependency)                  │
                 │ Validator · Translator (short ↔ readable) · Name builder · │
                 │ Template manifest model · Quantity extractor (rudimentary) │
                 └───────┬──────────────────────┬─────────────────────┬───────┘
                         │                      │                     │
              ┌──────────▼─────────┐  ┌─────────▼────────┐  ┌─────────▼────────┐
              │ Civil 3D plugin    │  │ CLI / CI checks   │  │ Later: AutoCAD,  │
              │ ribbon tab, UI,    │  │ (dictionary,      │  │ other CAD, Revit │
              │ reports            │  │ manifest diff)    │  │ clients          │
              └──────────┬─────────┘  └──────────────────┘  └──────────────────┘
                         │ reads/writes
              ┌──────────▼─────────┐        ┌──────────────────┐
              │ .dwt template      │──────► │ manifest.json     │──► git diff between versions
              │ (layers, styles)   │        │ (sorted, no handles)
              └────────────────────┘        └──────────────────┘
```

## 3. Components

### 3.1 Dictionary (`dictionary.json`)
Single source of truth. Defined by `schemas/dictionary.schema.json`.

- **config**: prefix (e.g. `ZERO_`), vocabulary language, separators, system layers, sketch-style prefix, null-style name, short-form rule.
- **states**: lifecycle modifiers (existing, demolition, …); no state = new design.
- **vocabularies**: named lists of specifications shared by several roots (e.g. network types).
- **roots**: one entry per concept. Key fields:
  - `id` — stable technical key, never renamed;
  - `readable` — root of the human-readable name in the office language;
  - `kind` — `physical` (has quantities), `design` (alignment, profile, surface…), `annotation`, `auxiliary` (drawing-support layers kept as they are);
  - `prefixed` — `false` for layers without the organization prefix (external references);
  - `wbs_path` — reference into the WBS catalog, or `null`;
  - `short` — explicit short form; when `null` it is derived from `wbs_path` (required for physical roots without WBS);
  - `specs`, `parts` (nested, each with its own specifications), `modifiers`, `counter`, `states_allowed`;
  - `civil3d.object_types`, `civil3d.codes`, `pset`, `cost_item`, `status`.
- **legacy**: migration map, one entry per old layer: `map`, `merge`, `replace`, `keep` or `remove`, with the new name.
- **layers**: read-only layer appearance extracted from the template DWG (the DWG is where appearance is authored).

Every vocabulary item (root, part, specification, modifier, state) has a status: `draft` (accepted
with a "pending" notice), `approved` or `deprecated`, so the vocabulary can grow while the
template is built.

The dictionary stores **references, not copies**: descriptions live in the WBS catalog, so a
change in the WBS source does not require editing the dictionary.

### 3.2 Naming grammar
Two forms per name, converted by the translator:

| Form | For | Example (prefix `ZERO_`) |
|---|---|---|
| Readable | people (layers, styles, Civil 3D object names) | `ZERO_Curb-15x25--DEM` |
| Short | interoperability (WBS, PSET, CAD without property sets) | `ZERO_RD-CRB-GEN--DEM` |

Readable grammar: `_` separates **segments** (macro → micro), `-` adds a **specification**,
`--` adds a **modifier**; the last modifier is the **state**. Style names starting with `_` are
**sketch styles** (working only). The **null style** displays nothing and exists for every object type; it is named with a double underscore (e.g. `__Vuoto`) so it is listed first in Civil 3D drop-downs, and it is the only underscore style allowed in delivery (export uses it to hide what must not be exported).

Short form *(proposed)*: WBS codes along the path, joined with `-`, skipping levels that can be
deduced (configurable in `config.short_form.wbs_levels`). Ambiguous derivations are rejected by
the validator and need an explicit `short`.

### 3.3 WBS catalog and importer
The WBS is owned by another discipline and **evolves**. The importer isolates Zero from its drafts:

- reads the spreadsheet by **position**, never by computed formula values;
- rebuilds parent links from the **references inside** parent-link formulas; when they are broken
  or missing it falls back to `sequence`, `same_row` or `default` and **records how** each link was obtained;
- legend colours are read from the file's own legend cells and stored as `flags`;
- manual decisions are kept as `overrides` in the mapping file, so they survive re-imports;
- writes `wbs_catalog.json` (schema `schemas/wbs_catalog.schema.json`) and a Markdown report
  (broken formulas, inferred links, reused codes, flagged nodes).

Re-importing a new WBS version and running `git diff` on the catalog shows exactly what changed;
the validator then lists dictionary roots whose `wbs_path` broke.

### 3.4 Core library (C#/.NET)
No dependency on CAD APIs, so it can be unit-tested and reused by every client.

| Module | Responsibility |
|---|---|
| `Dictionary` | Load and validate the dictionary and catalog; resolve roots, states, short forms |
| `Naming` | Build and parse names (readable ↔ short), check forbidden characters |
| `Validator` | Assistant mode (suggests a valid name while working) and control mode (report before delivery: unknown names, sketch styles in use, broken references) |
| `Manifest` | Model of the template manifest; deterministic serialization (sorted, no handles) |
| `Quantities` | Rudimentary quantity extraction by root and state, with WBS and cost-item keys |

The Python tools in `tools/` are prototypes of these modules; the C# implementation becomes the
reference from v0.2.

### 3.5 Clients
- **Civil 3D plugin** (v0.2): ribbon tab; every command shows what it will change before changing it and writes a report.
- **CLI / CI**: dictionary checks and manifest diffs without opening CAD.
- **Later**: AutoCAD and other DWG-based CAD (layer checks), Revit (shared WBS/PSET).

A module is split into a separate service only if a real need appears (modular monolith).

### 3.6 Template and manifest
The `.dwt` holds object layers, delivery styles, sketch styles, the null style, marker styles and
code set styles, all named from the dictionary. A **manifest** (JSON, sorted, without handles) is
generated from the template through the Civil 3D API, so two template versions can be compared
with `git diff`. DXF is not suitable for this (handles and ordering change between saves).

## 4. Data flow to cost estimating
1. Model objects get names (and PSET values) from the dictionary.
2. The state travels in the name (visible in any DWG viewer) and in the PSET.
3. IFC export carries the PSET; the WBS path and cost item are the join keys in the estimating tool.
4. Demolition *(proposed)*: an existing object to be demolished carries the state; the demolition
   work is a separate WBS item. Quantity extraction must not count both.

## 5. Public and private data
| Public (this repository) | Private (each organization) |
|---|---|
| Schemas, tools, core library, plugin | Real dictionary, WBS catalog and mapping |
| Generic example configuration (`ZERO_`) | Organization templates, standards, project data |
| Technical documentation | Internal procedures and meeting notes |

`.gitignore` excludes `private/`, `*.xlsx` (except examples) and generated catalogs.

## 6. Technology
| Area | Choice |
|---|---|
| CAD | Autodesk Civil 3D 2026 (Windows) |
| Core and plugin | C# / .NET (version required by Civil 3D 2026 to be confirmed in the SDK (Software Development Kit)) |
| Prototypes and tooling | Python 3.10+ (`openpyxl`, `jsonschema`) |
| Data | JSON + JSON Schema (draft 2020-12) |
| Subassemblies | Subassembly Composer |
| Exchange | DWG; IFC for property sets |
| Versioning | Git, SemVer, Conventional Commits |

## 7. Roadmap
| Version | Content |
|---|---|
| Phase 0 | Architecture, dictionary schema v0, WBS importer, export test |
| v0.1 | Civil 3D template, dictionary v0, template manifest |
| v0.2 | Core library + plugin: validator, translator, rudimentary quantities |
| v0.3 | Subassemblies and code set styles; PSET and IFC |
| v1.0 | Deployment, documentation, training |

## 8. Open points
- Short-form rule and code style for subassembly codes, pending the final WBS and PSET.
- Behaviour of style components on layer `0` (ByBlock/ByLayer) on DWG export.
- .NET version and plugin deployment model.
