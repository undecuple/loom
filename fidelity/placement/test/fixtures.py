"""Synthetic GLBs and intent records for the placement identity tests, written with the standard library only.

Every fixture is a toy scene of one shared triangle. The intent records are written here from the scene description
with literal Godot-space worlds, not from anything the tool computes. Profiles, rooms and objects are made up."""
import copy
import hashlib
import json
import math
import struct

TRI = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)]
MOVED = [(0.0, 0.0, 0.0), (1.0, 0.5, 0.0), (0.0, 1.0, 0.0)]    # one vertex of the base triangle moved
RED = [(1.0, 0.0, 0.0, 1.0)] * 3
BLUE = [(0.0, 0.0, 1.0, 1.0)] * 3

IDENTITY = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
MIRROR = [[-1, 0, 0], [0, 1, 0], [0, 0, 1]]                     # diag(-1, 1, 1)
TURN = [[0, 0, 1], [0, 1, 0], [-1, 0, 0]]                       # 90 degrees about +Y
TURN_Q = [0.0, math.sqrt(0.5), 0.0, math.sqrt(0.5)]


def key(container, obj, part, occurrence="0", profile="toy"):
    return [profile, container, obj, part, occurrence]


def extras(k):
    return {"loom_v": "1", "loom_profile": k[0], "loom_container": k[1], "loom_object": k[2], "loom_part": k[3],
            "loom_occurrence": k[4]}


def world(basis, origin):
    return {"basis": [list(map(float, row)) for row in basis], "origin": list(map(float, origin))}


def column_major(basis, origin):
    """A glTF node matrix (column-major) from rows of a basis and an origin."""
    out = []
    for c in range(3):
        out += [float(basis[r][c]) for r in range(3)] + [0.0]
    return out + [float(v) for v in origin] + [1.0]


# ---- the GLB writer ----

class Scene:
    """A glTF document under construction: meshes of one triangle, nodes, and one binary buffer."""

    def __init__(self):
        self.doc = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": []}], "nodes": [], "meshes": [],
                    "accessors": [], "bufferViews": [], "buffers": []}
        self.binary = bytearray()

    def _view(self, data):
        self.binary += b"\0" * (-len(self.binary) % 4)
        self.doc["bufferViews"].append({"buffer": 0, "byteOffset": len(self.binary), "byteLength": len(data)})
        self.binary += data
        return len(self.doc["bufferViews"]) - 1

    def _accessor(self, view, component, count, kind, **more):
        self.doc["accessors"].append(dict(bufferView=view, componentType=component, count=count, type=kind, **more))
        return len(self.doc["accessors"]) - 1

    def mesh(self, positions=TRI, colors=None, indices=(0, 1, 2)):
        flat = [v for p in positions for v in p]
        attributes = {"POSITION": self._accessor(
            self._view(struct.pack("<%df" % len(flat), *flat)), 5126, len(positions), "VEC3",
            min=[min(p[i] for p in positions) for i in range(3)], max=[max(p[i] for p in positions) for i in range(3)])}
        if colors is not None:
            flat = [v for c in colors for v in c]
            attributes["COLOR_0"] = self._accessor(self._view(struct.pack("<%df" % len(flat), *flat)), 5126,
                                                   len(colors), "VEC4")
        primitive = {"attributes": attributes, "mode": 4}
        if indices is not None:
            primitive["indices"] = self._accessor(self._view(struct.pack("<%dH" % len(indices), *indices)), 5123,
                                                  len(indices), "SCALAR")
        self.doc["meshes"].append({"primitives": [primitive]})
        return len(self.doc["meshes"]) - 1

    def node(self, name, k=None, *, mesh=None, translation=None, rotation=None, scale=None, matrix=None,
             children=(), hidden=False, root=False, more_extras=None):
        record = {"name": name}
        if k is not None or more_extras:
            record["extras"] = dict(extras(k) if k is not None else {}, **(more_extras or {}))
        for field, value in (("mesh", mesh), ("translation", translation), ("rotation", rotation),
                             ("scale", scale), ("matrix", matrix)):
            if value is not None:
                record[field] = list(value) if field != "mesh" else value
        if children:
            record["children"] = list(children)
        if hidden:
            record["extensions"] = {"KHR_node_visibility": {"visible": False}}
            self.doc["extensionsUsed"] = ["KHR_node_visibility"]
        self.doc["nodes"].append(record)
        index = len(self.doc["nodes"]) - 1
        if root:
            self.doc["scenes"][0]["nodes"].append(index)
        return index

    def glb(self, reorder=False):
        doc = copy.deepcopy(self.doc)
        doc["buffers"] = [{"byteLength": len(self.binary)}] if self.binary else []
        doc = {name: value for name, value in doc.items() if value != []}
        if reorder:
            doc = reordered(doc)
        return container(doc, bytes(self.binary))


