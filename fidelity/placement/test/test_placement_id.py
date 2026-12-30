"""Placement identity on synthetic GLBs this test writes itself (fixtures.py): every fixture through the raw GLB check
and, with Godot on PATH (the flake's scene check), through the runtime check after port_kit's viewer loads it. The
planted copies of placement_id.py each lose one guard and must fail named tests. Without Godot only the raw, intent,
reference, route and plant cases run."""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent / "placement_id.py"
REPO = HERE.parent.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import placement_id  # noqa: E402
import fixtures as fx  # noqa: E402

GODOT = shutil.which("godot")


def codes(result):
    return {(f["code"], tuple(f["key"]) if f["key"] is not None else None) for f in result["failures"]}


def records(result):
    return {tuple(r["key"]): r for r in result["records"]}


def det(basis):
    (a, b, c), (d, e, f), (g, h, i) = basis
    return a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)


_RUNTIME = {}


def runtime_observations():
    """One Godot run over every fixture, shared by every runtime test class (plants included)."""
    if not _RUNTIME:
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, (glb, _) in fx.FIXTURES.items():
                path = Path(tmp) / (name + ".glb")
                path.write_bytes(glb())
                paths.append(path)
            route, observations = placement_id.observe_runtime(paths, GODOT)
        _RUNTIME["route"] = route
        _RUNTIME.update(zip(fx.FIXTURES, observations, strict=True))
    return _RUNTIME


