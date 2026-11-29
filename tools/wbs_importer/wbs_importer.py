#!/usr/bin/env python3
"""
WBS importer: reads a hierarchical WBS spreadsheet (.xlsx) laid out as
side-by-side column lists and produces a normalized catalog (JSON) plus a
mapping report (Markdown).

Design goals
- Tolerant to drafts: the tree is rebuilt from cell *positions* and from the
  *references* inside "parent link" formulas, never from their computed values
  (drafts often have broken or wrong formula results).
- Transparent: every parent link records how it was inferred
  (formula | sequence | same_row | default) and the report lists everything
  that was not resolved by a formula.
- Generic: sheet name, columns, legend cells and placeholder values come from a
  mapping file (JSON). No organization-specific value is hard-coded.

Usage
    python wbs_importer.py --mapping mapping.json --input wbs.xlsx \
        --out catalog.json --report report.md
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

try:
    import openpyxl
    from openpyxl.utils import column_index_from_string
except ImportError:  # pragma: no cover
    sys.exit("openpyxl is required: pip install openpyxl")

SCHEMA_VERSION = "0.1.0"
LEVELS = ("discipline", "subdiscipline", "category", "element", "type")
REF_RE = re.compile(r"\$?([A-Z]{1,3})\$?(\d+)")


# --------------------------------------------------------------------------- helpers
def _col(letter: str) -> int:
    return column_index_from_string(letter)


def _clean(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _fill_key(cell) -> str | None:
    """Comparable key for a cell's fill colour (rgb or theme+tint)."""
    fill = cell.fill
    if fill is None or fill.fill_type in (None, "none"):
        return None
    color = fill.fgColor
    if color is None:
        return None
    if color.type == "rgb" and color.rgb not in (None, "00000000"):
        return f"rgb:{color.rgb}"
    if color.type == "theme":
        return f"theme:{color.theme}:{round(color.tint or 0.0, 2)}"
    return None


def _refs(formula: str, column: str) -> list[int]:
    """Row numbers referenced in `formula` for the given column letter."""
    return [int(r) for c, r in REF_RE.findall(formula or "") if c == column]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------- importer
