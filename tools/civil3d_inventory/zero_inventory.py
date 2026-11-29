# Zero - Civil 3D template inventory (prototype of the template manifest)
#
# Runs inside Dynamo for Civil 3D (Dynamo 3.3, Python Script node, engine CPython3).
# Dumps, as sorted JSON and without handles, every style collection reachable from
# CivilDocument.Styles plus the AutoCAD symbol tables and dictionaries of the ACTIVE drawing.
#
# Inputs
#   IN[0]  (optional) output folder. Default: the user's Documents folder.
# Output
#   OUT    [json_path, summary, name strategies used, first errors]
#
# Read-only: opens objects ForRead and never modifies the drawing.

import clr
import os
import json
import datetime
import traceback

clr.AddReference("AcMgd")
clr.AddReference("AcCoreMgd")
clr.AddReference("AcDbMgd")
clr.AddReference("AecBaseMgd")
clr.AddReference("AeccDbMgd")

from Autodesk.AutoCAD.ApplicationServices import Application
from Autodesk.AutoCAD.DatabaseServices import OpenMode, ObjectId, DBDictionary
from Autodesk.Civil.ApplicationServices import CivilApplication
from System import Type
from System.Reflection import BindingFlags

MAX_DEPTH = 6
SKIP_PROPS = {"Application", "Database", "Document", "OwnerId", "ObjectId", "Id",
              "IsReadEnabled", "IsWriteEnabled", "ClassID", "AcadObject"}


def type_name(obj):
    try:
        return obj.GetType().Name
    except Exception:
        return type(obj).__name__


def is_collection(obj):
    n = type_name(obj)
    return n.endswith("Collection") or n.endswith("CollectionBase")


def is_root(obj):
    try:
        full = obj.GetType().FullName or ""
    except Exception:
        return False
    return full.startswith("Autodesk.Civil") and type_name(obj).endswith("Root")


DIAG = {"name_strategy_used": {}, "first_errors": []}


def _record_error(strategy, ex):
    # keep at most 2 errors per strategy, so every strategy's failure is visible
    if sum(1 for e in DIAG["first_errors"] if e["strategy"] == strategy) < 2:
        DIAG["first_errors"].append({"strategy": strategy, "type": ex.__class__.__name__,
                                     "message": str(ex)[:500],
                                     "trace": traceback.format_exc()[-800:]})


def _by_transaction(tr, oid):
    return tr.GetObject(oid, OpenMode.ForRead).Name


def _by_readable_property(tr, oid):
    # v0.1.1 showed that, for Civil 3D styles, the "Name" that pythonnet and
    # Type.GetProperty("Name") find has no getter (write-only redeclaration in a
    # derived class). Walk the class hierarchy and use the first readable "Name".
    obj = tr.GetObject(oid, OpenMode.ForRead)
    flags = BindingFlags.Public | BindingFlags.Instance | BindingFlags.DeclaredOnly
    t = obj.GetType()
    while t is not None:
        for p in t.GetProperties(flags):
            if p.Name == "Name" and p.CanRead and p.GetIndexParameters().Length == 0:
                return p.GetValue(obj, None)
        t = t.BaseType
    raise LookupError("no readable Name in the class hierarchy of " + obj.GetType().FullName)


def _by_getter_method(tr, oid):
    obj = tr.GetObject(oid, OpenMode.ForRead)
    t = obj.GetType()
    while t is not None:
        m = t.GetMethod("get_Name", BindingFlags.Public | BindingFlags.Instance | BindingFlags.DeclaredOnly,
                        None, Type.EmptyTypes, None)
        if m is not None:
            return m.Invoke(obj, None)
        t = t.BaseType
    raise LookupError("no get_Name method")


def _by_owner_dictionary(tr, oid):
    # Civil 3D styles are entries of a DBDictionary: the entry key is the style name.
    obj = tr.GetObject(oid, OpenMode.ForRead)
    owner = tr.GetObject(obj.OwnerId, OpenMode.ForRead)
    if isinstance(owner, DBDictionary):
        return owner.NameAt(oid)
    raise LookupError("owner is " + owner.GetType().Name)


STRATEGIES = [("transaction", _by_transaction), ("readable_property", _by_readable_property),
              ("getter_method", _by_getter_method), ("owner_dictionary", _by_owner_dictionary)]


def name_of(tr, oid):
    """Tries several ways to read the name; records which one works and the first errors."""
    for label, fn in STRATEGIES:
        try:
            name = str(fn(tr, oid))
            DIAG["name_strategy_used"][label] = DIAG["name_strategy_used"].get(label, 0) + 1
            return name
        except Exception as ex:
            _record_error(label, ex)
    return "<unreadable>"


def label_children(tr, oid, depth=0):
    """Child label styles (e.g. station label sets). Best effort: API members may vary."""
    out = []
    if depth > 3:
        return out
    try:
        st = tr.GetObject(oid, OpenMode.ForRead)
        count = st.ChildrenCount
    except Exception:
        return out
    for i in range(count):
        try:
            cid = st.GetChild(i)
            out.append({"name": name_of(tr, cid), "children": label_children(tr, cid, depth + 1)})
        except Exception:
            pass
    return sorted(out, key=lambda x: x["name"].lower())


