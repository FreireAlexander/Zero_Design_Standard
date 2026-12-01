# Zero - Civil 3D template manifest
#
# Runs inside Dynamo for Civil 3D (Dynamo 3.3, Python Script node, engine CPython3).
# Writes a deterministic JSON report of the ACTIVE drawing:
#   - civil3d:  every style collection under CivilDocument.Styles, each style with its readable
#               properties, its display components (GetDisplayStyle*) and its label components
#               (GetComponents), label-style children;
#   - settings: drawing settings (object layers, ambient settings) and feature settings;
#   - autocad:  layers with their properties, linetypes, text styles and the names of other tables.
#
# Deterministic, so that two versions of a template can be compared with `git diff` or with
# tools/civil3d_manifest/manifest_diff.py: keys sorted, object references resolved to names,
# no handles, no dates, no "created/modified by", floats rounded.
#
# STATUS: TESTED on Civil 3D 2026 (0.1.4 full run, deterministic, 1-dic-2026). 0.1.5: name errors only if all strategies fail - written without access to Civil 3D. Diagnostics are written to the
# manifest ("diagnostics") and returned in OUT. First run: save the drawing, use the filter
# IN[1] = ["AlignmentStyles"] and check OUT before a full run.
#
# Inputs
#   IN[0]  (optional) output folder. Default: the drawing's folder (Documents if unsaved).
#   IN[1]  (optional) list of filters, e.g. ["AlignmentStyles", "LabelStyles/Alignment"]: only the
#          Civil 3D collections whose path contains one of them are dumped with properties; the
#          others list style names only. Empty = all collections with properties.
#   IN[2]  (optional) include feature settings (bool). Default True.
# Output
#   OUT    [json_path, summary, diagnostics (first errors)]
#
# Read-only: objects are opened ForRead; nothing is modified.

import clr
import os
import re
import json
import time
import traceback

clr.AddReference("AcMgd")
clr.AddReference("AcCoreMgd")
clr.AddReference("AcDbMgd")
clr.AddReference("AecBaseMgd")
clr.AddReference("AeccDbMgd")

import System
from System import Type, Enum
from System.Reflection import BindingFlags
from Autodesk.AutoCAD.ApplicationServices import Application
from Autodesk.AutoCAD.DatabaseServices import OpenMode, ObjectId, DBDictionary, DBObject, LineWeight
from Autodesk.Civil.ApplicationServices import CivilApplication

TOOL = "zero_manifest 0.1.5"
MAX_DEPTH = 6          # nesting limit for objects inside a style
MAX_ITEMS = 500        # limit for lists inside a style
FLOAT_DIGITS = 6

# Properties never written: identity, database plumbing and volatile data (they would make
# every run different and hide real changes in the diff).
SKIP_PROPS = {"Application", "Database", "Document", "OwnerId", "ObjectId", "Id", "Handle",
              "AcadObject", "ClassID", "ExtensionDictionary", "XData", "UnmanagedObject",
              "AutoDelete", "IsDisposed", "Drawable", "ReactorIds", "Bounds", "GeometricExtents"}
VOLATILE = re.compile(r"Date|Time|CreateBy|CreatedBy|ModifyBy|ModifiedBy|EditBy|EditedBy|LastEdited|Author|UserName|"
                      r"^IsUsed$|^IsModified|^IsReconciled$")  # 0.1.2: CreateBy leaked the Windows user name

# Reflection stops at these base classes: their properties are database state, not style content.
STOP_TYPES = {"Autodesk.AutoCAD.DatabaseServices.DBObject", "Autodesk.AutoCAD.Runtime.RXObject",
              "Autodesk.AutoCAD.Runtime.DisposableWrapper", "Autodesk.AutoCAD.GraphicsInterface.Drawable",
              "System.MarshalByRefObject", "System.Object", "System.ValueType"}

# Read-only getters indexed by an enum that are expanded for every enum value.
ENUM_GETTER_PREFIXES = ("GetDisplayStyle", "GetComponents", "GetObjectLayerSetting")

T_DBOBJECT = clr.GetClrType(DBObject)
T_LINEWEIGHT = clr.GetClrType(LineWeight)
T_IENUMERABLE = clr.GetClrType(System.Collections.IEnumerable)

DIAG = {"name_strategy_used": {}, "errors": {}, "not_applicable": {}, "first_errors": []}
FIRST_ERRORS_PER_KIND = 5