class WbsImporter:
    def __init__(self, mapping: dict, xlsx: Path):
        self.m = mapping
        self.xlsx = xlsx
        wb = openpyxl.load_workbook(xlsx)  # formulas, not cached values
        self.ws = wb[mapping["sheet"]]
        self.first = mapping["first_row"]
        self.last = mapping.get("last_row") or self.ws.max_row
        self.placeholders = set(mapping.get("placeholders", []))
        self.cols = {lvl: mapping["levels"][lvl] for lvl in LEVELS}
        self.link = mapping["parent_links"]
        self.nodes: dict[str, dict] = {}
        self.issues: list[dict] = []
        self.legend = self._read_legend()

    # ---------------------------------------------------------------- reading
    def _read_legend(self) -> dict[str, str]:
        legend = {}
        for item in self.m.get("legend", []):
            key = _fill_key(self.ws[item["cell"]])
            if key:
                legend[key] = item["flag"]
        return legend

    def _value(self, row: int, letter: str) -> str | None:
        v = _clean(self.ws.cell(row, _col(letter)).value)
        return None if v in self.placeholders else v

    def _entries(self, level: str, r0: int, r1: int) -> list[dict]:
        """Non-placeholder (row, code, description, flags) of a level in a row range."""
        spec = self.cols[level]
        out = []
        for r in range(r0, r1):
            code = self._value(r, spec["code"])
            if not code:
                continue
            desc = _clean(self.ws.cell(r, _col(spec["desc"])).value)
            flags = []
            key = _fill_key(self.ws.cell(r, _col(spec["code"])))
            if key:
                flags.append(self.legend.get(key, f"unknown_fill:{key}"))
            out.append({"row": r, "code": code, "description": desc, "flags": flags})
        return out

    def _formula_rows(self, letter: str, r0: int, r1: int) -> list[tuple[int, str]]:
        out = []
        for r in range(r0, r1):
            v = self.ws.cell(r, _col(letter)).value
            if isinstance(v, str) and v.startswith("="):
                out.append((r, v))
        return out

    # ---------------------------------------------------------------- nodes
    def _add(self, level, entry, parent_path, inference):
        path = f"{parent_path}/{entry['code']}" if parent_path else entry["code"]
        if path in self.nodes:
            self.issues.append({"type": "duplicate_path", "path": path, "row": entry["row"]})
            path = f"{path}~r{entry['row']}"
        self.nodes[path] = {
            "path": path,
            "level": level,
            "code": entry["code"],
            "description": entry["description"],
            "parent": parent_path,
            "row": entry["row"],
            "inference": inference,
            "flags": entry["flags"],
        }
        if inference not in ("root", "formula", "block"):
            self.issues.append({"type": f"inferred_{inference}", "path": path, "row": entry["row"]})
        return path

    # ---------------------------------------------------------------- algorithm
    def run(self) -> dict:
        disc_rows = self._entries("discipline", self.first, self.last + 1)
        bounds = [d["row"] for d in disc_rows] + [self.last + 1]
        for i, disc in enumerate(disc_rows):
            self._discipline(disc, bounds[i], bounds[i + 1])
        self._apply_overrides()
        return self._catalog()

    # ---------------------------------------------------------------- overrides
    def _apply_overrides(self):
        """Manual parent decisions kept in the mapping file, so they survive re-imports.
        Key: "<current path>", value: "<new parent path>"."""
        for old, new_parent in self.m.get("overrides", {}).items():
            if old not in self.nodes:
                self.issues.append({"type": "override_not_found", "path": old, "row": None})
                continue
            if new_parent not in self.nodes:
                self.issues.append({"type": "override_bad_parent", "path": new_parent, "row": None})
                continue
            self._reparent(old, new_parent)

    def _reparent(self, old_path, new_parent):
        node = self.nodes.pop(old_path)
        new_path = f"{new_parent}/{node['code']}"
        node.update(path=new_path, parent=new_parent, inference="override")
        self.nodes[new_path] = node
        for child in [n for n in list(self.nodes.values()) if n["parent"] == old_path]:
            self._reparent_child(child["path"], new_path)

    def _reparent_child(self, old_path, new_parent):
        node = self.nodes.pop(old_path)
        new_path = f"{new_parent}/{node['code']}"
        node.update(path=new_path, parent=new_parent)
        self.nodes[new_path] = node
        for child in [n for n in list(self.nodes.values()) if n["parent"] == old_path]:
            self._reparent_child(child["path"], new_path)

    def _discipline(self, disc, r0, r1):
        dpath = self._add("discipline", disc, None, "root")

        # Sub-disciplines: a plain list inside the discipline block.
        subs = self._entries("subdiscipline", r0, r1)
        sub_by_row = {}
        for s in subs:
            sub_by_row[s["row"]] = self._add("subdiscipline", s, dpath, "block")
        sub_paths = list(sub_by_row.values())

        # Categories: blocks opened by a parent-link formula (column V).
        cat_link = self.link["category"]
        f_rows = self._formula_rows(cat_link["column"], r0, r1)
        cats = self._entries("category", r0, r1)
        cat_by_row = {}
        starts = [r for r, _ in f_rows]
        for c in cats:
            block = max((r for r in starts if r <= c["row"]), default=None)
            parent, how = None, None
            if block is not None:
                formula = dict(f_rows)[block]
                refs = _refs(formula, cat_link["ref_column"])
                if refs and refs[-1] in sub_by_row:
                    parent, how = sub_by_row[refs[-1]], "formula"
                elif not any(i.get("row") == block and i["type"] == "broken_formula" for i in self.issues):
                    self.issues.append({"type": "broken_formula", "row": block, "formula": formula})
            if parent is None:
                parent, how = (sub_paths[0], "default") if sub_paths else (dpath, "default")
            cat_by_row[c["row"]] = self._add("category", c, parent, how)

        # Repair blocks whose formula was broken: assign by sequence of sub-disciplines.
        self._repair_by_sequence(cat_by_row, f_rows, sub_by_row, cat_link)

        # Elements: blocks opened by a parent-link formula (column AB) -> category row.
        el_link = self.link["element"]
        e_rows = self._formula_rows(el_link["column"], r0, r1)
        e_starts = dict(e_rows)
        elems = self._entries("element", r0, r1)
        el_by_row = {}
        for e in elems:
            block = max((r for r in e_starts if r <= e["row"]), default=None)
            parent, how = None, None
            if block is not None:
                refs = _refs(e_starts[block], el_link["ref_column"])
                if refs and refs[-1] in cat_by_row:
                    parent, how = cat_by_row[refs[-1]], "formula"
            if parent is None and e["row"] in cat_by_row:
                parent, how = cat_by_row[e["row"]], "same_row"
            if parent is None:
                parent, how = dpath, "default"
            el_by_row[e["row"]] = self._add("element", e, parent, how)

        # Types: belong to the nearest element at or above, within the discipline.
        for t in self._entries("type", r0, r1):
            above = [r for r in el_by_row if r <= t["row"]]
            if above:
                self._add("type", t, el_by_row[max(above)], "block")
            else:
                self._add("type", t, dpath, "default")

    def _repair_by_sequence(self, cat_by_row, f_rows, sub_by_row, link):
        """For broken formulas, map the n-th category block to the n-th sub-discipline
        that has no block yet (excluding cross-cutting codes listed in skip_in_sequence)."""
        broken = [r for r, f in f_rows if not (_refs(f, link["ref_column"]) and _refs(f, link["ref_column"])[-1] in sub_by_row)]
        if not broken:
            return
        skip = set(link.get("skip_in_sequence", []))
        used = {sub_by_row[_refs(f, link["ref_column"])[-1]] for r, f in f_rows if r not in broken}
        free = [p for p in sub_by_row.values() if p not in used and p.rsplit("/", 1)[-1] not in skip]
        starts = [r for r, _ in f_rows]
        for i, b in enumerate(broken):
            if i >= len(free):
                break
            end = min([s for s in starts if s > b], default=10**9)
            for row, path in list(cat_by_row.items()):
                if b <= row < end:
                    node = self.nodes.pop(path)
                    new_path = f"{free[i]}/{node['code']}"
                    node.update(path=new_path, parent=free[i], inference="sequence")
                    self.nodes[new_path] = node
                    cat_by_row[row] = new_path
                    self.issues.append({"type": "inferred_sequence", "path": new_path, "row": row})

    # ---------------------------------------------------------------- output
    def _catalog(self) -> dict:
        nodes = sorted(self.nodes.values(), key=lambda n: (n["row"], n["path"]))
        for n in nodes:
            if n["parent"] and n["parent"] not in self.nodes:
                self.issues.append({"type": "orphan", "path": n["path"], "row": n["row"]})
        return {
            "schema_version": SCHEMA_VERSION,
            "source": {
                "file": self.xlsx.name,
                "sha256": _sha256(self.xlsx),
                "sheet": self.m["sheet"],
                "imported_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
            },
            "levels": list(LEVELS),
            "nodes": nodes,
        }

    def report(self, catalog: dict) -> str:
        nodes = catalog["nodes"]
        lines = [f"# WBS import report — {catalog['source']['file']}", "",
                 f"- sha256: `{catalog['source']['sha256'][:8]}`",
                 f"- imported: {catalog['source']['imported_at']}", "",
                 "## Counts", "", "| Level | Nodes |", "|---|---|"]
        cnt = Counter(n["level"] for n in nodes)
        lines += [f"| {lvl} | {cnt.get(lvl, 0)} |" for lvl in LEVELS]

        lines += ["", "## Parent links not resolved by formula", "",
                  "| Row | Path | Inference |", "|---|---|---|"]
        lines += [f"| {n['row']} | `{n['path']}` | {n['inference']} |"
                  for n in nodes if n["inference"] in ("sequence", "same_row", "default", "override")]

        lines += ["", "## Broken parent-link formulas", ""]
        broken = [i for i in self.issues if i["type"] == "broken_formula"]
        lines += [f"- row {i['row']}: `{i['formula']}`" for i in broken] or ["- none"]

        lines += ["", "## Codes reused under different parents (same level)", "",
                  "| Level | Code | Paths |", "|---|---|---|"]
        groups = defaultdict(list)
        for n in nodes:
            groups[(n["level"], n["code"])].append(n["path"])
        for (lvl, code), paths in sorted(groups.items()):
            if len(paths) > 1:
                lines.append(f"| {lvl} | {code} | " + ", ".join(f"`{p}`" for p in paths) + " |")

        lines += ["", "## Codes used at more than one level", ""]
        lvls = defaultdict(set)
        for n in nodes:
            lvls[n["code"]].add(n["level"])
        multi = {c: sorted(v) for c, v in lvls.items() if len(v) > 1}
        lines += [f"- `{c}`: {', '.join(v)}" for c, v in sorted(multi.items())] or ["- none"]

        lines += ["", "## Flagged nodes (legend colours)", "", "| Flag | Paths |", "|---|---|"]
        flagged = defaultdict(list)
        for n in nodes:
            for f in n["flags"]:
                flagged[f].append(n["path"])
        for f, paths in sorted(flagged.items()):
            lines.append(f"| {f} | " + ", ".join(f"`{p}`" for p in paths) + " |")

        lines += ["", "## Other issues", ""]
        other = [i for i in self.issues if i["type"] in
                 ("duplicate_path", "orphan", "override_not_found", "override_bad_parent")]
        lines += [f"- {i['type']}: `{i['path']}` (row {i['row']})" for i in other] or ["- none"]
        return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mapping", required=True, type=Path)
    ap.add_argument("--input", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--report", type=Path)
    a = ap.parse_args(argv)
    mapping = json.loads(a.mapping.read_text(encoding="utf-8"))
    imp = WbsImporter(mapping, a.input)
    catalog = imp.run()
    a.out.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if a.report:
        a.report.write_text(imp.report(catalog), encoding="utf-8")
    print(f"{len(catalog['nodes'])} nodes -> {a.out}")


if __name__ == "__main__":
    main()