def dump_collection(tr, coll, with_children):
    items = []
    try:
        for oid in coll:
            if not isinstance(oid, ObjectId):
                continue
            if with_children:
                items.append({"name": name_of(tr, oid), "children": label_children(tr, oid)})
            else:
                items.append(name_of(tr, oid))
    except Exception as ex:
        return {"error": str(ex)}
    if with_children:
        return sorted(items, key=lambda x: x["name"].lower())
    return sorted(items, key=lambda x: x.lower())


def walk(tr, obj, path, result, depth=0):
    if depth > MAX_DEPTH:
        return
    try:
        props = obj.GetType().GetProperties()
    except Exception:
        return
    for p in props:
        pname = p.Name
        if pname in SKIP_PROPS or p.GetIndexParameters().Length > 0:
            continue
        try:
            val = p.GetValue(obj, None)
        except Exception:
            continue
        if val is None:
            continue
        key = path + "/" + pname
        if is_collection(val):
            result[key] = dump_collection(tr, val, with_children="Label" in key)
        elif is_root(val):
            walk(tr, val, key, result, depth + 1)


def symbol_table(tr, table_id):
    names = []
    table = tr.GetObject(table_id, OpenMode.ForRead)
    for oid in table:
        names.append(name_of(tr, oid))
    return sorted(names, key=lambda x: x.lower())


def dictionary_keys(tr, dict_id):
    d = tr.GetObject(dict_id, OpenMode.ForRead)
    return sorted([entry.Key for entry in d], key=lambda x: x.lower())


def blocks(tr, db):
    named, anonymous = [], 0
    bt = tr.GetObject(db.BlockTableId, OpenMode.ForRead)
    for oid in bt:
        btr = tr.GetObject(oid, OpenMode.ForRead)
        if btr.IsLayout:
            continue
        if btr.IsAnonymous or btr.Name.startswith("*"):
            anonymous += 1
        else:
            named.append(btr.Name)
    return {"named": sorted(named, key=lambda x: x.lower()), "anonymous_count": anonymous}


def autocad_section(tr, db):
    out = {}
    jobs = {
        "layers": lambda: symbol_table(tr, db.LayerTableId),
        "linetypes": lambda: symbol_table(tr, db.LinetypeTableId),
        "text_styles": lambda: symbol_table(tr, db.TextStyleTableId),
        "dim_styles": lambda: symbol_table(tr, db.DimStyleTableId),
        "ucs": lambda: symbol_table(tr, db.UcsTableId),
        "views": lambda: symbol_table(tr, db.ViewTableId),
        "mleader_styles": lambda: dictionary_keys(tr, db.MLeaderStyleDictionaryId),
        "table_styles": lambda: dictionary_keys(tr, db.TableStyleDictionaryId),
        "mline_styles": lambda: dictionary_keys(tr, db.MLStyleDictionaryId),
        "page_setups": lambda: dictionary_keys(tr, db.PlotSettingsDictionaryId),
        "layouts": lambda: dictionary_keys(tr, db.LayoutDictionaryId),
        "blocks": lambda: blocks(tr, db),
    }
    for key, fn in jobs.items():
        try:
            out[key] = fn()
        except Exception as ex:
            out[key] = {"error": str(ex)}
    return out


def summarize(data):
    s = {"civil3d_collections": 0, "civil3d_styles": 0}
    for v in data["civil3d"].values():
        if isinstance(v, list):
            s["civil3d_collections"] += 1
            s["civil3d_styles"] += len(v)
        if isinstance(v, list):
            s["civil3d_unreadable"] = s.get("civil3d_unreadable", 0) + sum(
                1 for x in v if (x if isinstance(x, str) else x.get("name", "")).startswith("<unreadable"))
    for k, v in data["autocad"].items():
        if isinstance(v, list):
            s["autocad_" + k] = len(v)
        elif isinstance(v, dict) and "named" in v:
            s["autocad_" + k] = {"named": len(v["named"]), "anonymous": v["anonymous_count"]}
        else:
            s["autocad_" + k] = v
    return s


adoc = Application.DocumentManager.MdiActiveDocument
civdoc = CivilApplication.ActiveDocument
db = adoc.Database

data = {
    "source": {
        "drawing": os.path.basename(adoc.Name),
        "acad_version": str(Application.Version),
        "exported_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "tool": "zero_inventory 0.1.2",
    },
    "civil3d": {},
    "autocad": {},
}

with adoc.LockDocument():
    with db.TransactionManager.StartTransaction() as tr:
        walk(tr, civdoc.Styles, "Styles", data["civil3d"])
        data["autocad"] = autocad_section(tr, db)
        tr.Commit()

data["civil3d"] = dict(sorted(data["civil3d"].items()))
data["summary"] = summarize(data)
data["diagnostics"] = DIAG

folder = IN[0] if len(IN) > 0 and IN[0] else os.path.join(os.path.expanduser("~"), "Documents")
stem = os.path.splitext(data["source"]["drawing"])[0].replace(" ", "_")
path = os.path.join(folder, "zero_inventory_{}.json".format(stem))
with open(path, "w", encoding="utf-8") as fh:
    json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=False)
    fh.write("\n")

OUT = [path, data["summary"], DIAG["name_strategy_used"], [e["strategy"] + ": " + e["message"][:160] for e in DIAG["first_errors"]]]