# ---------------------------------------------------------------- diagnostics
def record(kind, where, ex):
    key = kind + ": " + where
    # 0.1.3: a getter that throws inside the API (TargetInvocationException) means "not applicable"
    # for this object (e.g. ParentLabelStyleId without parent): counted apart, property omitted.
    # 0.1.4: also an enum getter refusing a value (ArgumentException "type of component is not
    # supported", InvalidOperationException on table model display) is "not applicable".
    na = ex.__class__.__name__ == "TargetInvocationException" or (
        kind == "getter" and ex.__class__.__name__ in ("ArgumentException", "InvalidOperationException"))
    if kind in ("prop", "getter") and na:
        DIAG["not_applicable"][where] = DIAG["not_applicable"].get(where, 0) + 1
        return
    DIAG["errors"][key] = DIAG["errors"].get(key, 0) + 1
    same_kind = sum(1 for e in DIAG["first_errors"] if e["where"].startswith(kind + ":"))
    if DIAG["errors"][key] == 1 and same_kind < FIRST_ERRORS_PER_KIND:
        DIAG["first_errors"].append({"where": key, "type": ex.__class__.__name__,
                                     "message": str(ex)[:300], "trace": traceback.format_exc()[-600:]})


# ---------------------------------------------------------------- names (strategies from zero_inventory 0.1.2)
def _by_transaction(tr, oid):
    return tr.GetObject(oid, OpenMode.ForRead).Name


def _by_readable_property(tr, oid):
    # Civil 3D styles redeclare "Name" without a getter in a derived class: walk the hierarchy.
    obj = tr.GetObject(oid, OpenMode.ForRead)
    flags = BindingFlags.Public | BindingFlags.Instance | BindingFlags.DeclaredOnly
    t = obj.GetType()
    while t is not None:
        for p in t.GetProperties(flags):
            if p.Name == "Name" and p.CanRead and p.GetIndexParameters().Length == 0:
                return p.GetValue(obj, None)
        t = t.BaseType
    raise LookupError("no readable Name in " + obj.GetType().FullName)


def _by_owner_dictionary(tr, oid):
    obj = tr.GetObject(oid, OpenMode.ForRead)
    owner = tr.GetObject(obj.OwnerId, OpenMode.ForRead)
    if isinstance(owner, DBDictionary):
        return owner.NameAt(oid)
    raise LookupError("owner is " + owner.GetType().Name)


def _by_layout_name(tr, oid):
    return tr.GetObject(oid, OpenMode.ForRead).LayoutName  # Layout objects have no Name


STRATEGIES = [("readable_property", _by_readable_property), ("transaction", _by_transaction),
              ("layout_name", _by_layout_name), ("owner_dictionary", _by_owner_dictionary)]


def name_of(tr, oid):
    failed = []  # 0.1.5: a failed strategy is an error only if every strategy fails
    for label, fn in STRATEGIES:
        try:
            name = fn(tr, oid)
            if name is not None:
                DIAG["name_strategy_used"][label] = DIAG["name_strategy_used"].get(label, 0) + 1
                return str(name)
        except Exception as ex:
            failed.append((label, ex))
    for label, ex in failed:
        record("name", label, ex)
    return "<unreadable>"


# ---------------------------------------------------------------- reflection helpers
_PROPS = {}
_GETTERS = {}


def readable_props(t):
    """Readable, non-indexed properties declared below the STOP_TYPES, first readable one per name."""
    key = t.AssemblyQualifiedName or t.FullName
    if key in _PROPS:
        return _PROPS[key]
    flags = BindingFlags.Public | BindingFlags.Instance | BindingFlags.DeclaredOnly
    found = {}
    cur = t
    while cur is not None and cur.FullName not in STOP_TYPES:
        for p in cur.GetProperties(flags):
            n = p.Name
            if n in found or n in SKIP_PROPS or VOLATILE.search(n):
                continue
            if not p.CanRead or p.GetIndexParameters().Length > 0 or p.GetGetMethod() is None:
                continue  # a write-only redeclaration: a base class may still have a readable one
            found[n] = p
        cur = cur.BaseType
    res = [found[n] for n in sorted(found)]
    _PROPS[key] = res
    return res