class Cases:
    """Every fixture row; `observe` comes from the raw or the runtime class, `tool` is the module under test."""
    tool = placement_id

    def check(self, name, mode="strict", mapping=None):
        intent = self.tool.load_intent(fx.encode(fx.FIXTURES[name][1]()))
        return self.tool.compare(intent, self.observe(name), mode,
                                 self.tool.load_map(fx.encode(mapping)) if mapping else None)

    def assertPasses(self, result, status="observed"):
        self.assertEqual(result["failures"], [])
        self.assertEqual(result["status"], status)

    def test_hierarchy_passes(self):
        result = self.check("hierarchy")
        self.assertPasses(result)
        self.assertEqual(set(records(result)), {tuple(k) for k in (fx.A_ROOT, fx.A_A, fx.A_B, fx.B_ROOT, fx.B_A)})

    def test_mirrored_parent(self):
        """A at (9, 0, 0), B at (10, 2, 0), every determinant -1 and one shared mesh."""
        got = records(self.check("hierarchy"))
        for k, origin in ((fx.A_ROOT, (10, 0, 0)), (fx.A_A, (9, 0, 0)), (fx.A_B, (10, 2, 0))):
            world = got[tuple(k)]["world"]
            self.assertTrue(all(abs(x - y) <= 1e-5 for x, y in zip(world["origin"], origin)), (k, world))
            self.assertTrue(all(abs(x - y) <= 1e-5 for r, s in zip(world["basis"], fx.MIRROR) for x, y in zip(r, s)))
            self.assertAlmostEqual(det(world["basis"]), -1.0, delta=1e-5)
        self.assertEqual(self.check("hierarchy")["sharing"], [sorted([fx.A_A, fx.A_B, fx.B_A])])

    def test_reordered_nodes_pass(self):
        """Node array and sibling order reversed, indices remapped, all display names the same."""
        base, moved = self.check("hierarchy"), self.check("reordered")
        self.assertPasses(moved)
        self.assertEqual([(r["key"], r["parent"], r["state"]) for r in moved["records"]],
                         [(r["key"], r["parent"], r["state"]) for r in base["records"]])

    def test_swapped_part_keys_fail_by_transform(self):
        self.assertEqual(codes(self.check("swapped")), {("transform", tuple(fx.A_A)), ("transform", tuple(fx.A_B))})

    def test_reflection_removed_fails_even_for_b(self):
        """B's origin is (10, 2, 0) either way; only the full basis and its determinant catch it."""
        self.assertEqual(codes(self.check("unmirrored")),
                         {("reflection", tuple(k)) for k in (fx.A_ROOT, fx.A_A, fx.A_B)})

    def test_parent_key_dropped(self):
        self.assertEqual(codes(self.check("parent-key-dropped")),
                         {("identity_lost", tuple(fx.A_ROOT)), ("parent", tuple(fx.A_A)), ("parent", tuple(fx.A_B))})

    def test_reparented_with_compensated_world(self):
        self.assertEqual(codes(self.check("reparented")), {("parent", tuple(fx.A_B))})

    def test_object_repeated_in_another_room(self):
        got = records(self.check("hierarchy"))
        self.assertEqual(got[tuple(fx.B_A)]["parent"], fx.B_ROOT)
        self.assertEqual(got[tuple(fx.A_A)]["parent"], fx.A_ROOT)

    def test_full_tuple_duplicated(self):
        self.assertEqual(codes(self.check("duplicated")),
                         {("duplicate", tuple(k)) for k in (fx.A_ROOT, fx.A_A, fx.A_B)})

    def test_collapse_strict(self):
        """Independent parent identity required: the collapse fails, with or without a map."""
        for mapping in (None, fx.collapse_map()):
            self.assertEqual(codes(self.check("collapsed", "strict", mapping)),
                             {("identity_lost", tuple(fx.C_ROOT)), ("parent", tuple(fx.C_A))})
        self.assertPasses(self.check("collapse-kept", "strict"))

    def test_collapse_without_map(self):
        self.assertEqual(codes(self.check("collapsed", "reconstruct")),
                         {("identity_lost", tuple(fx.C_ROOT)), ("parent", tuple(fx.C_A))})

    def test_collapse_reconstructed(self):
        result = self.check("collapsed", "reconstruct", fx.collapse_map())
        self.assertPasses(result, "reconstructed")
        got = records(result)
        self.assertEqual(got[tuple(fx.C_ROOT)]["state"], "reconstructed")
        self.assertEqual(got[tuple(fx.C_A)]["state"], "observed")
        self.assertEqual(got[tuple(fx.C_A)]["parent"], None)

    def test_collapse_bad_maps(self):
        self.assertEqual(codes(self.check("collapsed", "reconstruct", fx.collapse_map(origin=(0, 0, 6)))),
                         {("transform", tuple(fx.C_ROOT))})
        self.assertEqual(codes(self.check("collapsed", "reconstruct", fx.collapse_map(survivor=fx.C_ROOT,
                                                                                    source=fx.C_A))),
                         {("bad_map", tuple(fx.C_A)), ("identity_lost", tuple(fx.C_ROOT)), ("parent", tuple(fx.C_A))})
        # nothing collapsed: the map is refused, the scene itself still passes
        self.assertEqual(codes(self.check("collapse-kept", "reconstruct", fx.collapse_map())),
                         {("bad_map", tuple(fx.C_ROOT))})

    def test_shared_mesh(self):
        self.assertPasses(self.check("shared"))

    def test_unannounced_copy(self):
        self.assertEqual(codes(self.check("unannounced")), {("sharing", tuple(fx.D_0)), ("sharing", tuple(fx.D_1))})

    def test_declared_baked_split(self):
        self.assertPasses(self.check("baked"))
        self.assertEqual(codes(self.check("baked-wrong-colour")), {("variant", tuple(fx.D_1))})
        self.assertEqual(codes(self.check("baked-moved-vertex")), {("geometry", tuple(fx.D_1))})

    def test_recombined_copies(self):
        self.assertEqual(codes(self.check("recombined")),
                         {("sharing", tuple(fx.D_0)), ("sharing", tuple(fx.D_1)), ("variant", tuple(fx.D_1))})

    def test_hidden_and_non_mesh_nodes(self):
        self.assertPasses(self.check("hidden"))
        hidden = {tuple(r["key"]) for r in self.tool.keyed_records(self.observe("hidden")) if not r["visible"]}
        self.assertEqual(hidden, {tuple(fx.E_A), tuple(fx.E_M)})
        self.assertEqual(codes(self.check("hidden-unexpected")), {("unexpected", tuple(fx.E_X))})

    def test_malformed_keys(self):
        for name in ("bad-version", "missing-field", "number-field"):
            self.assertEqual(codes(self.check(name)), {("bad_key", None)}, name)


class Raw(Cases, unittest.TestCase):
    def observe(self, name):
        return self.tool.observe_raw(fx.FIXTURES[name][0]())


