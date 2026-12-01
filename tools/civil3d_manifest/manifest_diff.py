#!/usr/bin/env python3
"""Compare two Zero template manifests and write a readable Markdown report.

Usage:
    python manifest_diff.py OLD.manifest.json NEW.manifest.json [-o report.md] [--max-changes 30]

An "object" is one entry of a collection: a Civil 3D style (civil3d/<collection>/<style>),
a settings group (settings/<group>) or an AutoCAD table entry (autocad/<table>/<name>).
The report lists added, removed and modified objects; for modified objects, the changed
property paths with old and new values.

Typical use with Git (template versions are tags or commits):
    git show v0.1.0:templates/Zero_Template.manifest.json > old.json
    python tools/civil3d_manifest/manifest_diff.py old.json templates/Zero_Template.manifest.json

Exit code: 0 no differences, 1 differences found, 2 error.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

VERSION = "0.1.0"
SECTIONS = ("civil3d", "settings", "autocad")


def objects(manifest: dict) -> dict[tuple[str, str, str], object]:
    """Split a manifest into objects keyed by (section, collection, name)."""
    out: dict[tuple[str, str, str], object] = {}
    for section in SECTIONS:
        for coll, content in (manifest.get(section) or {}).items():
            if section == "settings":
                out[(section, coll, "")] = content
            elif isinstance(content, dict) and "named" in content and "anonymous_count" in content:
                for name in content["named"]:  # blocks
                    out[(section, coll, name)] = None
                out[(section, coll, "<anonymous blocks>")] = content["anonymous_count"]
            elif isinstance(content, dict):
                for name, value in content.items():
                    out[(section, coll, name)] = value
            elif isinstance(content, list):  # names only
                for name in content:
                    out[(section, coll, str(name))] = None
    return out


def flatten(value: object, prefix: str = "") -> dict[str, object]:
    if isinstance(value, dict):
        flat: dict[str, object] = {}
        for k in sorted(value):
            flat.update(flatten(value[k], f"{prefix}/{k}" if prefix else str(k)))
        return flat or {prefix: {}}
    if isinstance(value, list) and value and all(isinstance(x, dict) for x in value):
        flat = {}
        for i, x in enumerate(value):
            flat.update(flatten(x, f"{prefix}[{i}]"))
        return flat
    return {prefix: value}


def fmt(v: object) -> str:
    s = json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v
    s = s.replace("|", "\\|").replace("\n", " ")
    return f"`{s[:80]}…`" if len(s) > 80 else f"`{s}`"


def label(key: tuple[str, str, str]) -> str:
    section, coll, name = key
    return f"{coll} › {name}" if name else coll


def compare(old: dict, new: dict, max_changes: int) -> tuple[str, int]:
    a, b = objects(old), objects(new)
    added = sorted(k for k in b if k not in a)
    removed = sorted(k for k in a if k not in b)
    modified = []
    for k in sorted(k for k in a if k in b):
        fa, fb = flatten(a[k]), flatten(b[k])
        changes = [(p, fa.get(p, "<absent>"), fb.get(p, "<absent>"))
                   for p in sorted(set(fa) | set(fb)) if fa.get(p, "<absent>") != fb.get(p, "<absent>")]
        if changes:
            modified.append((k, changes))

    src_a, src_b = old.get("source", {}), new.get("source", {})
    lines = [f"# Template manifest comparison (manifest_diff {VERSION})", "",
             "| | Old | New |", "|---|---|---|"]
    for f in ("drawing", "tool", "acad_version", "filters"):
        lines.append(f"| {f} | {fmt(src_a.get(f))} | {fmt(src_b.get(f))} |")
    lines += ["", "## Summary", "", "| Section | Added | Removed | Modified |", "|---|---:|---:|---:|"]
    for s in SECTIONS:
        lines.append(f"| {s} | {sum(k[0] == s for k in added)} | {sum(k[0] == s for k in removed)} | "
                     f"{sum(k[0] == s for k, _ in modified)} |")
    warn = []
    for name, m in (("old", old), ("new", new)):
        errs = sum((m.get("diagnostics", {}).get("errors") or {}).values())
        if errs:
            warn.append(f"- The {name} manifest reports {errs} read errors: differences may be incomplete.")
        if m.get("source", {}).get("filters"):
            warn.append(f"- The {name} manifest was generated with filters {m['source']['filters']}.")
    if warn:
        lines += ["", "> **Warnings**", ">"] + ["> " + w for w in warn]

    for title, keys in (("Added", added), ("Removed", removed)):
        if keys:
            lines += ["", f"## {title} ({len(keys)})", ""]
            for s in SECTIONS:
                ks = [k for k in keys if k[0] == s]
                if ks:
                    lines.append(f"**{s}**")
                    lines += [f"- {label(k)}" for k in ks]
                    lines.append("")
    if modified:
        lines += ["", f"## Modified ({len(modified)})"]
        for k, changes in modified:
            lines += ["", f"### {k[0]} · {label(k)}", "", "| Property | Old | New |", "|---|---|---|"]
            for p, va, vb in changes[:max_changes]:
                lines.append(f"| {p or '(value)'} | {fmt(va)} | {fmt(vb)} |")
            if len(changes) > max_changes:
                lines.append(f"| … {len(changes) - max_changes} more | | |")
    total = len(added) + len(removed) + len(modified)
    if not total:
        lines += ["", "No differences."]
    return "\n".join(lines) + "\n", total


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("old", type=Path)
    ap.add_argument("new", type=Path)
    ap.add_argument("-o", "--output", type=Path, help="Markdown report (default: stdout)")
    ap.add_argument("--max-changes", type=int, default=30, help="changes listed per object")
    args = ap.parse_args(argv)
    try:
        old = json.loads(args.old.read_text(encoding="utf-8"))
        new = json.loads(args.new.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 2
    report, total = compare(old, new, args.max_changes)
    if args.output:
        args.output.write_text(report, encoding="utf-8")
        print(f"{total} objects differ; report written to {args.output}")
    else:
        sys.stdout.write(report)
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
