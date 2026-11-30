#!/usr/bin/env python3
"""
Dictionary check v0.2 (prototype of the core validator; P-0012 will port it to C#).

Checks
1. The dictionary (and the WBS catalog, if given) are valid against their JSON Schemas.
2. Consistency: unique ids and readable roots, shared vocabularies that exist, unique terms.
3. Every wbs_path exists in the catalog; every physical root gets a unique short form.
4. Every legacy target and every key of 'layers' can be built from the vocabulary (name parser).
5. Optional (--names): checks a list of layer names, e.g. the layers of a template DWG,
   and reports each one as ok, pending (draft terms), new (not in the dictionary) or invalid.

Name grammar (separators from config):
    [Prefix]Root[-Spec]...[_Part[-Spec]...]...[--Modifier]...[--N][--STATE]

Usage
    python dictionary_check.py --dictionary dict.json --schemas ../../schemas [--catalog catalog.json] [--names layers.txt]
Exit code 0 = no errors (warnings and pending terms allowed), 1 = errors.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover
    sys.exit("jsonschema is required: pip install jsonschema")

FORBIDDEN = re.compile(r'[<>/\\":;?*|,=\'\[\]~]')


def load(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def schema_errors(doc, schema, label):
    v = Draft202012Validator(schema)
    return [f"{label}: {'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
            for e in sorted(v.iter_errors(doc), key=lambda e: list(e.absolute_path))]


def term(t):
    """Normalize a vocabulary term: plain string = approved."""
    return (t, "approved") if isinstance(t, str) else (t["name"], t["status"])


# ---------------------------------------------------------------- name parser

@dataclass
class Parsed:
    name: str
    root: str = ""
    specs: list = field(default_factory=list)
    parts: list = field(default_factory=list)      # [(part, [specs])]
    modifiers: list = field(default_factory=list)
    counter: str | None = None
    state: str | None = None
    prefixed: bool = True


def parse_name(name: str, cfg: dict, state_codes: set) -> Parsed:
    """Split a layer name into its grammar elements. Raises ValueError on syntax errors."""
    sep = cfg["separators"]
    p = Parsed(name)
    prefix = cfg["prefix"]
    if name.startswith(prefix):
        body = name[len(prefix):]
    else:
        body, p.prefixed = name, False
    if FORBIDDEN.search(body):
        raise ValueError("forbidden character")
    chunks = body.split(sep["modifier"])
    head, mods = chunks[0], chunks[1:]
    if any(m == "" for m in mods) or not head:
        raise ValueError("empty segment")
    if mods and re.fullmatch(r"[A-Z]{3}", mods[-1]) and mods[-1] in state_codes:
        p.state = mods.pop()
    elif mods and re.fullmatch(r"[A-Z]{3}", mods[-1]):
        raise ValueError(f"unknown state '{mods[-1]}'")
    if mods and mods[-1].isdigit():
        p.counter = mods.pop()
    if any(m.isdigit() for m in mods):
        raise ValueError("counter must come right before the state")
    p.modifiers = mods
    segs = head.split(sep["segment"])
    if any(s == "" for s in segs):
        raise ValueError("empty segment")
    first = segs[0].split(sep["specification"])
    p.root, p.specs = first[0], first[1:]
    for s in segs[1:]:
        ps = s.split(sep["specification"])
        p.parts.append((ps[0], ps[1:]))
    if any(x == "" for x in p.specs) or any(x == "" for _, sp in p.parts for x in sp):
        raise ValueError("empty specification")
    return p


# ---------------------------------------------------------------- vocabulary

class Vocabulary:
    def __init__(self, d: dict):
        self.cfg = d["config"]
        self.states = {s["code"]: s.get("status", "approved") for s in d.get("states", [])}
        self.vocabs = {k: dict(term(t) for t in v) for k, v in d.get("vocabularies", {}).items()}
        self.roots = {r["readable"]: r for r in d.get("roots", [])}

    def spec_terms(self, node: dict) -> dict:
        sp = node.get("specs", {})
        out = dict(term(t) for t in sp.get("terms", []))
        for ref in sp.get("from", []):
            out.update(self.vocabs.get(ref, {}))
        return out

    def check(self, name: str):
        """Return (verdict, messages). verdict: ok | pending | new | invalid."""
        try:
            p = parse_name(name, self.cfg, set(self.states))
        except ValueError as e:
            return "invalid", [str(e)]
        msgs, pending, new = [], [], []
        root = self.roots.get(p.root)
        if root is None:
            return "new", [f"root '{p.root}' not in the dictionary"]
        if root.get("prefixed", True) != p.prefixed:
            return "invalid", ["prefix missing" if root.get("prefixed", True) else "this root takes no prefix"]

        def status_of(kind, word, st):
            if st == "draft":
                pending.append(f"{kind} '{word}' is draft")
            elif st == "deprecated":
                msgs.append(f"{kind} '{word}' is deprecated")

        status_of("root", p.root, root["status"])
        terms = self.spec_terms(root)
        if root.get("specs", {}).get("required") and not p.specs:
            return "invalid", [f"root '{p.root}' needs a specification"]
        for s in p.specs:
            if s in terms:
                status_of("specification", s, terms[s])
            else:
                new.append(f"specification '{s}'")
        node, allowed = root, root.get("states_allowed")
        for part, pspecs in p.parts:
            match = next((x for x in node.get("parts", []) if x["name"] == part), None)
            if match is None:
                new.append(f"part '{part}'")
                node = {}
                continue
            status_of("part", part, match["status"])
            pterms = self.spec_terms(match)
            if match.get("specs", {}).get("required") and not pspecs:
                return "invalid", [f"part '{part}' needs a specification"]
            for s in pspecs:
                if s in pterms:
                    status_of("specification", s, pterms[s])
                else:
                    new.append(f"specification '{s}' of part '{part}'")
            if "states_allowed" in match:
                allowed = match["states_allowed"]
            node = match
        mods = dict(term(t) for t in root.get("modifiers", []))
        for m in p.modifiers:
            if m in mods:
                status_of("modifier", m, mods[m])
            else:
                new.append(f"modifier '{m}'")
        if p.counter and not root.get("counter"):
            return "invalid", [f"root '{p.root}' takes no counter"]
        if p.state:
            if allowed is not None and p.state not in allowed:
                return "invalid", [f"state '{p.state}' not allowed here"]
            status_of("state", p.state, self.states[p.state])
        if new:
            return "new", [f"{x} not in the dictionary" for x in new] + pending + msgs
        if pending:
            return "pending", pending + msgs
        return "ok", msgs


def fill_placeholder(name: str, voc: "Vocabulary") -> str:
    """Legacy targets may hold a placeholder for a required specification set when the object
    is created (e.g. ZERO_Rete-<Tipo>_Condotta, D-021). Check them with the first allowed term."""
    m = re.search(r"<[^<>]+>", name)
    if not m:
        return name
    root = name[len(voc.cfg["prefix"]):].split(voc.cfg["separators"]["specification"])[0]
    terms = list(voc.spec_terms(voc.roots.get(root, {})))
    return name.replace(m.group(0), terms[0]) if terms else name


# ---------------------------------------------------------------- WBS

def derive_short(path: str, catalog_nodes: dict, levels: list[str], joiner: str) -> str:
    parts, cur = [], path
    while cur:
        node = catalog_nodes[cur]
        if node["level"] in levels:
            parts.append(node["code"])
        cur = node["parent"]
    return joiner.join(reversed(parts))


def check_wbs(d, nodes, errors, warnings):
    sf = d["config"].get("short_form", {})
    levels = sf.get("wbs_levels", ["discipline", "category", "element", "type"])
    joiner = sf.get("joiner", "-")
    by_short = {}
    for p in nodes:
        by_short.setdefault(derive_short(p, nodes, levels, joiner), []).append(p)
    rows, seen = [], {}
    for r in d.get("roots", []):
        short, note, wp = r.get("short"), "", r.get("wbs_path")
        if wp and nodes:
            if wp not in nodes:
                errors.append(f"root '{r['id']}': wbs_path '{wp}' not found in catalog")
            else:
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
        rows.append((r["id"], r["readable"], r["kind"], wp or "-", short or "-", note))
    return rows


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dictionary", required=True, type=Path)
    ap.add_argument("--schemas", required=True, type=Path)
    ap.add_argument("--catalog", type=Path)
    ap.add_argument("--names", type=Path, help="text file with one layer name per line")
    a = ap.parse_args(argv)

    errors, warnings = [], []
    d = load(a.dictionary)
    errors += schema_errors(d, load(a.schemas / "dictionary.schema.json"), "dictionary")
    if errors:  # the rest assumes a valid structure
        for e in errors:
            print("ERROR", e)
        print(f"\n{len(errors)} schema errors")
        return 1

    # 2. consistency
    for key in ("id", "readable"):
        vals = [r[key] for r in d["roots"]]
        for v in sorted({x for x in vals if vals.count(x) > 1}):
            errors.append(f"duplicate root {key} '{v}'")
    for r in d["roots"]:
        for ref in r.get("specs", {}).get("from", []):
            if ref not in d.get("vocabularies", {}):
                errors.append(f"root '{r['id']}': vocabulary '{ref}' does not exist")
    for k, v in d.get("vocabularies", {}).items():
        names = [term(t)[0] for t in v]
        for n in sorted({x for x in names if names.count(x) > 1}):
            errors.append(f"vocabulary '{k}': duplicate term '{n}'")

    # 3. WBS
    nodes = {}
    if a.catalog:
        c = load(a.catalog)
        errors += schema_errors(c, load(a.schemas / "wbs_catalog.schema.json"), "catalog")
        nodes = {n["path"]: n for n in c["nodes"]}
    rows = check_wbs(d, nodes, errors, warnings)

    # 4. legacy targets and layer keys
    voc = Vocabulary(d)
    sys_layers = set(d["config"].get("system_layers", ["0", "Defpoints"]))
    olds = [x["name"] for x in d.get("legacy", [])]
    for n in sorted({x for x in olds if olds.count(x) > 1}):
        errors.append(f"legacy: '{n}' listed twice")
    targets = {}
    for x in d.get("legacy", []):
        t = x.get("target")
        if not t or t in sys_layers:
            continue
        targets.setdefault(t, []).append(x["action"])
        verdict, msgs = voc.check(fill_placeholder(t, voc))
        if verdict in ("invalid", "new"):
            errors.append(f"legacy '{x['name']}' -> '{t}': {'; '.join(msgs)}")
    for t, acts in targets.items():
        if set(acts) == {"merge"}:
            warnings.append(f"legacy: '{t}' only receives merges (no map/replace/keep)")
    for k in d.get("layers", {}):
        if k not in sys_layers and voc.check(k)[0] in ("invalid", "new"):
            errors.append(f"layers: '{k}' cannot be built from the dictionary")

    print("| id | readable | kind | wbs_path | short | note |\n|---|---|---|---|---|---|")
    for row in rows:
        print("| " + " | ".join(row) + " |")
    pend = sorted({m for t in targets for v, ms in [voc.check(fill_placeholder(t, voc))] if v == "pending" for m in ms})
    print(f"\nLegacy: {len(olds)} entries, {len(targets)} target layers")
    if pend:
        print("Pending terms used by legacy targets: " + ", ".join(pend))

    # 5. names
    if a.names:
        counts = {"ok": 0, "pending": 0, "new": 0, "invalid": 0}
        print("\n| layer | verdict | detail |\n|---|---|---|")
        for line in a.names.read_text(encoding="utf-8").splitlines():
            n = line.strip()
            if not n or n in sys_layers:
                continue
            v, msgs = voc.check(n)
            counts[v] += 1
            if v != "ok":
                print(f"| {n} | {v} | {'; '.join(msgs)} |")
        print("\nNames: " + ", ".join(f"{k} {v}" for k, v in counts.items()))

    print()
    for w in warnings:
        print("WARNING", w)
    for e in errors:
        print("ERROR", e)
    print(f"\n{len(rows)} roots, {len(warnings)} warnings, {len(errors)} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