@unittest.skipUnless(GODOT, "needs godot on PATH")
class Runtime(Cases, unittest.TestCase):
    def observe(self, name):
        return copy.deepcopy(runtime_observations()[name])

    def test_route(self):
        route = runtime_observations()["route"]
        self.assertTrue(route["engine"].startswith("4.7."), route)
        self.tool.check_route(route)
        self.tool.check_route(route, frozen=copy.deepcopy(route))
        for field, value in (("engine_hash", "0" * 40), ("bake_fps", 60), ("precision", "double"),
                             ("extensions", route["extensions"][1:]), ("parent", "moved")):
            other = dict(route, **{field: value})
            with self.assertRaises(placement_id.Refused, msg=field):
                self.tool.check_route(route, frozen=other)

    def test_colour_precision(self):
        """RGBA8 colours give the same variant raw and at run time for all 256 values; Godot 4.7 keeps vertex
        colours as 8 bits, truncating, so a float colour between two steps differs by one step at run time."""
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / "ramp.glb", Path(tmp) / "half.glb"]
            paths[0].write_bytes(fx.colour_ramp())
            paths[1].write_bytes(fx.half_colour())
            route, (ramp, half) = self.tool.observe_runtime(paths, GODOT)
        self.assertEqual(ramp["meshes"], placement_id.observe_raw(fx.colour_ramp())["meshes"])
        raw = placement_id.observe_raw(fx.half_colour())["meshes"]["0"]
        self.assertEqual(half["meshes"]["0"]["geometry"], raw["geometry"])
        if route["engine"].startswith("4.7."):
            self.assertNotEqual(half["meshes"]["0"]["variant"], raw["variant"])

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            glb, intent, ref, receipt = (Path(tmp) / n for n in ("s.glb", "i.json", "r.json", "receipt.json"))
            glb.write_bytes(fx.hierarchy())
            intent.write_bytes(fx.encode(fx.hierarchy_intent()))
            self.assertEqual(cli("ref", "--intent", intent, "--glb", glb, "-o", ref)[0], 0)
            rc, out = cli("runtime", "--intent", intent, "--ref", ref, glb, "--receipt", receipt, "--godot", GODOT)
            self.assertEqual(rc, 0, out)
            route = Path(tmp) / "route.json"
            route.write_text(json.dumps(json.loads(receipt.read_text())["route"]))
            rc, out = cli("runtime", "--intent", intent, "--ref", ref, glb, "--route", route, "--godot", GODOT)
            self.assertEqual(rc, 0, out)
            route.write_text(json.dumps(dict(json.loads(route.read_text()), engine="4.6.0-stable")))
            rc, out = cli("runtime", "--intent", intent, "--ref", ref, glb, "--route", route, "--godot", GODOT)
            self.assertEqual(rc, 2, out)
            self.assertIn("route", out)


def cli(*args):
    result = subprocess.run([sys.executable, "-I", "-B", str(TOOL), *map(str, args)], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, timeout=300)
    return result.returncode, result.stdout


