#!/usr/bin/env python3
"""Placement identity: every keyed placement node of a GLB keeps its key, its parent, its world matrix and its mesh
sharing, checked against an intent record frozen before export. Raw from the GLB's own JSON and binary, or at run
time after Godot loads the GLB through port_kit's viewer.

    placement_id.py ref --intent INTENT.json --glb SCENE.glb [-o REF.json]
    placement_id.py raw --intent INTENT.json --ref REF.json SCENE.glb [--mode strict|reconstruct] [--map MAP.json]
                        [--json]
    placement_id.py runtime --intent INTENT.json --ref REF.json SCENE.glb [--mode ...] [--map ...] [--json]
                        [--route ROUTE.json] [--receipt OUT.json] [--godot GODOT]

A keyed node carries loom_v "1" and the five fields of its key in its glTF extras: (loom_profile, loom_container,
loom_object, loom_part, loom_occurrence). Nodes are joined to the intent by that key only: never by display name,
position in the file or scene, mesh, or nearest transform. Worlds are compared element by element (nine basis
elements, three origin components, 1e-5 absolute) with the determinant's sign; sharing as sets of keys per live
mesh within one load. A keyed parent that is gone fails identity_lost; in reconstruct mode a verified map from the
lost parent to its one surviving child reports it as reconstructed instead, never as observed.

REF.json binds one GLB to one intent by SHA-256 (`ref` writes it); a changed file is refused as stale. ROUTE.json is
the route of an earlier runtime receipt; a run on another route is refused.

Exit 0 when every key is observed (status "observed") or reconstructed through the map ("reconstructed"), 1 when the
comparison fails (each failure printed with its code and key), 2 when an input is refused. Standard library only;
run it with python3 -I -B. The formats and the rules are in README.md.
"""
import argparse
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent

FIELDS = ("loom_profile", "loom_container", "loom_object", "loom_part", "loom_occurrence")
VERSION = "1"
ROOT_PART = "@root"
INTENT_FORMAT = "loom.placement-intent/1"
REF_FORMAT = "loom.placement-file/1"
MAP_FORMAT = "loom.placement-map/1"
RESULT_FORMAT = "loom.placement-result/1"
COPY_REASONS = ("baked_vertex_color",)
TOLERANCE = 1e-5                 # basis elements, and metres for origins
SINGULAR = 1e-9                  # |determinant| below this is singular
POSITION_STEP = 100000           # mesh digests quantise positions to 1e-5 m ...
COLOR_STEP = 255                 # ... and colours to RGBA8
IDENTITY = {"basis": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]], "origin": [0.0, 0.0, 0.0]}

# The runtime route: port_kit's viewer.read_scene(path, 30), which calls GLTFDocument.append_from_file(path, state)
# (flags 0, no base path) and generate_scene(state, 30, false, true), under an identity parent. The probe also reports
# the engine, its precision and the registered glTF extensions; check_route compares all of it.
ROUTE = {"loader": "port_kit viewer read_scene", "append_flags": 0, "base_path": "", "bake_fps": 30,
         "trimming": False, "remove_immutable_tracks": True, "parent": "identity"}
ROUTE_FIELDS = ("engine", "engine_hash", "precision", "extensions")


class Refused(ValueError):
    """An input this tool will not compare: a bad intent, map or GLB, a stale file, another route."""

    def __init__(self, code, detail=""):
        super().__init__("%s: %s" % (code, detail) if detail else code)
        self.code = code


class BadKey(ValueError):
    pass


def require(ok, code, detail=""):
    if not ok:
        raise Refused(code, detail)


def strict_json(data, code):
    """JSON with no NaN or infinity and no repeated member names."""
    def pairs(members):
        out = {}
        for name, value in members:
            require(name not in out, code, "repeated member " + repr(name))
            out[name] = value
        return out

    def constant(name):
        raise Refused(code, "non-finite number " + name)
    try:
        return json.loads(data, object_pairs_hook=pairs, parse_constant=constant)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Refused(code, "not JSON: %s" % exc)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def digest(value):
    return sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode())