def reordered(doc):
    """The same scene with the node array and every sibling list reversed, each index remapped, and every display
    name the same."""
    n = len(doc["nodes"])
    new = [None] * n
    for old, record in enumerate(doc["nodes"]):
        record = dict(record, name="part")
        if "children" in record:
            record["children"] = [n - 1 - c for c in reversed(record["children"])]
        new[n - 1 - old] = record
    doc["nodes"] = new
    doc["scenes"] = [{"nodes": [n - 1 - c for c in reversed(s["nodes"])]} for s in doc["scenes"]]
    return doc


def container(doc, binary=b""):
    """A GLB: the JSON chunk, then the BIN chunk when there is one."""
    meta = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
    meta += b" " * (-len(meta) % 4)
    binary += b"\0" * (-len(binary) % 4)
    body = struct.pack("<I4s", len(meta), b"JSON") + meta
    if binary:
        body += struct.pack("<I4s", len(binary), b"BIN\0") + binary
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


# ---- expected mesh digests, computed here from the source data ----

def _q(v, scale):
    return [round(x * scale) for x in v]


def source_digests(positions, colors=None, indices=(0, 1, 2)):
    """(geometry, variant) of a one-triangle mesh, by the README's definition: triangles as sorted vertex triples of
    positions quantised to 1e-5 m (and RGBA8 colours for the variant), the triangle list sorted, as compact JSON,
    SHA-256."""
    tri = [indices[i:i + 3] for i in range(0, len(indices), 3)]
    geo = sorted(sorted(_q(positions[i], 100000) for i in t) for t in tri)
    blob = lambda x: hashlib.sha256(json.dumps(x, separators=(",", ":")).encode()).hexdigest()
    if colors is None:
        return blob(geo), None
    var = sorted(sorted([_q(positions[i], 100000), _q(colors[i], 255)] for i in t) for t in tri)
    return blob(geo), blob(var)


GEOMETRY, _ = source_digests(TRI)
_, RED_VARIANT = source_digests(TRI, RED)
_, BLUE_VARIANT = source_digests(TRI, BLUE)


def mesh_ref(group="tri/base", reason=None, variant=None, source="tri"):
    return {"mesh_source": source, "sharing_group": group, "copy_reason": reason, "variant": variant}


def intent(nodes):
    return {"format": "loom.placement-intent/1", "mesh_sources": {"tri": {"geometry": GEOMETRY}}, "nodes": nodes}


def row(k, parent, basis, origin, mesh=None, name=None):
    out = {"key": k, "parent": parent, "world": world(basis, origin), "mesh": mesh}
    if name:
        out["name"] = name
    return out


def encode(record):
    return json.dumps(record, indent=1, sort_keys=True).encode()


# ---- the scenes ----

A_ROOT, A_A, A_B = key("room-a", "17", "@root"), key("room-a", "17", "a"), key("room-a", "17", "b")
B_ROOT, B_A = key("room-b", "17", "@root"), key("room-b", "17", "a")


def hierarchy_intent():
    """Room a: object 17 under a mirrored logical parent at (10, 0, 0) with parts a (1, 0, 0) and b (0, 2, 0).
    Room b: object 17 again, under an unmirrored parent at (0, 0, -5), part a at (1, 0, 0). One shared mesh."""
    return intent([
        row(A_ROOT, None, MIRROR, (10, 0, 0), name="root"),
        row(A_A, A_ROOT, MIRROR, (9, 0, 0), mesh_ref(), name="a"),
        row(A_B, A_ROOT, MIRROR, (10, 2, 0), mesh_ref(), name="b"),
        row(B_ROOT, None, IDENTITY, (0, 0, -5), name="root"),
        row(B_A, B_ROOT, IDENTITY, (1, 0, -5), mesh_ref(), name="a"),
    ])


