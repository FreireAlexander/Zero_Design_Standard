# Changelog

All notable changes to this project are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

### Changed
- `schemas/dictionary.schema.json` 0.2.0 (breaking): `auxiliary` kind and `prefixed`; `system_layers`; shared `vocabularies`;
  parts as nested objects with their own specifications; `specs`, `modifiers` and `counter` per root; `draft`/`approved`/`deprecated`
  status on every vocabulary item; top-level `legacy` map (`map`, `merge`, `replace`, `keep`, `remove`) replaces `legacy_layers`;
  read-only `layers` (appearance extracted from the template DWG); `short` required only for physical roots without WBS.
- `examples/dictionary.example.json` in Italian (template vocabulary), schema 0.2.0.
- `tools/dictionary_check` 0.2: name parser for the naming grammar; checks legacy targets and layer keys against the vocabulary;
  `--names` reports a list of layer names as ok, pending, new or invalid.

### Added
- `tools/civil3d_manifest`: `zero_manifest.py` 0.1.5 (Dynamo) writes a deterministic template manifest
  (styles with properties, display and label components, drawing and feature settings, layer properties);
  `manifest_diff.py` 0.1.0 compares two manifests and writes a Markdown report.
- Repository structure, README and conventions.
- `schemas/dictionary.schema.json` and `schemas/wbs_catalog.schema.json` (v0.1 drafts).
- `tools/wbs_importer`: WBS spreadsheet importer with mapping file, overrides and report.
- `tools/dictionary_check`: prototype validator.
- `docs/en/architecture.md` (draft).
- `tools/civil3d_inventory`: Dynamo (CPython3) script that dumps the style collections and AutoCAD tables of a drawing to JSON (template manifest prototype).