def is_hex64(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def exact_fields(record, required, optional=(), code="intent", what="record"):
    require(isinstance(record, dict), code, what + " is not an object")
    missing = [f for f in required if f not in record]
    unknown = sorted(set(record) - set(required) - set(optional))
    require(not missing, code, "%s lacks %s" % (what, ", ".join(missing)))
    require(not unknown, code, "%s has unknown fields %s" % (what, ", ".join(unknown)))


# ---- keys ----

def canonical_text(value):
    return (isinstance(value, str) and value != "" and value == value.strip() and value.isprintable()
            and unicodedata.normalize("NFC", value) == value)


def check_key(key):
    """The key as a tuple; BadKey unless it is five canonical strings with a decimal occurrence."""
    if not isinstance(key, (list, tuple)) or len(key) != 5:
        raise BadKey("a key has five fields")
    for name, value in zip(FIELDS, key):
        if not canonical_text(value):
            raise BadKey("%s is not a non-empty canonical string" % name)
    if re.fullmatch(r"0|[1-9][0-9]*", key[4]) is None:
        raise BadKey("loom_occurrence is not unsigned decimal without leading zeros")
    for name, value in zip(FIELDS[:3], key[:3]):
        if value.startswith("@"):
            raise BadKey("%s starts with the reserved @" % name)
    if key[3].startswith("@") and key[3] != ROOT_PART:
        raise BadKey("loom_part %r: only %s is reserved" % (key[3], ROOT_PART))
    return tuple(key)


def parse_key(extras):
    """None for an unkeyed node, the key for a keyed one; BadKey for a node with any loom_ field that is not a key."""
    if not isinstance(extras, dict):
        return None
    loom = {name: value for name, value in extras.items() if isinstance(name, str) and name.startswith("loom_")}
    if not loom:
        return None
    if loom.get("loom_v") != VERSION:
        raise BadKey("loom_v is %r, not %r" % (loom.get("loom_v"), VERSION))
    unknown = sorted(set(loom) - set(FIELDS) - {"loom_v"})
    if unknown:
        raise BadKey("unknown fields " + ", ".join(unknown))
    missing = [name for name in FIELDS if name not in loom]
    if missing:
        raise BadKey("missing " + ", ".join(missing))
    return check_key([loom[name] for name in FIELDS])


def record_key(record):
    return parse_key(record.get("extras"))


def parse_safely(extras):
    try:
        return parse_key(extras)
    except BadKey:
        return "bad"


# ---- matrices: {"basis": 3 rows of 3, "origin": 3}, Godot space ----

def check_world(world, code, what):
    exact_fields(world, ("basis", "origin"), code=code, what=what)
    basis, origin = world["basis"], world["origin"]
    shape = (isinstance(basis, list) and len(basis) == 3 and all(isinstance(r, list) and len(r) == 3 for r in basis)
             and isinstance(origin, list) and len(origin) == 3)
    require(shape, code, what + " is not three rows of three and an origin of three")
    values = [v for r in basis for v in r] + origin
    require(all(type(v) in (int, float) and math.isfinite(v) for v in values), code, what + " is not finite")
    require(abs(det(basis)) >= SINGULAR, code, what + " is singular")
    return {"basis": [[float(v) for v in r] for r in basis], "origin": [float(v) for v in origin]}


def det(basis):
    (a, b, c), (d, e, f), (g, h, i) = basis
    return a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)


def multiply(p, q):
    """The world of q under p: p * q for affine transforms."""
    basis = [[sum(p["basis"][r][k] * q["basis"][k][c] for k in range(3)) for c in range(3)] for r in range(3)]
    origin = [sum(p["basis"][r][k] * q["origin"][k] for k in range(3)) + p["origin"][r] for r in range(3)]
    return {"basis": basis, "origin": origin}


def finite(world):
    values = [x for r in world["basis"] for x in r] + world["origin"]
    return all(v is not None and math.isfinite(v) for v in values)


def basis_failure(want, got):
    """None when the full basis matches, else the failure code. Every element is compared, and the determinant's sign
    on its own: a decomposition into absolute scales and angles would let a reflection through."""
    if not finite(got):
        return "nonfinite"
    d = det(got["basis"])
    if abs(d) < SINGULAR:
        return "singular"
    if (d < 0) != (det(want["basis"]) < 0):
        return "reflection"
    if any(abs(a - b) > TOLERANCE for ra, rb in zip(want["basis"], got["basis"]) for a, b in zip(ra, rb)):
        return "transform"
    return None


def transform_failure(want, got):
    if got is None:
        return "transform"
    failure = basis_failure(want, got)  # guard: the full basis and its determinant
    if failure is None and any(abs(a - b) > TOLERANCE for a, b in zip(want["origin"], got["origin"])):
        failure = "transform"
    return failure


def to_godot(world):
    """glTF node space to Godot space. Both are right-handed, Y-up and in metres, and the runtime import doesn't
    re-orient nodes, so this is the identity; it is applied exactly once, to raw GLB worlds."""
    return world


# ---- the intent and the map ----