def enum_getters(t):
    key = t.AssemblyQualifiedName or t.FullName
    if key in _GETTERS:
        return _GETTERS[key]
    res = {}
    for m in t.GetMethods(BindingFlags.Public | BindingFlags.Instance):
        if not m.Name.startswith(ENUM_GETTER_PREFIXES) or m.IsGenericMethod:
            continue
        ps = m.GetParameters()
        if ps.Length != 1 or not ps[0].ParameterType.IsEnum:
            continue
        res["%s[%s]" % (m.Name, ps[0].ParameterType.Name)] = (m, ps[0].ParameterType)
    out = [(k,) + res[k] for k in sorted(res)]
    _GETTERS[key] = out
    return out


# .NET 8 (Civil 3D 2025+) adds generic overloads Enum.GetValues<TEnum>() / Enum.GetName<TEnum>() and
# pythonnet may bind to them ("violates the constraint of type 'TEnum'"). Use the non-generic
# instance methods of System.Type instead.
def enum_name(etype, val):
    for make in (lambda: val, lambda: Enum.ToObject(etype, val)):
        try:
            n = etype.GetEnumName(make())
            if n:
                return str(n)
        except Exception:
            pass
    try:
        return str(Enum.Format(etype, Enum.ToObject(etype, val), "G"))  # flags combinations
    except Exception:
        return str(val)


def enum_values(etype):
    seen = {}
    for v in etype.GetEnumValues():
        n = enum_name(etype, v)
        if n not in seen:
            seen[n] = v
    return sorted(seen.items())


def getprop(obj, name):
    for p in readable_props(obj.GetType()):
        if p.Name == name:
            return p.GetValue(obj, None)
    return getattr(obj, name)


def safe(fn, where):
    try:
        return fn()
    except Exception as ex:
        record("field", where, ex)
        return "<error>"


# ---------------------------------------------------------------- value serializers
def color(c):
    try:
        if c.IsByLayer:
            return "ByLayer"
        if c.IsByBlock:
            return "ByBlock"
        if c.IsByAci:
            return "ACI %d" % c.ColorIndex
        if c.IsByColor:
            return "RGB %d,%d,%d" % (c.Red, c.Green, c.Blue)
        return str(c.ToString())
    except Exception as ex:
        record("color", "Color", ex)
        return "<error>"


def transparency(tv):
    try:
        if tv.IsByLayer:
            return "ByLayer"
        if tv.IsByBlock:
            return "ByBlock"
        return "%d%%" % round((255 - int(tv.Alpha)) * 100.0 / 255)
    except Exception as ex:
        record("transparency", "Transparency", ex)
        return "<error>"


def ref(tr, oid, expand=False, depth=0):
    """ObjectId -> {"ref": type, "name": name}; owned objects (label components) are expanded."""
    try:
        if oid.IsNull or oid.IsErased:
            return None
        obj = tr.GetObject(oid, OpenMode.ForRead)
    except Exception as ex:
        record("ref", "GetObject", ex)
        return {"ref": "<unreadable>"}
    if expand:
        out = ser_object(tr, obj, depth + 1)
        out["_type"] = obj.GetType().Name
        return out
    return {"ref": obj.GetType().Name, "name": name_of(tr, oid)}


def ser(tr, val, ptype=None, depth=0, expand=False):
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        return enum_name(ptype, val) if ptype is not None and ptype.IsEnum else val
    if isinstance(val, float):
        return round(val, FLOAT_DIGITS)
    if isinstance(val, str):
        return val
    try:
        t = val.GetType()
    except Exception:
        return str(val)
    fn = t.FullName or t.Name
    if t.IsEnum:
        return enum_name(t, val)
    if fn == "Autodesk.AutoCAD.DatabaseServices.ObjectId":
        return ref(tr, val, expand, depth)
    if fn == "Autodesk.AutoCAD.Colors.Color":
        return color(val)
    if fn == "Autodesk.AutoCAD.Colors.Transparency":
        return transparency(val)
    if t.IsPrimitive or fn in ("System.String", "System.Decimal"):
        try:
            return round(float(val), FLOAT_DIGITS) if fn in ("System.Double", "System.Single", "System.Decimal") else str(val)
        except Exception:
            return str(val)
    # Civil 3D value wrappers (Property<T>, PropertyString, ...): keep only the value
    if t.Name.startswith("Property"):
        # 0.1.2: GetProperty("Value") is ambiguous on PropertyEnum<T> (declared twice in the hierarchy)
        vp = next((p for p in readable_props(t) if p.Name == "Value"), None)
        if vp is not None:
            try:
                return ser(tr, vp.GetValue(val, None), vp.PropertyType, depth + 1, expand)
            except Exception as ex:
                record("prop", t.Name + ".Value", ex)
                return "<error>"
    # another database object reached through a property: reference only, never recurse
    if T_DBOBJECT.IsAssignableFrom(t):
        try:
            return {"ref": t.Name, "name": str(getprop(val, "Name"))}
        except Exception:
            return {"ref": t.Name}
    if depth >= MAX_DEPTH:
        DIAG["errors"]["max_depth: " + t.Name] = DIAG["errors"].get("max_depth: " + t.Name, 0) + 1
        return "<max depth: %s>" % t.Name
    if T_IENUMERABLE.IsAssignableFrom(t):
        items = []
        try:
            for i, x in enumerate(val):
                if i >= MAX_ITEMS:
                    items.append("<truncated>")
                    break
                items.append(ser(tr, x, None, depth + 1, expand))
        except Exception as ex:
            record("list", t.Name, ex)
        return items
    if t.IsValueType:  # Point3d, Vector3d, ... rarely used in styles
        return str(val.ToString())
    return ser_object(tr, val, depth + 1)