class Inputs(unittest.TestCase):
    """The intent, the file reference, the map and the raw GLB refusals, without Godot."""

    def refused(self, data, loader=None):
        with self.assertRaises(placement_id.Refused):
            (loader or placement_id.load_intent)(fx.encode(data) if not isinstance(data, bytes) else data)

    def test_intent_refusals(self):
        good = fx.hierarchy_intent()
        placement_id.load_intent(fx.encode(good))
        def edit(fn):
            data = copy.deepcopy(good)
            fn(data)
            return data
        cases = {
            "format": lambda d: d.update(format="loom.placement-intent/2"),
            "unknown top field": lambda d: d.update(extra=1),
            "unknown node field": lambda d: d["nodes"][0].update(colour="red"),
            "short key": lambda d: d["nodes"][0].update(key=d["nodes"][0]["key"][:4]),
            "empty field": lambda d: d["nodes"][3]["key"].__setitem__(1, ""),
            "spaced field": lambda d: d["nodes"][3]["key"].__setitem__(1, " room-b"),
            "number field": lambda d: d["nodes"][3]["key"].__setitem__(2, 17),
            "leading zero": lambda d: d["nodes"][4]["key"].__setitem__(4, "00"),
            "negative occurrence": lambda d: d["nodes"][4]["key"].__setitem__(4, "-1"),
            "reserved part": lambda d: d["nodes"][4]["key"].__setitem__(3, "@top"),
            "duplicate key": lambda d: d["nodes"].append(copy.deepcopy(d["nodes"][1])),
            "unknown parent": lambda d: d["nodes"][4].update(parent=fx.key("room-z", "17", "@root")),
            "cycle": lambda d: d["nodes"][0].update(parent=fx.A_A),
            "occurrence differs from its parent": lambda d: (d["nodes"][4]["key"].__setitem__(4, "1")),
            "singular world": lambda d: d["nodes"][1]["world"].update(basis=[[1, 0, 0], [0, 0, 0], [0, 0, 1]]),
            "short basis": lambda d: d["nodes"][1]["world"].update(basis=[[1, 0, 0], [0, 1, 0]]),
            "unknown mesh source": lambda d: d["nodes"][1]["mesh"].update(mesh_source="cube"),
            "unknown copy reason": lambda d: d["nodes"][1]["mesh"].update(copy_reason="split"),
            "two groups without a reason": lambda d: d["nodes"][2]["mesh"].update(sharing_group="tri/other"),
            "missing variant": lambda d: d["nodes"][1]["mesh"].pop("variant"),
            "bad geometry digest": lambda d: d["mesh_sources"]["tri"].update(geometry="xyz"),
        }
        for name, fn in cases.items():
            with self.subTest(name):
                self.refused(edit(fn))
        self.refused(fx.encode(good).replace(b"10.0", b"NaN", 1))
        self.refused(b"{\"format\": \"loom.placement-intent/1\", \"format\": \"x\"}")

    def test_copy_groups(self):
        placement_id.load_intent(fx.encode(fx.copies_intent(True)))
        same = fx.copies_intent(True)
        same["nodes"][1]["mesh"]["variant"] = fx.RED_VARIANT        # a declared copy that changes nothing
        self.refused(same)
        undeclared = fx.copies_intent(True)
        undeclared["nodes"][1]["mesh"]["copy_reason"] = None
        self.refused(undeclared)

    def test_map_refusals(self):
        placement_id.load_map(fx.encode(fx.collapse_map()))
        bad = fx.collapse_map()
        bad["collapsed"][0]["source_local"]["origin"] = [0, 0]
        self.refused(bad, placement_id.load_map)
        bad = fx.collapse_map()
        bad["collapsed"].append(copy.deepcopy(bad["collapsed"][0]))
        self.refused(bad, placement_id.load_map)
        self.refused(dict(fx.collapse_map(), format="loom.placement-map/2"), placement_id.load_map)

    def test_stale_file(self):
        """A mutated GLB gets a fresh file reference; the intent is the original one."""
        intent, glb, moved = fx.encode(fx.hierarchy_intent()), fx.hierarchy(), fx.hierarchy("reordered")
        ref = placement_id.make_ref(intent, glb)
        placement_id.check_ref(ref, intent, glb)
        with self.assertRaises(placement_id.Refused) as caught:
            placement_id.check_ref(ref, intent, moved)
        self.assertEqual(caught.exception.code, "stale_file")
        fresh = placement_id.make_ref(intent, moved)
        placement_id.check_ref(fresh, intent, moved)
        self.assertEqual(fresh["intent_sha256"], ref["intent_sha256"])
        with self.assertRaises(placement_id.Refused) as caught:
            placement_id.check_ref(ref, intent.replace(b"room-b", b"room-c"), glb)
        self.assertEqual(caught.exception.code, "stale_intent")

    def test_order_digest_is_separate(self):
        """The file-order digest changes on a valid reorder; the semantic result does not."""
        a, b = placement_id.observe_raw(fx.hierarchy()), placement_id.observe_raw(fx.hierarchy("reordered"))
        self.assertNotEqual(a["order_digest"], b["order_digest"])
        intent = placement_id.load_intent(fx.encode(fx.hierarchy_intent()))
        self.assertEqual(placement_id.compare(intent, a)["records"], placement_id.compare(intent, b)["records"])

    def test_raw_refusals(self):
        s = fx.Scene()
        s.node("a", fx.A_A, translation=(1, 0, 0), root=True)
        s.node("lost", fx.A_B, translation=(0, 2, 0))                      # in no scene
        observation = placement_id.observe_raw(s.glb())
        self.assertEqual(observation["unreachable"], [1])
        doc = json.loads(fx.hierarchy()[20:20 + int.from_bytes(fx.hierarchy()[12:16], "little")])
        for name, fn in {
            "animation": lambda d: d.update(animations=[{"channels": [], "samplers": []}]),
            "skin": lambda d: d.update(skins=[{"joints": [0]}]),
            "two parents": lambda d: d["nodes"][4]["children"].append(0),
            "projective matrix": lambda d: d["nodes"][2].update(matrix=d["nodes"][2]["matrix"][:15] + [2.0]),
            "external buffer": lambda d: d["buffers"][0].update(uri="scene.bin"),
            "sparse accessor": lambda d: d["accessors"][0].update(sparse={"count": 1}),
        }.items():
            with self.subTest(name):
                changed = copy.deepcopy(doc)
                fn(changed)
                with self.assertRaises(placement_id.Refused):
                    placement_id.observe_raw(fx.container(changed, raw_binary(fx.hierarchy())))

    def test_observed_matrix_refusals(self):
        intent = placement_id.load_intent(fx.encode(fx.collapse_intent()))
        observation = placement_id.observe_raw(fx.collapse(False))
        for value, code in ((None, "nonfinite"), (0.0, "singular")):
            changed = copy.deepcopy(observation)
            for record in changed["records"]:
                if placement_id.record_key(record) == tuple(fx.C_A):
                    record["world"]["basis"][1] = [value, value, value]
            self.assertEqual(codes(placement_id.compare(intent, changed)), {(code, tuple(fx.C_A))}, code)

    def test_mesh_digest(self):
        """Winding and vertex order don't matter; one moved vertex or colour does."""
        geometry, variant = placement_id.mesh_digests([(fx.TRI, [0, 1, 2], fx.RED)])
        self.assertEqual((geometry, variant), fx.source_digests(fx.TRI, fx.RED))
        flipped = [fx.TRI[2], fx.TRI[0], fx.TRI[1]]
        self.assertEqual(placement_id.mesh_digests([(flipped, [0, 2, 1], fx.RED)]), (geometry, variant))
        self.assertEqual(placement_id.mesh_digests([(fx.TRI, None, None)]), (geometry, None))
        self.assertNotEqual(placement_id.mesh_digests([(fx.MOVED, [0, 1, 2], fx.RED)])[0], geometry)
        self.assertNotEqual(placement_id.mesh_digests([(fx.TRI, [0, 1, 2], fx.BLUE)])[1], variant)

    def test_route_constants(self):
        """The route the probe declares is the one viewer.gd's read_scene takes at 30 FPS."""
        viewer = (REPO / "addons" / "port_kit" / "viewer" / "viewer.gd").read_text()
        self.assertIn("doc.append_from_file(path, state) != OK", viewer)
        self.assertIn("return doc.generate_scene(state, bake_hz, false, true) as Node3D", viewer)
        probe = (HERE.parent / "placement_probe.gd").read_text()
        self.assertIn('viewer.read_scene(path, BAKE_FPS)', probe)
        self.assertEqual(placement_id.ROUTE["bake_fps"], 30)
        route = dict(placement_id.ROUTE, engine="4.7.2-stable", engine_hash="a" * 40, precision="single",
                     extensions=["KHR_node_visibility"])
        placement_id.check_route(route)
        with self.assertRaises(placement_id.Refused):
            placement_id.check_route(dict(route, trimming=True))

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = {n: Path(tmp) / n for n in ("s.glb", "i.json", "r.json", "m.json", "c.glb", "ci.json", "cr.json")}
            files["s.glb"].write_bytes(fx.hierarchy("swapped"))
            files["i.json"].write_bytes(fx.encode(fx.hierarchy_intent()))
            self.assertEqual(cli("ref", "--intent", files["i.json"], "--glb", files["s.glb"], "-o", files["r.json"])[0],
                             0)
            rc, out = cli("raw", "--intent", files["i.json"], "--ref", files["r.json"], files["s.glb"])
            self.assertEqual(rc, 1, out)
            self.assertIn("transform", out)
            files["s.glb"].write_bytes(fx.hierarchy())
            rc, out = cli("raw", "--intent", files["i.json"], "--ref", files["r.json"], files["s.glb"])
            self.assertEqual(rc, 2, out)
            self.assertIn("stale_file", out)
            files["c.glb"].write_bytes(fx.collapse(True))
            files["ci.json"].write_bytes(fx.encode(fx.collapse_intent()))
            files["m.json"].write_bytes(fx.encode(fx.collapse_map()))
            cli("ref", "--intent", files["ci.json"], "--glb", files["c.glb"], "-o", files["cr.json"])
            base = ["raw", "--intent", files["ci.json"], "--ref", files["cr.json"], files["c.glb"]]
            rc, out = cli(*base, "--mode", "reconstruct", "--map", files["m.json"], "--json")
            self.assertEqual(rc, 0, out)
            self.assertEqual(json.loads(out)["status"], "reconstructed")
            self.assertEqual(cli(*base)[0], 1)
            self.assertEqual(cli(*base, "--map", files["m.json"])[0], 2)          # a map needs --mode reconstruct