def load_intent(data):
    """The intent record from its bytes: {"nodes": {key: node}, "sources": {...}}; Refused("intent") if invalid."""
    doc = strict_json(data, "intent")
    exact_fields(doc, ("format", "mesh_sources", "nodes"), ("about",), what="the intent")
    require(doc["format"] == INTENT_FORMAT, "intent", "format is not " + INTENT_FORMAT)
    sources = doc["mesh_sources"]
    require(isinstance(sources, dict), "intent", "mesh_sources is not an object")
    for name, source in sources.items():
        require(canonical_text(name), "intent", "mesh source name %r" % name)
        exact_fields(source, ("geometry",), what="mesh source " + name)
        require(is_hex64(source["geometry"]), "intent", "mesh source %s: geometry is not a SHA-256" % name)
    require(isinstance(doc["nodes"], list), "intent", "nodes is not a list")
    nodes = {}
    for index, node in enumerate(doc["nodes"]):
        what = "node %d" % index
        exact_fields(node, ("key", "parent", "world", "mesh"), ("name",), what=what)
        try:
            k = check_key(node["key"])
            parent = None if node["parent"] is None else check_key(node["parent"])
        except BadKey as exc:
            raise Refused("intent", "%s: %s" % (what, exc))
        require(k not in nodes, "intent", "%s repeats key %s" % (what, list(k)))
        require("name" not in node or isinstance(node["name"], str), "intent", what + ": name is not a string")
        mesh = node["mesh"]
        if mesh is not None:
            exact_fields(mesh, ("mesh_source", "sharing_group", "copy_reason", "variant"), what=what + " mesh")
            require(mesh["mesh_source"] in sources, "intent", what + ": unknown mesh_source")
            require(canonical_text(mesh["sharing_group"]), "intent", what + ": sharing_group")
            require(mesh["copy_reason"] is None or mesh["copy_reason"] in COPY_REASONS, "intent",
                    what + ": copy_reason is not one of " + ", ".join(COPY_REASONS))
            require(mesh["variant"] is None or is_hex64(mesh["variant"]), "intent", what + ": variant")
        nodes[k] = {"key": k, "parent": parent, "world": check_world(node["world"], "intent", what + " world"),
                    "mesh": mesh, "name": node.get("name")}
    for k, node in nodes.items():
        seen, at = {k}, node["parent"]
        while at is not None:
            require(at in nodes, "intent", "%s: parent %s is not in the intent" % (list(k), list(at)))
            require(at not in seen, "intent", "%s: parents form a cycle" % (list(k),))
            seen.add(at)
            at = nodes[at]["parent"]
        parent = node["parent"]
        if parent is not None and parent[3] == ROOT_PART and parent[:3] == k[:3]:
            require(parent[4] == k[4], "intent", "%s: a part's occurrence differs from its placement's" % (list(k),))
    check_groups(nodes)
    return {"nodes": nodes, "sources": sources}


def check_groups(nodes):
    """One group belongs to one source with one reason and variant. A source in more than one group is a declared
    copy: each group gives copy_reason and a variant, and no two groups have the same variant."""
    groups, by_source = {}, {}
    for node in nodes.values():
        mesh = node["mesh"]
        if mesh is None:
            continue
        signature = (mesh["mesh_source"], mesh["copy_reason"], mesh["variant"])
        require(groups.setdefault(mesh["sharing_group"], signature) == signature, "intent",
                "sharing group %s mixes sources, reasons or variants" % mesh["sharing_group"])
        by_source.setdefault(mesh["mesh_source"], set()).add(mesh["sharing_group"])
    for source, names in by_source.items():
        if len(names) < 2:
            continue
        require(all(groups[name][1] is not None and groups[name][2] is not None for name in names), "intent",
                "mesh source %s is split into %d groups without a declared copy reason and variant"
                % (source, len(names)))
        variants = [groups[name][2] for name in names]
        require(len(set(variants)) == len(variants), "intent", "mesh source %s: two copies with one variant" % source)


def load_map(data):
    """A source-to-survivor map captured when a keyed parent was merged into its one child."""
    doc = strict_json(data, "map")
    exact_fields(doc, ("format", "collapsed"), ("about",), code="map", what="the map")
    require(doc["format"] == MAP_FORMAT, "map", "format is not " + MAP_FORMAT)
    require(isinstance(doc["collapsed"], list), "map", "collapsed is not a list")
    entries = {}
    for index, entry in enumerate(doc["collapsed"]):
        what = "map entry %d" % index
        exact_fields(entry, ("source", "survivor", "source_local"), code="map", what=what)
        try:
            source, survivor = check_key(entry["source"]), check_key(entry["survivor"])
        except BadKey as exc:
            raise Refused("map", "%s: %s" % (what, exc))
        require(source not in entries, "map", "%s repeats source %s" % (what, list(source)))
        entries[source] = {"source": source, "survivor": survivor,
                           "source_local": check_world(entry["source_local"], "map", what + " source_local")}
    return entries