def ser_object(tr, obj, depth=0):
    out = {}
    t = obj.GetType()
    for p in readable_props(t):
        try:
            v = p.GetValue(obj, None)
        except Exception as ex:
            record("prop", t.Name + "." + p.Name, ex)
            continue
        out[p.Name] = ser(tr, v, p.PropertyType, depth)
    for key, m, etype in enum_getters(t):
        expand = m.Name.startswith("GetComponents")
        group = {}
        try:
            values = enum_values(etype)
        except Exception as ex:
            record("enum_values", etype.Name, ex)
            continue
        for ename, ev in values:
            try:
                arg = Enum.ToObject(etype, ev)
                r = m.Invoke(obj, System.Array[System.Object]([arg]))
            except Exception:
                try:  # fallback: let pythonnet bind the call
                    r = getattr(obj, m.Name)(ev)
                except Exception as ex:
                    record("getter", t.Name + "." + key, ex)
                    continue
            if hasattr(r, "GetType") and T_DBOBJECT.IsAssignableFrom(r.GetType()):
                group[ename] = ser_object(tr, r, depth + 1)  # owned by the style: full content
            else:
                group[ename] = ser(tr, r, m.ReturnType, depth, expand)
        if group:
            out[key] = group
    children = label_children(tr, obj, depth)
    if children:
        out["_children"] = children
    return out


def label_children(tr, obj, depth):
    """Child label styles (e.g. label sets). Best effort: members may vary between object types."""
    try:
        count = int(obj.ChildrenCount)
    except Exception:
        return None
    out = {}
    for i in range(count):
        try:
            cid = obj.GetChild(i)
            out[name_of(tr, cid)] = ser_object(tr, tr.GetObject(cid, OpenMode.ForRead), depth + 1)
        except Exception as ex:
            record("children", obj.GetType().Name, ex)
    return out


# ---------------------------------------------------------------- Civil 3D styles
def is_collection(obj):
    n = obj.GetType().Name
    return n.endswith("Collection") or n.endswith("CollectionBase")


def is_root(obj):
    t = obj.GetType()
    return (t.FullName or "").startswith("Autodesk.Civil") and t.Name.endswith("Root")


def wanted(path, filters):
    return not filters or any(f in path for f in filters)


def dump_collection(tr, coll, path, filters, stats):
    detail = wanted(path, filters)
    out = {}
    for oid in coll:
        if not isinstance(oid, ObjectId):
            continue
        name = name_of(tr, oid)
        stats["styles"] += 1
        if not detail:
            out[name] = None
            continue
        try:
            out[name] = ser_object(tr, tr.GetObject(oid, OpenMode.ForRead), 0)
            stats["styles_detailed"] += 1
        except Exception as ex:
            record("style", path, ex)
            out[name] = {"_error": str(ex)[:300]}
    if not detail:
        return sorted(out)  # names only
    return out


def walk_styles(tr, obj, path, result, filters, stats, depth=0):
    if depth > 6:
        return
    for p in readable_props(obj.GetType()):
        try:
            val = p.GetValue(obj, None)
        except Exception as ex:
            record("styles_root", path + "/" + p.Name, ex)
            continue
        if val is None:
            continue
        key = path + "/" + p.Name
        try:
            if is_collection(val):
                result[key] = dump_collection(tr, val, key, filters, stats)
                stats["collections"] += 1
            elif is_root(val):
                walk_styles(tr, val, key, result, filters, stats, depth + 1)
        except Exception as ex:
            record("collection", key, ex)