def hierarchy(variant="base"):
    """The GLB of hierarchy_intent(), or one planted variant of it."""
    s = Scene()
    tri = s.mesh()
    a_key, b_key = (A_B, A_A) if variant == "swapped" else (A_A, A_B)
    a = s.node("a", a_key, mesh=tri, translation=(1, 0, 0))
    kids = [a]
    if variant == "reparented":
        # b leaves its parent; its own matrix keeps the same world
        s.node("b", A_B, mesh=tri, matrix=column_major(MIRROR, (10, 2, 0)), root=True)
    else:
        kids.append(s.node("b", b_key, mesh=tri, translation=(0, 2, 0)))
    parent_basis = IDENTITY if variant == "unmirrored" else MIRROR
    s.node("root", None if variant == "parent-key-dropped" else A_ROOT, matrix=column_major(parent_basis, (10, 0, 0)),
           children=kids, root=True)
    ba = s.node("a", B_A, mesh=tri, translation=(1, 0, 0))
    s.node("root", B_ROOT, translation=(0, 0, -5), children=[ba], root=True)
    if variant == "duplicated":
        # the whole room-a placement again, full tuples unchanged, elsewhere
        da = s.node("a", A_A, mesh=tri, translation=(1, 0, 0))
        db = s.node("b", A_B, mesh=tri, translation=(0, 2, 0))
        s.node("root", A_ROOT, matrix=column_major(MIRROR, (10, 0, 7)), children=[da, db], root=True)
    return s.glb(reorder=variant == "reordered")


C_ROOT, C_A = key("room-c", "30", "@root"), key("room-c", "30", "a")


def collapse_intent():
    """One keyed parent turned 90 degrees about Y at (0, 0, 5) and one keyed mesh at local (1, 0, 0)."""
    return intent([row(C_ROOT, None, TURN, (0, 0, 5)),
                   row(C_A, C_ROOT, TURN, (0, 0, 4), mesh_ref())])


def collapse(collapsed):
    s = Scene()
    tri = s.mesh()
    if collapsed:
        s.node("a", C_A, mesh=tri, matrix=column_major(TURN, (0, 0, 4)), root=True)
    else:
        a = s.node("a", C_A, mesh=tri, translation=(1, 0, 0))
        s.node("root", C_ROOT, translation=(0, 0, 5), rotation=TURN_Q, children=[a], root=True)
    return s.glb()


def collapse_map(origin=(0, 0, 5), survivor=C_A, source=C_ROOT):
    return {"format": "loom.placement-map/1",
            "collapsed": [{"source": source, "survivor": survivor, "source_local": world(TURN, origin)}]}


D_0, D_1 = key("room-d", "40", "a", "0"), key("room-d", "40", "a", "1")


def copies_intent(baked):
    if baked:
        refs = (mesh_ref("tri/red", "baked_vertex_color", RED_VARIANT),
                mesh_ref("tri/blue", "baked_vertex_color", BLUE_VARIANT))
    else:
        refs = (mesh_ref(), mesh_ref())
    return intent([row(D_0, None, IDENTITY, (-2, 0, 0), refs[0]), row(D_1, None, IDENTITY, (2, 0, 0), refs[1])])


def copies(variant):
    """Two placements of object 40: one shared mesh, an unannounced copy, a baked red and blue split, or faults."""
    s = Scene()
    if variant == "shared":
        m0 = m1 = s.mesh()
    elif variant == "unannounced":
        m0, m1 = s.mesh(), s.mesh()
    elif variant == "baked":
        m0, m1 = s.mesh(colors=RED), s.mesh(colors=BLUE)
    elif variant == "baked-wrong-colour":
        m0, m1 = s.mesh(colors=RED), s.mesh(colors=RED)
    elif variant == "baked-moved-vertex":
        m0, m1 = s.mesh(colors=RED), s.mesh(MOVED, colors=BLUE)
    elif variant == "recombined":
        m0 = m1 = s.mesh(colors=RED)
    else:
        raise ValueError(variant)
    s.node("p0", D_0, mesh=m0, translation=(-2, 0, 0), root=True)
    s.node("p1", D_1, mesh=m1, translation=(2, 0, 0), root=True)
    return s.glb()


E_ROOT, E_A, E_M, E_X = (key("room-e", "50", "@root"), key("room-e", "50", "a"), key("room-e", "50", "m"),
                         key("room-e", "50", "x"))