# ---- the file reference ----

def make_ref(intent_bytes, glb_bytes):
    return {"format": REF_FORMAT, "glb_sha256": sha256(glb_bytes), "intent_sha256": sha256(intent_bytes)}


def check_ref(ref, intent_bytes, glb_bytes):
    exact_fields(ref, ("format", "glb_sha256", "intent_sha256"), code="ref", what="the file reference")
    require(ref["format"] == REF_FORMAT and is_hex64(ref["glb_sha256"]) and is_hex64(ref["intent_sha256"]), "ref",
            "not a " + REF_FORMAT + " record")
    require(sha256(intent_bytes) == ref["intent_sha256"], "stale_intent", "the intent is not the referenced one")
    require(sha256(glb_bytes) == ref["glb_sha256"], "stale_file", "the GLB is not the referenced file")


# ---- the raw GLB ----

COMPONENTS = {5121: ("B", 1, 255), 5123: ("H", 2, 65535), 5125: ("I", 4, None), 5126: ("f", 4, None)}
WIDTHS = {"SCALAR": 1, "VEC3": 3, "VEC4": 4}


def read_glb(blob):
    require(len(blob) >= 20, "glb", "too short")
    magic, version, size = struct.unpack_from("<4sII", blob)
    require((magic, version, size) == (b"glTF", 2, len(blob)), "glb", "not a glTF 2 binary of its stated size")
    at, chunks = 12, []
    while at < size:
        require(at + 8 <= size, "glb", "truncated chunk header")
        length, kind = struct.unpack_from("<I4s", blob, at)
        require(at + 8 + length <= size, "glb", "truncated chunk")
        chunks.append((kind, blob[at + 8:at + 8 + length]))
        at += 8 + length
    require(chunks and chunks[0][0] == b"JSON", "glb", "the first chunk is not JSON")
    require(len(chunks) <= 2 and all(kind == b"BIN\0" for kind, _ in chunks[1:]), "glb", "unexpected chunks")
    doc = strict_json(chunks[0][1], "glb")
    require(isinstance(doc, dict), "glb", "the JSON chunk is not an object")
    return doc, chunks[1][1] if len(chunks) > 1 else b""


def items(doc, name):
    value = doc.get(name, [])
    require(isinstance(value, list) and all(isinstance(v, dict) for v in value), "glb", name + " is not a list")
    return value


def index_in(value, size, what):
    require(type(value) is int and 0 <= value < size, "glb", what + " index out of range")
    return value


def accessor(doc, binary, index):
    """The values of one accessor as lists (normalised integers as floats in [0, 1])."""
    accessors, views = items(doc, "accessors"), items(doc, "bufferViews")
    acc = accessors[index_in(index, len(accessors), "accessor")]
    require("sparse" not in acc, "glb", "sparse accessors are not supported")
    require(acc.get("componentType") in COMPONENTS and acc.get("type") in WIDTHS, "glb", "accessor type")
    code, size, scale = COMPONENTS[acc["componentType"]]
    width, count = WIDTHS[acc["type"]], acc.get("count")
    require(type(count) is int and count >= 0, "glb", "accessor count")
    view = views[index_in(acc.get("bufferView"), len(views), "buffer view")]
    require(view.get("buffer") == 0, "glb", "a buffer view outside the GLB's own buffer")
    begin, length = view.get("byteOffset", 0), view.get("byteLength", 0)
    stride = view.get("byteStride") or size * width
    start = begin + acc.get("byteOffset", 0)
    end = start + (stride * (count - 1) + size * width if count else 0)
    require(all(type(v) is int and v >= 0 for v in (begin, length, stride, start)) and end <= begin + length
            <= len(binary), "glb", "accessor outside its buffer view")
    out = []
    for i in range(count):
        values = list(struct.unpack_from("<%d%s" % (width, code), binary, start + i * stride))
        if acc.get("normalized") and scale:
            values = [v / scale for v in values]
        out.append(values)
    return out