# ---------------------------------------------------------------- settings
def settings_section(tr, civdoc, with_features):
    out = {}
    root = getprop(civdoc, "Settings")
    out["DrawingSettings"] = safe(lambda: ser(tr, getprop(root, "DrawingSettings"), None, 0), "DrawingSettings")
    if not with_features:
        return out
    feats = {}
    try:
        asm = root.GetType().Assembly
        base = asm.GetType("Autodesk.Civil.Settings.SettingsAmbient")
        gm = [m for m in root.GetType().GetMethods()
              if m.Name == "GetSettings" and m.IsGenericMethodDefinition and m.GetParameters().Length == 0][0]
        for t in asm.GetExportedTypes():
            if t.IsAbstract or t.IsGenericType or not base.IsAssignableFrom(t) or t.Equals(base):
                continue
            label = (t.FullName or t.Name).replace("Autodesk.Civil.Settings.", "")
            try:
                s = gm.MakeGenericMethod(t).Invoke(root, None)
                feats[label] = ser(tr, s, None, 0)
            except Exception as ex:
                record("feature_settings", label, ex)
    except Exception as ex:
        record("feature_settings", "discovery", ex)
    out["FeatureSettings"] = feats
    return out


# ---------------------------------------------------------------- AutoCAD tables
def symbol_names(tr, table_id):
    return sorted((name_of(tr, oid) for oid in tr.GetObject(table_id, OpenMode.ForRead)), key=str.lower)


def dictionary_keys(tr, dict_id):
    return sorted((str(e.Key) for e in tr.GetObject(dict_id, OpenMode.ForRead)), key=str.lower)


def layers(tr, db):
    out = {}
    for oid in tr.GetObject(db.LayerTableId, OpenMode.ForRead):
        r = tr.GetObject(oid, OpenMode.ForRead)
        n = name_of(tr, oid)
        w = "layer " + n
        out[n] = {
            "color": safe(lambda: color(r.Color), w),
            "linetype": safe(lambda: name_of(tr, r.LinetypeObjectId), w),
            "lineweight": safe(lambda: enum_name(T_LINEWEIGHT, r.LineWeight), w),
            "transparency": safe(lambda: transparency(r.Transparency), w),
            "plottable": safe(lambda: bool(r.IsPlottable), w),
            "plot_style": safe(lambda: str(r.PlotStyleName), w),
            "description": safe(lambda: str(r.Description), w),
            "frozen": safe(lambda: bool(r.IsFrozen), w),
            "off": safe(lambda: bool(r.IsOff), w),
            "locked": safe(lambda: bool(r.IsLocked), w),
            "vp_frozen_by_default": safe(lambda: bool(r.ViewportVisibilityDefault), w),
        }
    return out


def linetypes(tr, db):
    out = {}
    for oid in tr.GetObject(db.LinetypeTableId, OpenMode.ForRead):
        r = tr.GetObject(oid, OpenMode.ForRead)
        w = "linetype"
        out[name_of(tr, oid)] = {
            "description": safe(lambda: str(r.AsciiDescription), w),
            "pattern_length": safe(lambda: round(float(r.PatternLength), FLOAT_DIGITS), w),
            "dashes": safe(lambda: int(r.NumDashes), w),
        }
    return out


def text_styles(tr, db):
    out = {}
    for oid in tr.GetObject(db.TextStyleTableId, OpenMode.ForRead):
        r = tr.GetObject(oid, OpenMode.ForRead)
        n = name_of(tr, oid)
        if n == "":  # shape files loaded by linetypes appear as unnamed text styles
            continue
        w = "text style"
        out[n] = {
            "font_file": safe(lambda: str(r.FileName), w),
            "bigfont_file": safe(lambda: str(r.BigFontFileName), w),
            "typeface": safe(lambda: str(r.Font.TypeFace), w),
            "height": safe(lambda: round(float(r.TextSize), FLOAT_DIGITS), w),
            "width_factor": safe(lambda: round(float(r.XScale), FLOAT_DIGITS), w),
            "oblique": safe(lambda: round(float(r.ObliquingAngle), FLOAT_DIGITS), w),
        }
    return out


