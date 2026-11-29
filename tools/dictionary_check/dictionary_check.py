#!/usr/bin/env python3
"""
Dictionary check (prototype of the core validator, P-0012 will port it to C#).

Checks
1. The dictionary and the WBS catalog are valid against their JSON Schemas.
2. Every wbs_path exists in the catalog (broken references after a WBS update).
3. Every root gets a short form (explicit or derived) and short forms are unique.
4. Roots pointing at WBS nodes whose parent link was inferred are listed for review.

Usage
    python dictionary_check.py --dictionary dict.json --catalog catalog.json --schemas ../../schemas
Exit code 0 = no errors (warnings allowed), 1 = errors.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    sys.exit("jsonschema is required: pip install jsonschema")


def load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def schema_errors(doc, schema, label):
    v = Draft202012Validator(schema)
    return [f"{label}: {'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
            for e in sorted(v.iter_errors(doc), key=lambda e: list(e.absolute_path))]


def derive_short(path: str, catalog_nodes: dict, levels: list[str], joiner: str) -> str:
    parts, cur = [], path
    while cur:
        node = catalog_nodes[cur]
        if node["level"] in levels:
            parts.append(node["code"])
        cur = node["parent"]
    return joiner.join(reversed(parts))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dictionary", required=True, type=Path)
    ap.add_argument("--catalog", type=Path)
    ap.add_argument("--schemas", required=True, type=Path)
    a = ap.parse_args(argv)

    errors, warnings, rows = [], [], []
    d = load(a.dictionary)
    errors += schema_errors(d, load(a.schemas / "dictionary.schema.json"), "dictionary")

    nodes = {}
    if a.catalog:
        c = load(a.catalog)
        errors += schema_errors(c, load(a.schemas / "wbs_catalog.schema.json"), "catalog")
        nodes = {n["path"]: n for n in c["nodes"]}

    sf = d.get("config", {}).get("short_form", {})
    levels = sf.get("wbs_levels", ["discipline", "category", "element", "type"])
    joiner = sf.get("joiner", "-")
    # Short forms that the catalog itself makes ambiguous (same short, different paths).
    by_short = {}
    for p in nodes:
        by_short.setdefault(derive_short(p, nodes, levels, joiner), []).append(p)

    seen = {}
    for r in d.get("roots", []):
        short, note = r.get("short"), ""
        wp = r.get("wbs_path")
        if wp:
            if nodes and wp not in nodes:
                errors.append(f"root '{r['id']}': wbs_path '{wp}' not found in catalog")
            elif nodes:
                if not short:
                    short = derive_short(wp, nodes, levels, joiner)
                    others = [p for p in by_short.get(short, []) if p != wp]
                    if others:
                        errors.append(f"root '{r['id']}': short '{short}' is ambiguous in the catalog "
                                      f"(also {', '.join(others)}); set an explicit 'short'")
                chain, cur = [], wp
                while cur:
                    if nodes[cur]["inference"] not in ("root", "block", "formula"):
                        chain.append(f"{cur} ({nodes[cur]['inference']})")
                    cur = nodes[cur]["parent"]
                if chain:
                    note = "review: " + ", ".join(chain)
                    warnings.append(f"root '{r['id']}': WBS link inferred -> {', '.join(chain)}")
        if short:
            if short in seen:
                errors.append(f"short form '{short}' used by '{seen[short]}' and '{r['id']}'")
            seen[short] = r["id"]
        rows.append((r["id"], r["readable"], wp or "-", short or "?", note))

    print("| id | readable | wbs_path | short | note |\n|---|---|---|---|---|")
    for row in rows:
        print("| " + " | ".join(row) + " |")
    print()
    for w in warnings:
        print("WARNING", w)
    for e in errors:
        print("ERROR", e)
    print(f"\n{len(rows)} roots, {len(warnings)} warnings, {len(errors)} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