def node_local(node):
    if "matrix" in node:
        m = node["matrix"]
        require(isinstance(m, list) and len(m) == 16 and all(type(v) in (int, float) for v in m), "glb", "matrix")
        require(m[3] == 0 and m[7] == 0 and m[11] == 0 and m[15] == 1, "glb", "a node matrix is not affine")
        require(not any(f in node for f in ("translation", "rotation", "scale")), "glb", "matrix and TRS together")
        return {"basis": [[float(m[4 * c + r]) for c in range(3)] for r in range(3)],
                "origin": [float(m[12 + r]) for r in range(3)]}
    t, q, s = node.get("translation", [0, 0, 0]), node.get("rotation", [0, 0, 0, 1]), node.get("scale", [1, 1, 1])
    require(all(isinstance(v, list) and all(type(x) in (int, float) for x in v) for v in (t, q, s))
            and (len(t), len(q), len(s)) == (3, 4, 3), "glb", "node TRS")
    x, y, z, w = q
    rotation = [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]
    return {"basis": [[rotation[r][c] * s[c] for c in range(3)] for r in range(3)], "origin": [float(v) for v in t]}


def observe_raw(blob):
    """The default scene of a GLB as observation records (parent = the parent node's index, -1 at a scene root).
    Static scenes only: animations and skins are refused."""
    doc, binary = read_glb(blob)
    require(not doc.get("animations") and not doc.get("skins"), "glb", "animations and skins are not compared")
    for name in ("buffers", "images"):
        require(all("uri" not in item for item in items(doc, name)), "glb", "external data is not allowed")
    nodes, meshes, scenes = items(doc, "nodes"), items(doc, "meshes"), items(doc, "scenes")
    scene = scenes[index_in(doc.get("scene", 0), len(scenes), "scene")]
    records, reached = [], set()
    stack = [(index_in(i, len(nodes), "scene node"), -1, IDENTITY, True) for i in reversed(scene.get("nodes", []))]
    while stack:
        index, parent, base, visible = stack.pop()
        require(index not in reached, "glb", "node %d is reached twice" % index)
        reached.add(index)
        node = nodes[index]
        world = multiply(base, node_local(node))
        visibility = node.get("extensions", {}).get("KHR_node_visibility", {})
        shown = visible and visibility.get("visible", True) is not False
        mesh = node.get("mesh")
        records.append({"index": index, "name": node.get("name"), "extras": node.get("extras"), "parent": parent,
                        "world": to_godot(world), "visible": shown,
                        "mesh": None if mesh is None else str(index_in(mesh, len(meshes), "mesh"))})
        for child in reversed(node.get("children", [])):
            stack.append((index_in(child, len(nodes), "child"), index, world, shown))
    unreachable = [i for i, node in enumerate(nodes)
                   if i not in reached and parse_safely(node.get("extras")) is not None]
    digests = {}
    for record in records:
        if record["mesh"] is not None and record["mesh"] not in digests:
            surfaces = []
            for primitive in items(meshes[int(record["mesh"])], "primitives"):
                require(primitive.get("mode", 4) == 4, "glb", "only triangle primitives are compared")
                attributes = primitive.get("attributes", {})
                require(isinstance(attributes, dict) and "POSITION" in attributes, "glb",
                        "a primitive without POSITION")
                positions = accessor(doc, binary, attributes["POSITION"])
                indices = ([v[0] for v in accessor(doc, binary, primitive["indices"])]
                           if "indices" in primitive else None)
                colors = accessor(doc, binary, attributes["COLOR_0"]) if "COLOR_0" in attributes else None
                surfaces.append((positions, indices, colors))
            digests[record["mesh"]] = dict(zip(("geometry", "variant"), mesh_digests(surfaces)))
    return {"records": records, "meshes": digests, "unreachable": unreachable,
            "order_digest": digest([{f: n.get(f) for f in ("name", "children", "mesh")} for n in nodes])}


def mesh_digests(surfaces):
    """(geometry, variant) of a mesh given as surfaces (positions, indices or None, colours or None). Each triangle
    becomes its sorted vertex triple and the triangles are sorted, then hashed as compact JSON with SHA-256. Geometry
    uses positions quantised to 1e-5 m; the variant pairs each position with its RGBA8 colour (opaque white where a
    surface has none) and is None when no surface has colours. Winding and vertex order change neither."""
    triangles, colored = [], False
    for positions, indices, colors in surfaces:
        indices = list(range(len(positions))) if indices is None else list(indices)
        require(len(indices) % 3 == 0 and all(type(i) is int and 0 <= i < len(positions) for i in indices),
                "mesh", "triangle indices")
        require(colors is None or len(colors) == len(positions), "mesh", "colour count")
        colored = colored or colors is not None
        for t in range(0, len(indices), 3):
            triangles.append([(quantise(positions[i], 3, POSITION_STEP),
                               quantise(list(colors[i]) + [1.0] * (4 - len(colors[i])), 4, COLOR_STEP)
                               if colors is not None else [COLOR_STEP] * 4) for i in indices[t:t + 3]])
    geometry = sorted(sorted(p for p, _ in tri) for tri in triangles)
    variant = sorted(sorted([p, c] for p, c in tri) for tri in triangles)
    return digest(geometry), digest(variant) if colored else None