def hidden_intent():
    """A visible logical parent with a hidden mesh part and a hidden marker (no mesh)."""
    return intent([row(E_ROOT, None, IDENTITY, (0, 3, 0)),
                   row(E_A, E_ROOT, IDENTITY, (1, 3, 0), mesh_ref()),
                   row(E_M, E_ROOT, IDENTITY, (0, 4, 0))])


def hidden(unexpected=False):
    s = Scene()
    tri = s.mesh()
    kids = [s.node("a", E_A, mesh=tri, translation=(1, 0, 0), hidden=True),
            s.node("m", E_M, translation=(0, 1, 0), hidden=True)]
    if unexpected:
        kids.append(s.node("x", E_X, translation=(0, 2, 0), hidden=True))
    s.node("root", E_ROOT, translation=(0, 3, 0), children=kids, root=True)
    return s.glb()


def keyed_marker(fields):
    """One top-level node whose extras are exactly `fields` (for malformed-key cases)."""
    s = Scene()
    s.node("m", None, translation=(0, 0, 0), root=True, more_extras=fields)
    return s.glb()


# name: (GLB, intent) for every fixture both checks run
FIXTURES = {
    "hierarchy": (lambda: hierarchy(), hierarchy_intent),
    "reordered": (lambda: hierarchy("reordered"), hierarchy_intent),
    "swapped": (lambda: hierarchy("swapped"), hierarchy_intent),
    "unmirrored": (lambda: hierarchy("unmirrored"), hierarchy_intent),
    "parent-key-dropped": (lambda: hierarchy("parent-key-dropped"), hierarchy_intent),
    "reparented": (lambda: hierarchy("reparented"), hierarchy_intent),
    "duplicated": (lambda: hierarchy("duplicated"), hierarchy_intent),
    "collapse-kept": (lambda: collapse(False), collapse_intent),
    "collapsed": (lambda: collapse(True), collapse_intent),
    "shared": (lambda: copies("shared"), lambda: copies_intent(False)),
    "unannounced": (lambda: copies("unannounced"), lambda: copies_intent(False)),
    "baked": (lambda: copies("baked"), lambda: copies_intent(True)),
    "baked-wrong-colour": (lambda: copies("baked-wrong-colour"), lambda: copies_intent(True)),
    "baked-moved-vertex": (lambda: copies("baked-moved-vertex"), lambda: copies_intent(True)),
    "recombined": (lambda: copies("recombined"), lambda: copies_intent(True)),
    "hidden": (lambda: hidden(), hidden_intent),
    "hidden-unexpected": (lambda: hidden(True), hidden_intent),
    "bad-version": (lambda: keyed_marker(dict(extras(key("room-f", "1", "a")), loom_v="2")), lambda: intent([])),
    "missing-field": (lambda: keyed_marker({k: v for k, v in extras(key("room-f", "1", "a")).items()
                                            if k != "loom_object"}), lambda: intent([])),
    "number-field": (lambda: keyed_marker(dict(extras(key("room-f", "1", "a")), loom_object=17)), lambda: intent([])),
}


def colour_ramp():
    """One triangle per 8-bit value k, coloured (k, 255 - k, 7k mod 256, 255) as normalised UNSIGNED_BYTE."""
    s = Scene()
    positions, colors = [], []
    for k in range(256):
        positions += [(k, 0, 0), (k + 1, 0, 0), (k, 1, 0)]
        colors += [(k, 255 - k, (k * 7) % 256, 255)] * 3
    flat = [v for p in positions for v in p]
    position = s._accessor(s._view(struct.pack("<%df" % len(flat), *flat)), 5126, len(positions), "VEC3",
                           min=[0, 0, 0], max=[256, 1, 0])
    flat = [v for c in colors for v in c]
    color = s._accessor(s._view(struct.pack("<%dB" % len(flat), *flat)), 5121, len(colors), "VEC4", normalized=True)
    s.doc["meshes"].append({"primitives": [{"attributes": {"POSITION": position, "COLOR_0": color}, "mode": 4}]})
    s.node("ramp", D_0, mesh=0, root=True)
    return s.glb()


def half_colour():
    """A float colour between two 8-bit steps: (0.5, 0.25, 0.75, 1)."""
    s = Scene()
    s.node("half", D_0, mesh=s.mesh(colors=[(0.5, 0.25, 0.75, 1.0)] * 3), root=True)
    return s.glb()