def raw_binary(blob):
    length = int.from_bytes(blob[12:16], "little")
    rest = blob[20 + length:]
    return rest[8:8 + int.from_bytes(rest[:4], "little")]


# ---- plants: copies of placement_id.py with one guard removed ----

PLANTS = {
    "join by display name": (
        "key = record_key(record)  # guard: the node's own key",
        "key = names.get(record.get(\"name\"))",
        ["test_reordered_nodes_pass", "test_swapped_part_keys_fail_by_transform"]),
    "decomposed scale and angles": (
        "failure = basis_failure(want, got)  # guard: the full basis and its determinant",
        "failure = decomposed_failure(want, got)",
        ["test_reflection_removed_fails_even_for_b"]),
    "uniqueness before the multimap": (
        "seen.setdefault(key, []).append(record)  # guard: a multimap before any uniqueness check",
        "seen[key] = [record]",
        ["test_full_tuple_duplicated"]),
    "collapse without a map": (
        "failures.append(failure(\"identity_lost\", k, \"expected key not observed\"))  # guard: no repair",
        "states[k] = \"reconstructed\"",
        ["test_collapse_strict", "test_collapse_without_map", "test_parent_key_dropped"]),
}

DECOMPOSED = '''
def decomposed_failure(want, got):
    """The planted comparison: absolute column scales and YXZ angles of the normalised basis."""
    import math
    def parts(basis):
        cols = [[basis[r][c] for r in range(3)] for c in range(3)]
        scale = [math.sqrt(sum(v * v for v in col)) for col in cols]
        m = [[basis[r][c] / scale[c] for c in range(3)] for r in range(3)]
        return scale + [math.asin(max(-1.0, min(1.0, -m[1][2]))), math.atan2(m[0][2], m[2][2]),
                        math.atan2(m[1][0], m[1][1])]
    if not all(math.isfinite(v) for row in got for v in row):
        return "nonfinite"
    if any(abs(a - b) > TOLERANCE for a, b in zip(parts(want), parts(got))):
        return "transform"
    return None
'''