def quantise(values, width, step):
    require(len(values) == width and all(v is not None and math.isfinite(v) for v in values), "mesh",
            "a vertex attribute is not %d finite numbers" % width)
    return [round(v * step) for v in values]


# ---- the comparison ----

def failure(code, key, detail):
    return {"code": code, "key": None if key is None else list(key), "detail": detail}


def keyed_records(observation):
    """Every observed record with a valid key, with "key" added (for diagnostics and tests)."""
    out = []
    for record in observation["records"]:
        k = parse_safely(record.get("extras"))
        if k not in (None, "bad"):
            out.append(dict(record, key=k))
    return out


def depth(expected, k):
    n, at = 0, expected[k]["parent"]
    while at is not None:
        n, at = n + 1, expected[at]["parent"]
    return n


def compare(intent, observation, mode="strict", mapping=None):
    """Compare one observation (raw or runtime) with the intent. strict: every expected key must be observed, and a
    map is ignored. reconstruct: a keyed parent missing from the file may be reconstructed through a verified map
    entry; without one it fails identity_lost as in strict mode. Records are sorted by the complete key."""
    require(mode in ("strict", "reconstruct"), "usage", "mode is strict or reconstruct")
    expected = intent["nodes"]
    names = {n["name"]: k for k, n in expected.items() if n["name"]}  # diagnostics only, never a join
    by_index = {record["index"]: record for record in observation["records"]}
    failures, seen, keys_of = [], {}, {}
    for record in observation["records"]:
        try:
            key = record_key(record)  # guard: the node's own key
        except BadKey as exc:
            failures.append(failure("bad_key", None, "node %s (%r): %s" % (record["index"], record.get("name"), exc)))
            continue
        if key is None:
            continue
        keys_of[record["index"]] = key
        seen.setdefault(key, []).append(record)  # guard: a multimap before any uniqueness check
    for index in observation.get("unreachable", []):
        failures.append(failure("unreachable", None, "keyed node %d is not in the default scene" % index))
    for k in sorted(seen):
        if len(seen[k]) > 1:
            failures.append(failure("duplicate", k, "observed %d times" % len(seen[k])))
        if k not in expected:
            failures.append(failure("unexpected", k, "keyed node %r is not in the intent" % seen[k][0].get("name")))
    once = {k: recs[0] for k, recs in seen.items() if len(recs) == 1 and k in expected}

    def observed_parent(record):
        at = record["parent"]
        while at is not None and at >= 0:
            if at in keys_of:
                return keys_of[at]
            at = by_index[at]["parent"]
        return None

    # A lost keyed parent is reconstructed only through a verified map entry, and only in reconstruct mode.
    states = {k: "observed" for k in once}
    reconstructed = {}
    if mode == "reconstruct" and mapping:
        for source, entry in sorted(mapping.items()):
            survivor = entry["survivor"]
            children = [k for k, n in expected.items() if n["parent"] == source]
            problem = (source not in expected and "the source is not in the intent"
                       or source in seen and "the source is still observed"
                       or survivor not in once and "the survivor is not observed exactly once"
                       or children != [survivor] and "the survivor is not the source's only child")
            if problem:
                failures.append(failure("bad_map", source, problem))
            else:
                reconstructed[source] = entry
    for k in sorted(expected):
        if k in seen or k in reconstructed:
            continue
        failures.append(failure("identity_lost", k, "expected key not observed"))  # guard: no repair
    worlds = {k: record["world"] for k, record in once.items()}
    for source in sorted(reconstructed, key=lambda k: depth(expected, k)):
        parent = expected[source]["parent"]
        if parent is not None and parent not in worlds:
            failures.append(failure("bad_map", source, "the source's parent is not observed"))
            continue
        # the captured local transform under the observed parent: the parent's own chain, verified, never the intent's
        world = multiply(worlds[parent] if parent is not None else IDENTITY, reconstructed[source]["source_local"])
        code = transform_failure(expected[source]["world"], world)
        if code:
            failures.append(failure(code, source, "the reconstructed world differs from the intent"))
        worlds[source] = world
        states[source] = "reconstructed"

    def expected_parent(k):
        parent = expected[k]["parent"]
        while parent in reconstructed:          # the survivor sits where its lost parent was
            parent = expected[parent]["parent"]
        return parent

    for k in sorted(once):
        record, node = once[k], expected[k]
        got, want = observed_parent(record), expected_parent(k)
        if got != want:
            failures.append(failure("parent", k, "parent %s, expected %s"
                                    % (list(got) if got else None, list(want) if want else None)))
        code = transform_failure(node["world"], record["world"])
        if code:
            failures.append(failure(code, k, "world differs from the intent"))
        if (record["mesh"] is None) != (node["mesh"] is None):
            failures.append(failure("mesh", k, "a mesh where none was expected, or none where one was"))
    failures += mesh_failures(intent, observation, once)
    records = []
    for k in sorted(states):
        parent = expected_parent(k) if states[k] == "observed" else expected[k]["parent"]
        records.append({"key": list(k), "parent": list(parent) if parent else None, "state": states[k],
                        "world": worlds.get(k, expected[k]["world"])})
    failures.sort(key=lambda f: (f["key"] or [], f["code"], f["detail"]))
    groups = {}
    for k, record in once.items():
        if record["mesh"] is not None:
            groups.setdefault(record["mesh"], []).append(list(k))
    result = {"format": RESULT_FORMAT, "mode": mode, "failures": failures, "records": records,
              "status": "failed" if failures else "reconstructed" if reconstructed else "observed",
              "sharing": sorted(sorted(g) for g in groups.values())}
    if "order_digest" in observation:
        result["order_digest"] = observation["order_digest"]
    return result


