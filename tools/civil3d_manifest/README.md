# Template manifest (`civil3d_manifest`)

A **manifest** is a deterministic JSON report of a Civil 3D template: every style with its
properties, display components and label components; drawing and feature settings (including
object layers); AutoCAD layers with their properties, linetypes and text styles.
It turns a binary `.dwg`/`.dwt` into text, so that two template versions can be compared.

Deterministic means: keys sorted, object references written as names, no handles, no dates,
no "created/modified by", floats rounded. Running it twice on the same drawing gives the same file.

| File | Runs in | Purpose |
|---|---|---|
| `zero_manifest.py` | Dynamo for Civil 3D 2026 (Dynamo 3.3, CPython3) | Writes `<drawing>.manifest.json` |
| `manifest_diff.py` | Python 3.10+ (standard library only) | Compares two manifests, writes a Markdown report |

Status: `zero_manifest.py` 0.1.5 is **tested** on Civil 3D 2026. It records read errors in `diagnostics`
and warns in `OUT` if the Windows user name appears in the manifest (it must not reach a public repository).

## Generate

1. Open the template drawing in Civil 3D and save it.
2. Dynamo → *Python Script* node (engine **CPython3**), paste `zero_manifest.py`.
3. Inputs (optional): `IN[0]` output folder (default: the drawing's folder), `IN[1]` list of
   collection filters (e.g. `["AlignmentStyles"]`; empty = all), `IN[2]` feature settings (default `true`).
4. Run. `OUT` returns the file path, a summary and the first errors.

The output file sits next to the drawing (`templates/Zero_Template.manifest.json`).

## Workflow

Commit the drawing and its manifest **together**, every time the template changes:

```bash
git add templates/Zero_Template.dwg templates/Zero_Template.manifest.json
git commit -m "feat(template): alignment styles"
git diff HEAD~1 -- templates/Zero_Template.manifest.json   # what changed, property by property
```

Readable report between two versions (for reviewers who do not use Git):

```bash
git show v0.1.0:templates/Zero_Template.manifest.json > old.json
python tools/civil3d_manifest/manifest_diff.py old.json templates/Zero_Template.manifest.json -o reports/template_changes.md
```

`manifest_diff.py` also reads the older `zero_inventory` files (names only).
Exit code: 0 no differences, 1 differences, 2 error.

## Planned
- Checks against the dictionary (names, part layers, sketch styles, `__Vuoto` in every collection).
- Extraction of layer properties into the dictionary.
- C# implementation in the core library (v0.2); this script stays as the reference prototype.