def planted(name):
    before, after, _ = PLANTS[name]
    source = TOOL.read_text()
    if source.count(before) != 1:
        raise AssertionError("plant %r: its guard line is not in placement_id.py exactly once" % name)
    source = source.replace(before, after) + DECOMPOSED
    module = types.ModuleType("placement_id_planted")
    module.__file__ = str(TOOL)
    exec(compile(source, str(TOOL) + " (planted: %s)" % name, "exec"), module.__dict__)
    return module


class Plants(unittest.TestCase):
    """Each planted copy must fail exactly its named tests, through the raw check and (with Godot) the runtime one."""

    def run_named(self, base, tool, names):
        cls = type("Planted" + base.__name__, (base,), {"tool": tool})
        result = unittest.TestResult()
        unittest.TestSuite(cls(n) for n in names).run(result)
        self.assertEqual(result.skipped, [])
        return {test._testMethodName for test, _ in result.failures + result.errors}

    def test_plants(self):
        bases = [Raw] + ([Runtime] if GODOT else [])
        for name, (_, _, names) in PLANTS.items():
            tool = planted(name)
            for base in bases:
                with self.subTest(plant=name, check=base.__name__):
                    self.assertEqual(self.run_named(base, tool, names), set(names))
                    self.assertEqual(self.run_named(base, placement_id, names), set())


if __name__ == "__main__":
    unittest.main()