def mesh_failures(intent, observation, once):
    """Sharing as sets of keys per live mesh against sets per sharing group, over the keys observed once with a mesh
    on both sides; then each mesh's base geometry against its source and its colours against the declared variant."""
    expected, out = intent["nodes"], []
    both = {k for k, record in once.items() if record["mesh"] is not None and expected[k]["mesh"] is not None}
    want, got = {}, {}
    for k in both:
        want.setdefault(expected[k]["mesh"]["sharing_group"], set()).add(k)
        got.setdefault(once[k]["mesh"], set()).add(k)
    want_of = {k: frozenset(g) for g in want.values() for k in g}
    got_of = {k: frozenset(g) for g in got.values() for k in g}
    for k in sorted(both):
        if want_of[k] != got_of[k]:
            out.append(failure("sharing", k, "shares its mesh with %d other keys, expected %d"
                               % (len(got_of[k]) - 1, len(want_of[k]) - 1)))
        mesh, ref = observation["meshes"][once[k]["mesh"]], expected[k]["mesh"]
        if mesh["geometry"] != intent["sources"][ref["mesh_source"]]["geometry"]:
            out.append(failure("geometry", k, "base geometry differs from mesh source " + ref["mesh_source"]))
        elif mesh["variant"] != ref["variant"]:
            out.append(failure("variant", k, "colour attributes differ from the declared variant"))
    return out


# ---- the runtime check ----

def check_route(route, frozen=None):
    """The probe's route must be the fixed one; with frozen (an earlier receipt's route) it must equal that too."""
    require(isinstance(route, dict) and set(route) == set(ROUTE) | set(ROUTE_FIELDS), "route",
            "the route record's fields")
    for name, value in ROUTE.items():
        require(route[name] == value and type(route[name]) is type(value), "route",
                "%s is %r, not %r" % (name, route[name], value))
    if frozen is not None:
        require(isinstance(frozen, dict), "route", "the frozen route is not an object")
        for name in sorted(set(route) | set(frozen)):
            require(route.get(name) == frozen.get(name), "route",
                    "%s differs from the frozen route: %r, not %r" % (name, route.get(name), frozen.get(name)))