def blocks(tr, db):
    named, anonymous = [], 0
    for oid in tr.GetObject(db.BlockTableId, OpenMode.ForRead):
        btr = tr.GetObject(oid, OpenMode.ForRead)
        if btr.IsLayout:
            continue
        if btr.IsAnonymous or btr.Name.startswith("*"):
            anonymous += 1
        else:
            named.append(btr.Name)
    return {"named": sorted(named, key=str.lower), "anonymous_count": anonymous}


def autocad_section(tr, db):
    jobs = {
        "layers": lambda: layers(tr, db),
        "linetypes": lambda: linetypes(tr, db),
        "text_styles": lambda: text_styles(tr, db),
        "dim_styles": lambda: symbol_names(tr, db.DimStyleTableId),
        "mleader_styles": lambda: dictionary_keys(tr, db.MLeaderStyleDictionaryId),
        "table_styles": lambda: dictionary_keys(tr, db.TableStyleDictionaryId),
        "mline_styles": lambda: dictionary_keys(tr, db.MLStyleDictionaryId),
        "page_setups": lambda: dictionary_keys(tr, db.PlotSettingsDictionaryId),
        "layouts": lambda: dictionary_keys(tr, db.LayoutDictionaryId),
        "blocks": lambda: blocks(tr, db),
    }
    out = {}
    for key, fn in jobs.items():
        try:
            out[key] = fn()
        except Exception as ex:
            record("autocad", key, ex)
            out[key] = {"_error": str(ex)[:300]}
    return out


# ---------------------------------------------------------------- main
def _input(i, default):
    try:
        return IN[i] if len(IN) > i and IN[i] not in (None, "") else default
    except NameError:
        return default


t0 = time.time()
adoc = Application.DocumentManager.MdiActiveDocument
civdoc = CivilApplication.ActiveDocument
db = adoc.Database
_f = _input(1, [])
filters = [_f] if isinstance(_f, str) else [str(f) for f in _f]
with_features = bool(_input(2, True))
stats = {"collections": 0, "styles": 0, "styles_detailed": 0}

manifest = {
    "source": {"drawing": os.path.basename(adoc.Name), "acad_version": str(Application.Version),
               "tool": TOOL, "filters": filters, "feature_settings": with_features},
    "civil3d": {}, "settings": {}, "autocad": {},
}

with adoc.LockDocument():
    with db.TransactionManager.StartTransaction() as tr:
        walk_styles(tr, getprop(civdoc, "Styles"), "Styles", manifest["civil3d"], filters, stats)
        manifest["settings"] = settings_section(tr, civdoc, with_features)
        manifest["autocad"] = autocad_section(tr, db)
        tr.Commit()  # read-only transaction: commit is cheaper than abort

stats["layers"] = len(manifest["autocad"].get("layers", {}) or {})
stats["errors"] = sum(DIAG["errors"].values())
stats["seconds"] = round(time.time() - t0, 1)
manifest["summary"] = {k: v for k, v in stats.items() if k != "seconds"}  # no timing in the file
stats["not_applicable"] = sum(DIAG["not_applicable"].values())
manifest["summary"]["not_applicable"] = stats["not_applicable"]
manifest["diagnostics"] = {"name_strategy_used": DIAG["name_strategy_used"], "errors": DIAG["errors"],
                           "not_applicable": DIAG["not_applicable"], "first_errors": DIAG["first_errors"]}

drawing_dir = os.path.dirname(adoc.Name)
folder = _input(0, drawing_dir if drawing_dir and os.path.isdir(drawing_dir)
                else os.path.join(os.path.expanduser("~"), "Documents"))
stem = os.path.splitext(os.path.basename(adoc.Name))[0].replace(" ", "_")
path = os.path.join(folder, stem + ".manifest.json")
text = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
with open(path, "w", encoding="utf-8", newline="\n") as fh:
    fh.write(text)

# Privacy guard: the manifest may go to a public repository.
user = os.environ.get("USERNAME", "")
privacy = []
if user and user.lower() in text.lower():
    privacy.append("WARNING: the Windows user name '%s' appears %d times in the manifest - do not commit it"
                   % (user, text.lower().count(user.lower())))

OUT = [path, stats, privacy or "privacy check OK",
       [e["where"] + " -> " + e["type"] + ": " + e["message"][:160] for e in DIAG["first_errors"]]]