def observe_runtime(paths, godot="godot"):
    """Load each GLB through port_kit's viewer in one headless Godot run: (route, [observation or None])."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        project = root / "project"
        (project / "addons").mkdir(parents=True)
        shutil.copytree(REPO / "addons" / "port_kit", project / "addons" / "port_kit")
        shutil.copyfile(HERE / "placement_probe.gd", project / "placement_probe.gd")
        (project / "project.godot").write_text('config_version=5\n\n[application]\n\nconfig/name="placement-id"\n')
        (root / "cases.json").write_text(json.dumps([str(Path(p).resolve()) for p in paths]))
        env = dict(os.environ, HOME=tmp, XDG_DATA_HOME=tmp, XDG_CACHE_HOME=tmp, XDG_CONFIG_HOME=tmp)
        result = subprocess.run([godot, "--headless", "--audio-driver", "Dummy", "--path", str(project),
                                 "--script", "res://placement_probe.gd", "--", str(root / "cases.json"),
                                 str(root / "result.json")], env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, timeout=300)
        require(result.returncode == 0 and "Placement probe complete" in result.stdout.splitlines()
                and not any(x in result.stdout for x in ("ERROR:", "leaked at exit")), "godot",
                "the probe failed:\n" + result.stdout[-4000:])
        data = strict_json((root / "result.json").read_bytes(), "godot")
    require(isinstance(data, dict) and isinstance(data.get("cases"), list) and len(data["cases"]) == len(paths),
            "godot", "the probe's result")
    observations = []
    for case in data["cases"]:
        if not case.get("read"):
            observations.append(None)
            continue
        digests = {}
        for token, surfaces in case["meshes"].items():
            require(all(s["primitive"] == "triangles" for s in surfaces), "mesh", "only triangle surfaces")
            digests[token] = dict(zip(("geometry", "variant"), mesh_digests(
                [(s["vertices"], s["indices"], s["colors"]) for s in surfaces])))
        records = [dict(r, mesh=None if r["mesh"] is None else str(r["mesh"])) for r in case["records"]]
        observations.append({"records": records, "meshes": digests, "unreachable": []})
    return data["route"], observations


# ---- the command line ----

def report(result, as_json):
    if as_json:
        print(json.dumps(result, indent=1, sort_keys=True))
        return
    for f in result["failures"]:
        print("FAIL %-13s %s  %s" % (f["code"], json.dumps(f["key"]), f["detail"]))
    print("Placement identity %s: %d keys, %d failures" % (result["status"], len(result["records"]),
                                                           len(result["failures"])))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    ref = sub.add_parser("ref", help="bind one GLB to one intent by SHA-256")
    ref.add_argument("--intent", type=Path, required=True)
    ref.add_argument("--glb", type=Path, required=True)
    ref.add_argument("-o", "--out", type=Path)
    for name in ("raw", "runtime"):
        p = sub.add_parser(name, help="the %s check" % name)
        p.add_argument("glb", type=Path)
        p.add_argument("--intent", type=Path, required=True)
        p.add_argument("--ref", type=Path, required=True)
        p.add_argument("--mode", choices=("strict", "reconstruct"), default="strict")
        p.add_argument("--map", type=Path, help="source-to-survivor map (reconstruct mode only)")
        p.add_argument("--json", action="store_true", help="print the result record")
        if name == "runtime":
            p.add_argument("--route", type=Path, help="refuse unless the run's route is this one")
            p.add_argument("--receipt", type=Path, help="write the result with its route here")
            p.add_argument("--godot", default=shutil.which("godot") or "godot")
    args = parser.parse_args(argv)
    try:
        intent_bytes, glb_bytes = args.intent.read_bytes(), args.glb.read_bytes()
        if args.command == "ref":
            load_intent(intent_bytes)
            observe_raw(glb_bytes)
            text = json.dumps(make_ref(intent_bytes, glb_bytes), indent=1, sort_keys=True) + "\n"
            if args.out:
                args.out.write_text(text)
            else:
                sys.stdout.write(text)
            return 0
        require(args.map is None or args.mode == "reconstruct", "usage", "--map needs --mode reconstruct")
        check_ref(strict_json(args.ref.read_bytes(), "ref"), intent_bytes, glb_bytes)
        intent = load_intent(intent_bytes)
        mapping = load_map(args.map.read_bytes()) if args.map else None
        observation = observe_raw(glb_bytes)               # the runtime check takes the same refusals first
        if args.command == "runtime":
            frozen = strict_json(args.route.read_bytes(), "route") if args.route else None
            route, (observation,) = observe_runtime([args.glb], args.godot)
            check_route(route, frozen)
            require(observation is not None, "godot", "port_kit's viewer did not read the GLB")
        result = compare(intent, observation, args.mode, mapping)
        result["file"] = sha256(glb_bytes)
        if args.command == "runtime":
            result["route"] = route
            if args.receipt:
                args.receipt.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
        report(result, args.json)
        return 0 if result["status"] != "failed" else 1
    except Refused as exc:
        print("Placement refused: %s" % exc, file=sys.stderr)
        return 2
    except (OSError, subprocess.TimeoutExpired) as exc:
        print("Placement refused: %s" % type(exc).__name__, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
