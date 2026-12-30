"""Tests for service_trace.py on hand-written synthetic traces (no game data, no runtime).

Each fixture is a small toy contract: an allocator, a file service and a few threads. The native and reference runs
use different raw addresses and handles on purpose, so a pass proves the identities were matched, not the values.
"""
import contextlib
import copy
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

import service_trace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "lift", "imports"))
import import_status  # noqa: E402


def P(x):
    return f"0x{x:08x}"


def u32(v):
    return {"type": "u32", "value": v}


def i32(v):
    return {"type": "i32", "value": v}


def ptr(raw):
    return {"type": "ptr", "raw": P(raw)}


def hnd(raw, kind="file"):
    return {"type": "handle", "kind": kind, "raw": P(raw)}


VOID = {"type": "void"}


def header(run, build, **kw):
    h = {"type": "header", "schema": "loom.service/1", "byte_order": "big", "pointer_width": 32,
         "fixture": "toy-boot", "build": build, "run": run, "scenario": "boot", "seed": "0x2a",
         "bounds": {"max_output_bytes": 4096}, "expect": {"terminal": "exit", "milestone": "done"},
         "capture": {"outputs": "full", "guards": True}, "invalid": {"ptr": ["0xffffffff"], "handle": ["0xffffffff"]},
         "provenance": {"emitter": "toy-emitter"}}
    h.update(kw)
    return h


def ev(thread, seq, kind, **kw):
    return dict({"type": kind, "thread": thread, "seq": seq}, **kw)


def enter(thread, seq, call, module, op, args, **kw):
    return ev(thread, seq, "enter", call=call, module=module, operation=op, args=args, **kw)


def ret(thread, seq, call, result, **kw):
    return ev(thread, seq, "return", call=call, result=result, **kw)


def out(arg, cap, defined, before, after, guard=("cdcd", "cdcd"), **kw):
    o = {"arg": arg, "capacity": cap, "defined": defined, "before": before, "after": after}
    if guard is not None:
        o["guard"] = {"before": guard[0], "after": guard[1]}
    o.update(kw)
    return o


def toy(base, h):
    """One thread: allocate, open, two reads into the allocation, close, free. Sequence 7 is the first read."""
    return [
        ev("main", 1, "milestone", name="runtime_ready"),
        enter("main", 2, "c1", "toy_mem", "alloc", [u32(16)]),
        ret("main", 3, "c1", ptr(base), creates=[{"what": "region", "kind": "heap", "raw": P(base), "size": 16}]),
        enter("main", 4, "c2", "toy_io", "open", [u32(0)]),
        ret("main", 5, "c2", hnd(h), creates=[{"what": "handle", "kind": "file", "raw": P(h)}]),
        ev("main", 6, "milestone", name="files_ready"),
        enter("main", 7, "c3", "toy_io", "read", [hnd(h), ptr(base + 4), u32(4)]),
        ret("main", 8, "c3", i32(2), outputs=[out(1, 4, [[0, 2]], "0000aaaa", "4142aaaa")]),
        enter("main", 9, "c4", "toy_io", "read", [hnd(h), ptr(base + 8), u32(4)]),
        ret("main", 10, "c4", i32(2), outputs=[out(1, 4, [[0, 2]], "0000aaaa", "4344aaaa")]),
        enter("main", 11, "c5", "toy_io", "close", [hnd(h)]),
        ret("main", 12, "c5", i32(0), retires=[{"what": "handle", "kind": "file", "raw": P(h)}]),
        enter("main", 13, "c6", "toy_mem", "free", [ptr(base)]),
        ret("main", 14, "c6", VOID, retires=[{"what": "region", "raw": P(base)}]),
        ev("main", 15, "milestone", name="done"),
    ]


NATIVE = (0x2000, 7)
REFERENCE = (0x9000, 81)


def at(events, thread, seq):
    return next(e for e in events if e["thread"] == thread and e["seq"] == seq)


def manifest(events, run, terminal="exit"):
    """Counts and SHA-256 digests per thread, computed here independently of the tool."""
    threads = {}
    for e in events:
        threads.setdefault(e["thread"], []).append(e)
    m = {"type": "manifest", "run": run, "threads": {}, "terminal": {"reason": terminal}}
    for t, evs in threads.items():
        lines = [json.dumps(e, sort_keys=True, separators=(",", ":")) for e in sorted(evs, key=lambda e: e["seq"])]
        m["threads"][t] = {"events": len(evs), "drops": 0,
                           "digest": hashlib.sha256("\n".join(lines).encode()).hexdigest()}
    return m


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.addCleanup(self.tmp.cleanup)
        self.n = 0

    def write(self, name, records):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            for r in records:
                f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")
        return path

    def trace(self, events, run, build, *, head=None, terminal="exit", edit=None, footer=True):
        m = manifest(events, run, terminal)
        if edit:
            edit(m)
        recs = [head or header(run, build)] + events + ([m] if footer else [])
        self.n += 1
        return self.write(f"t{self.n}.jsonl", recs)

    def compare(self, native, reference, *extra, nhead=None, rhead=None, nterm="exit", rterm="exit", nedit=None,
                redit=None, nfooter=True):
        n = self.trace(native, "run-n", "build-n", head=nhead, terminal=nterm, edit=nedit, footer=nfooter)
        r = self.trace(reference, "run-r", "build-r", head=rhead, terminal=rterm, edit=redit)
        report = os.path.join(self.dir, f"report{self.n}.json")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            code = service_trace.main(["compare", "--native", n, "--reference", r, "--json", report, *extra])
        data = None
        if os.path.exists(report):
            with open(report, encoding="utf-8") as f:
                data = json.load(f)
        return code, data, buf.getvalue()

    def assertResult(self, got, result, code=None):
        c, data, text = got
        self.assertIsNotNone(data, text)
        self.assertEqual(data["result"], result, text)
        self.assertEqual(c, 0 if result == "pass" else 1)
        self.assertEqual(text.strip().splitlines()[-1], "SERVICE PASS" if result == "pass" else f"SERVICE FAIL {result}")
        return data

    def assertReason(self, data, needle):
        self.assertTrue(any(needle in r for r in data["reasons"]), data["reasons"])

    def pair(self):
        return toy(*NATIVE), toy(*REFERENCE)


class Identity(Base):
    def test_bases_and_handles_differ_pass(self):
        n, r = self.pair()
        data = self.assertResult(self.compare(n, r), "pass")
        self.assertIsNone(data["first_divergence"])
        self.assertEqual(data["reasons"], [])
        self.assertEqual(data["checked"]["outputs"], 2)
        self.assertEqual(data["checked"]["defined_bytes"], 4)
        self.assertEqual(data["checked"]["sentinel_bytes"], 4)

    def test_pointer_offset_5_fails(self):
        n, r = self.pair()
        at(n, "main", 7)["args"][1] = ptr(NATIVE[0] + 5)
        data = self.assertResult(self.compare(n, r), "contract_divergence")
        f = data["first_divergence"]
        self.assertEqual((f["thread"], f["seq"], f["field"]), ("main", 7, "args"))
        self.assertEqual(f["args"][0]["arg"], 1)
        self.assertEqual(f["args"][0]["native"]["offset"], 5)
        self.assertEqual(f["args"][0]["reference"]["offset"], 4)

    def two_regions(self, base, second, alias):
        evs = toy(base, 5)[:5]
        evs += [enter("main", 6, "a1", "toy_mem", "alloc", [u32(16)]),
                ret("main", 7, "a1", ptr(base + 0x100),
                    creates=[{"what": "region", "kind": "heap", "raw": P(base + 0x100), "size": 16}]),
                enter("main", 8, "a2", "toy_mem", "copy", [ptr(base), ptr(alias), u32(4)]),
                ret("main", 9, "a2", i32(0)),
                ev("main", 10, "milestone", name="done")]
        return evs

    def test_alias_kept_passes(self):
        self.assertResult(self.compare(self.two_regions(0x2000, 0, 0x2000), self.two_regions(0x9000, 0, 0x9000)),
                          "pass")

    def test_broken_alias_fails(self):
        data = self.assertResult(self.compare(self.two_regions(0x2000, 0, 0x2100),
                                              self.two_regions(0x9000, 0, 0x9000)), "contract_divergence")
        f = data["first_divergence"]
        self.assertEqual((f["seq"], f["args"][0]["arg"]), (8, 1))
        self.assertNotEqual(f["args"][0]["native"]["region"], f["args"][0]["reference"]["region"])

    def reopen(self, h1, h2, use):
        evs = toy(0x2000, h1)[:5]
        evs += [enter("main", 6, "c", "toy_io", "close", [hnd(h1)]),
                ret("main", 7, "c", i32(0), retires=[{"what": "handle", "kind": "file", "raw": P(h1)}]),
                enter("main", 8, "o", "toy_io", "open", [u32(1)]),
                ret("main", 9, "o", hnd(h2), creates=[{"what": "handle", "kind": "file", "raw": P(h2)}]),
                enter("main", 10, "s", "toy_io", "stat", [hnd(use)]),
                ret("main", 11, "s", i32(0)),
                ev("main", 12, "milestone", name="done")]
        return evs

    def test_stale_generation_fails(self):
        # The reference reopens at the same raw value (generation 2) and uses it; the native run reopens at 9
        # but keeps using the closed 7.
        data = self.assertResult(self.compare(self.reopen(7, 9, 7), self.reopen(81, 81, 81)), "contract_divergence")
        f = data["first_divergence"]
        self.assertEqual((f["seq"], f["field"]), (10, "args"))
        self.assertIn("dangling", f["args"][0]["native"])
        self.assertEqual(f["args"][0]["reference"]["generation"], 2)

    def test_reused_raw_value_gets_new_generation(self):
        data = self.assertResult(self.compare(self.reopen(7, 9, 9), self.reopen(81, 81, 81)), "pass")
        self.assertIsNone(data["first_divergence"])

    def test_unknown_pointer_is_never_matched(self):
        n, r = self.pair()
        at(n, "main", 9)["args"][1] = ptr(0x5000)
        at(r, "main", 9)["args"][1] = ptr(0x6000)
        at(n, "main", 10)["outputs"] = []
        at(r, "main", 10)["outputs"] = []
        data = self.assertResult(self.compare(n, r), "inconclusive")
        self.assertReason(data, "unresolved ptr (unmapped)")

    def test_null_and_invalid_sentinels_stay_distinct(self):
        n, r = self.pair()
        at(n, "main", 13)["args"][0] = ptr(0)
        at(r, "main", 13)["args"][0] = ptr(0xFFFFFFFF)
        for e in (at(n, "main", 14), at(r, "main", 14)):
            e["retires"] = []
        data = self.assertResult(self.compare(n, r), "contract_divergence")
        f = data["first_divergence"]
        self.assertEqual(f["args"][0]["native"], {"type": "ptr", "null": True})
        self.assertEqual(f["args"][0]["reference"], {"type": "ptr", "invalid": True})

    def test_handle_used_on_another_thread_without_an_edge_is_unresolved(self):
        def run(base, h):
            evs = toy(base, h)[:5]
            evs += [ev("main", 6, "spawn", child="main/1"), ev("main", 7, "join", child="main/1"),
                    ev("main", 8, "milestone", name="done"),
                    enter("main/1", 1, "x", "toy_io", "stat", [hnd(h)]), ret("main/1", 2, "x", i32(0)),
                    ev("main/1", 3, "exit")]
            return evs
        self.assertResult(self.compare(run(0x2000, 7), run(0x9000, 81)), "pass")
        # The child uses a handle the parent creates after spawning it: no edge orders the two.
        def racy(base, h):
            evs = [ev("main", 1, "spawn", child="main/1")] + [dict(e, seq=e["seq"] + 1) for e in toy(base, h)[:5]]
            evs += [ev("main", 7, "join", child="main/1"), ev("main", 8, "milestone", name="done"),
                    enter("main/1", 1, "x", "toy_io", "stat", [hnd(h)]), ret("main/1", 2, "x", i32(0)),
                    ev("main/1", 3, "exit")]
            return evs
        data = self.assertResult(self.compare(racy(0x2000, 7), racy(0x9000, 81)), "inconclusive")
        self.assertReason(data, "unresolved handle")


class Bounds(Base):
    def test_changed_defined_byte_fails(self):
        n, r = self.pair()
        at(n, "main", 8)["outputs"][0]["after"] = "4143aaaa"
        data = self.assertResult(self.compare(n, r), "contract_divergence")
        f = data["first_divergence"]
        self.assertEqual((f["seq"], f["field"]), (8, "output 0 bytes"))
        self.assertEqual(f["bytes"], {"offset": 1, "native": "43", "reference": "42"})
        self.assertEqual(f["entered_at"], 7)

    def test_changed_sentinel_tail_fails(self):
        n, r = self.pair()
        at(n, "main", 8)["outputs"][0]["after"] = "4142aaab"
        data = self.assertResult(self.compare(n, r), "contract_divergence")
        f = data["first_divergence"]
        self.assertEqual((f["seq"], f["field"], f["offset"]), (8, "sentinel", 3))

    def test_return_5_fails(self):
        n, r = self.pair()
        at(n, "main", 8)["result"] = i32(5)
        f = self.assertResult(self.compare(n, r), "contract_divergence")["first_divergence"]
        self.assertEqual((f["field"], f["native"]["value"], f["reference"]["value"]), ("result", 5, 2))

    def test_write_past_the_buffer_fails(self):
        n, r = self.pair()
        at(n, "main", 8)["outputs"][0]["guard"]["after"] = "cd41"
        f = self.assertResult(self.compare(n, r), "contract_divergence")["first_divergence"]
        self.assertEqual((f["field"], f["offset"]), ("guard", 5))

    def test_stub_returning_success_without_effects_fails(self):
        n, r = self.pair()
        at(n, "main", 8)["outputs"][0]["after"] = "0000aaaa"
        f = self.assertResult(self.compare(n, r), "contract_divergence")["first_divergence"]
        self.assertEqual(f["field"], "output 0 bytes")

    def test_unchanged_defined_bytes_are_still_compared(self):
        # Neither run changes the buffer, so a comparison of changes alone would match.
        n, r = self.pair()
        at(n, "main", 8)["outputs"][0].update(before="0000aaaa", after="0000aaaa")
        at(r, "main", 8)["outputs"][0].update(before="4142aaaa", after="4142aaaa")
        f = self.assertResult(self.compare(n, r), "contract_divergence")["first_divergence"]
        self.assertEqual(f["bytes"]["offset"], 0)

    def test_unknown_size_is_inconclusive(self):
        n, r = self.pair()
        for e in (at(n, "main", 8), at(r, "main", 8)):
            e["outputs"] = [{"arg": 1, "capacity": None}]
        self.assertReason(self.assertResult(self.compare(n, r), "inconclusive"), "unbounded_output")

    def test_missing_terminator_is_inconclusive(self):
        n, r = self.pair()
        for e in (at(n, "main", 8), at(r, "main", 8)):
            e["result"] = i32(4)
            e["outputs"] = [out(1, 4, [[0, 4]], "00000000", "41424344", terminator="nul")]
        self.assertReason(self.assertResult(self.compare(n, r), "inconclusive"), "missing_terminator")

    def test_terminated_string_passes(self):
        n, r = self.pair()
        for e in (at(n, "main", 8), at(r, "main", 8)):
            e["outputs"] = [out(1, 4, [[0, 3]], "000000aa", "414200aa", terminator="nul")]
        self.assertResult(self.compare(n, r), "pass")

    def test_wrapped_length_is_inconclusive(self):
        def run(base, h):
            evs = toy(base, h)
            at(evs, "main", 3)["creates"][0]["size"] = 0x100
            at(evs, "main", 9)["args"][1] = ptr(base + 0xF0)
            at(evs, "main", 10)["outputs"][0] = out(1, 0x20, [[0, 2]], "00" * 0x20, "4344" + "00" * 0x1E)
            return evs
        data = self.assertResult(self.compare(run(0xFFFFFF00, 7), run(0xFFFFFF00, 81)), "inconclusive")
        self.assertReason(data, "wrapped_length")

    def test_size_arguments_that_overflow_are_inconclusive(self):
        n, r = self.pair()
        for e in (at(n, "main", 7), at(r, "main", 7)):
            e["args"] = e["args"][:2] + [u32(0x10000), u32(0x10000)]
        for e in (at(n, "main", 8), at(r, "main", 8)):
            e["outputs"][0]["size_from"] = [2, 3]
        self.assertReason(self.assertResult(self.compare(n, r), "inconclusive"), "wrapped_length")

    def test_sampled_prefix_is_inconclusive(self):
        n, r = self.pair()
        for e in (at(n, "main", 8), at(r, "main", 8)):
            e["outputs"][0].update(before="0000", after="4142", sampled=2)
        self.assertReason(self.assertResult(self.compare(n, r), "inconclusive"), "sampled_prefix")

    def test_sampled_capture_policy_is_inconclusive(self):
        n, r = self.pair()
        nh = header("run-n", "build-n", capture={"outputs": "sampled", "guards": True})
        rh = header("run-r", "build-r", capture={"outputs": "sampled", "guards": True})
        self.assertReason(self.assertResult(self.compare(n, r, nhead=nh, rhead=rh), "inconclusive"),
                          "sampled_prefix")

    def test_over_the_service_ceiling_is_inconclusive(self):
        n, r = self.pair()
        b = {"max_output_bytes": 4096, "services": {"toy_io.read": 2}}
        data = self.assertResult(self.compare(n, r, nhead=header("run-n", "build-n", bounds=b),
                                              rhead=header("run-r", "build-r", bounds=b)), "inconclusive")
        self.assertReason(data, "over_ceiling")

    def test_output_past_its_region_is_inconclusive(self):
        n, r = self.pair()
        at(n, "main", 9)["args"][1] = ptr(NATIVE[0] + 14)
        at(r, "main", 9)["args"][1] = ptr(REFERENCE[0] + 14)
        self.assertReason(self.assertResult(self.compare(n, r), "inconclusive"), "output_past_region")

    def test_pointer_fields_in_outputs_compare_by_identity(self):
        def run(base, h, off=0):
            evs = toy(base, h)
            at(evs, "main", 8)["result"] = i32(4)
            at(evs, "main", 8)["outputs"][0] = out(1, 4, [[0, 4]], "00000000", f"{base + off:08x}", pointers=[0])
            return evs
        self.assertResult(self.compare(run(*NATIVE), run(*REFERENCE)), "pass")
        f = self.assertResult(self.compare(run(*NATIVE, off=1), run(*REFERENCE)),
                              "contract_divergence")["first_divergence"]
        self.assertEqual(f["field"], "output 0 pointers")


class FirstDivergence(Base):
    def test_names_operation_7_the_previous_good_call_and_the_argument_delta(self):
        n, r = self.pair()
        at(n, "main", 7)["args"][2] = u32(8)
        at(n, "main", 8)["outputs"][0]["after"] = "4142ffaa"
        at(n, "main", 8)["outputs"][0]["defined"] = [[0, 3]]
        at(n, "main", 8)["result"] = i32(3)
        at(n, "main", 10)["result"] = i32(0)
        code, data, text = self.compare(n, r)
        self.assertResult((code, data, text), "contract_divergence")
        f = data["first_divergence"]
        self.assertEqual((f["thread"], f["seq"], f["operation"], f["entered_at"]), ("main", 7, "toy_io.read", 7))
        self.assertEqual(f["args"], [{"arg": 2, "native": u32(8), "reference": u32(4)}])
        self.assertEqual(f["previous_good"], {"thread": "main", "entered_at": 4, "completed_at": 5,
                                              "operation": "toy_io.open"})
        self.assertEqual(data["later_failures"], 2)
        lines = text.splitlines()
        first = next(i for i, l in enumerate(lines) if l.startswith("FIRST main:7 toy_io.read"))
        self.assertIn("after main:4 toy_io.open", lines[first + 1])
        self.assertLess(first, next(i for i, l in enumerate(lines) if l.startswith("LATER 2")))

    def test_shorter_native_stream_fails(self):
        n, r = self.pair()
        nh = header("run-n", "build-n", expect={"terminal": "exit", "milestone": None})
        rh = header("run-r", "build-r", expect={"terminal": "exit", "milestone": None})
        f = self.assertResult(self.compare(n[:10], r, nhead=nh, rhead=rh), "contract_divergence")["first_divergence"]
        self.assertEqual((f["field"], f["seq"], f["reference"]["operation"]), ("missing_event", 11, "toy_io.close"))

    def test_extra_native_event_fails(self):
        n, r = self.pair()
        n.append(ev("main", 16, "milestone", name="extra"))
        f = self.assertResult(self.compare(n, r), "contract_divergence")["first_divergence"]
        self.assertEqual((f["field"], f["seq"]), ("extra_event", 16))


def threads(order="12", edges=(1, 2)):
    """main spawns two workers that each call the service once, then joins both; the file order of the two
    workers' events is chosen by order."""
    main = [ev("main", 1, "spawn", child="main/1"), ev("main", 2, "spawn", child="main/2"),
            ev("main", 3, "join", child="main/1"), ev("main", 4, "join", child="main/2"),
            ev("main", 5, "milestone", name="done")]
    w = {k: [enter(f"main/{k}", 1, f"p{k}", "toy_x", "ping", [u32(k)]), ret(f"main/{k}", 2, f"p{k}", i32(0)),
             ev(f"main/{k}", 3, "exit")] for k in (1, 2)}
    a, b = w[int(order[0])], w[int(order[1])]
    return main[:2] + [a[0], b[0], b[1], a[1], a[2], b[2]] + main[2:]


COND = {"handles": [{"id": "cond:ready", "kind": "cond", "raw": "0x00000040"}]}


def notify(edge=1, reverse=False, cond=0x40):
    obj = hnd(cond, "cond")
    signal, wait = ("main/1", "main") if reverse else ("main", "main/1")
    evs = [ev("main", 1, "spawn", child="main/1"), ev(signal, 2 if signal == "main" else 1, "signal", object=obj,
                                                    edge=edge),
           ev(wait, 2 if wait == "main" else 1, "wait", object=obj, edge=edge),
           ev("main", 3, "join", child="main/1"), ev("main", 4, "milestone", name="done"),
           ev("main/1", 2, "exit")]
    return evs


class Threads(Base):
    def test_independent_threads_swapping_order_pass(self):
        data = self.assertResult(self.compare(threads("12"), threads("21")), "pass")
        self.assertEqual(sorted(data["threads"]), ["main", "main/1", "main/2"])

    def test_notify_wait_with_other_edge_ids_and_file_order_passes(self):
        n, r = notify(edge=5), notify(edge=1, cond=0x90)
        n.reverse()
        n.insert(0, n.pop())
        self.assertResult(self.compare(n, r, nhead=header("run-n", "build-n", **COND),
                                       rhead=header("run-r", "build-r", handles=[{"id": "cond:ready", "kind": "cond",
                                                                                  "raw": "0x00000090"}])), "pass")

    def test_reversed_notify_wait_fails(self):
        f = self.assertResult(self.compare(notify(reverse=True), notify(), nhead=header("run-n", "build-n", **COND),
                                           rhead=header("run-r", "build-r", **COND)),
                              "contract_divergence")["first_divergence"]
        self.assertEqual((f["field"], f["native"], f["reference"]), ("event", "wait", "signal"))

    def test_dropped_last_event_fails(self):
        n = threads()
        m = manifest(n, "run-n")
        n = [e for e in n if not (e["thread"] == "main/2" and e["seq"] == 3)]

        def keep(mf):
            mf["threads"]["main/2"] = m["threads"]["main/2"]
        data = self.assertResult(self.compare(n, threads(), nedit=keep), "inconclusive")
        self.assertReason(data, "thread main/2: 2 events received, the producer counted 3")

    def test_omitted_child_stream_fails(self):
        n = [e for e in threads() if e["thread"] != "main/2"]
        data = self.assertResult(self.compare(n, threads()), "inconclusive")
        self.assertReason(data, "spawned thread main/2 has no stream")

    def test_duplicated_sequence_fails(self):
        n = threads()
        n.insert(4, ev("main/2", 2, "return", call="p2", result=i32(0)))
        data = self.assertResult(self.compare(n, threads()), "inconclusive")
        self.assertReason(data, "thread main/2: seq 2 appears twice")

    def test_one_drop_fails(self):
        def drop(m):
            m["threads"]["main/1"]["drops"] = 1
        data = self.assertResult(self.compare(threads(), threads(), nedit=drop), "inconclusive")
        self.assertReason(data, "the producer dropped 1 event(s)")

    def test_missing_manifest_is_incomplete(self):
        data = self.assertResult(self.compare(threads(), threads(), nfooter=False), "inconclusive")
        self.assertReason(data, "incomplete: no manifest")

    def test_digest_mismatch_fails(self):
        def flip(m):
            d = m["threads"]["main"]["digest"]
            m["threads"]["main"]["digest"] = ("0" if d[0] != "0" else "1") + d[1:]
        self.assertReason(self.assertResult(self.compare(threads(), threads(), nedit=flip), "inconclusive"),
                          "digest")

    def test_gap_in_sequence_fails(self):
        n = [e for e in threads() if not (e["thread"] == "main/1" and e["seq"] == 2)]
        self.assertReason(self.assertResult(self.compare(n, threads()), "inconclusive"), "seq 2 is missing")

    def test_misnamed_child_fails(self):
        n = [dict(e, child="main/3") if e.get("child") == "main/2" else e for e in threads()]
        self.assertReason(self.assertResult(self.compare(n, threads()), "inconclusive"), "spawn names main/3")

    def locks(self, first):
        m = hnd(0x50, "mutex")
        second = "main/2" if first == "main/1" else "main/1"
        evs = [ev("main", 1, "spawn", child="main/1"), ev("main", 2, "spawn", child="main/2"),
               ev("main", 3, "join", child="main/1"), ev("main", 4, "join", child="main/2"),
               ev("main", 5, "milestone", name="done")]
        evs += [ev(first, 1, "lock", object=m, order=1), ev(first, 2, "unlock", object=m, order=1),
                ev(first, 3, "exit"),
                ev(second, 1, "lock", object=m, order=2), ev(second, 2, "unlock", object=m, order=2),
                ev(second, 3, "exit")]
        return evs

    def test_lock_order_difference_fails(self):
        mx = {"handles": [{"id": "mutex:state", "kind": "mutex", "raw": "0x00000050"}]}
        nh, rh = header("run-n", "build-n", **mx), header("run-r", "build-r", **mx)
        self.assertResult(self.compare(self.locks("main/1"), self.locks("main/1"), nhead=nh, rhead=rh), "pass")
        f = self.assertResult(self.compare(self.locks("main/2"), self.locks("main/1"), nhead=nh, rhead=rh),
                              "contract_divergence")["first_divergence"]
        self.assertEqual(f["field"], "after")

    def test_synchronisation_cycle_is_inconclusive(self):
        c = hnd(0x40, "cond")
        n = [ev("main", 1, "spawn", child="main/1"), ev("main", 2, "wait", object=c, edge=1),
             ev("main", 3, "signal", object=c, edge=2), ev("main", 4, "join", child="main/1"),
             ev("main", 5, "milestone", name="done"),
             ev("main/1", 1, "wait", object=c, edge=2), ev("main/1", 2, "signal", object=c, edge=1),
             ev("main/1", 3, "exit")]
        data = self.assertResult(self.compare(n, n, nhead=header("run-n", "build-n", **COND),
                                              rhead=header("run-r", "build-r", **COND)), "inconclusive")
        self.assertReason(data, "cycle")


class Diagnosis(Base):
    def status(self, registry_rows, syscalls=True, fatal=None, used=(402,)):
        reg = {"schema": "loom.import-registry/1", "title": "demo", "imports": registry_rows,
               "syscalls": [{"number": 402, "name": "sys_read", "status": "native"}]}
        imports = {"schema": "loom.elf-imports/1", "modules": [{"name": "toyLib", "num_func": 2, "num_var": 0,
                                                                "num_tlsvar": 0}],
                   "imports": [{"module": "toyLib", "nid": "0x11111111"}, {"module": "toyLib", "nid": "0x22222222"}]}
        argv = ["--registry", self.write("registry.json", [reg]), "--imports", self.write("elf.json", [imports]),
                "--json", os.path.join(self.dir, "status.json"), "--quiet"]
        if syscalls:
            argv += ["--syscalls", self.write("used.json", [{"schema": "loom.syscalls-used/1",
                                                              "syscalls": list(used)}])]
        if fatal:
            argv += ["--fatal", self.write("fatal.txt", [fatal])]
        with contextlib.redirect_stdout(io.StringIO()):
            import_status.main(argv)
        return os.path.join(self.dir, "status.json")

    COMPLETE = [{"nid": "0x11111111", "module": "toyLib", "name": "toy_open", "status": "native"},
                {"nid": "0x22222222", "module": "toyLib", "name": "toy_stat", "status": "reviewed-stub"}]

    def test_static_gap(self):
        st = self.status(self.COMPLETE[:1])
        data = self.assertResult(self.compare(*self.pair(), "--static", st, "--static-build", "build-n"),
                                 "static_gap")
        self.assertEqual(data["static"]["gaps"], [{"what": "import", "module": "toyLib", "id": "0x22222222"}])
        self.assertEqual(data["static"]["syscall_coverage"], "known")

    def blocked(self, **kw):
        n, r = self.pair()
        n = n[:7] + [ev("main", 8, "missing_service", call="c3", **kw)]
        return n, r

    def test_observed_blocker_missing_service_at_7(self):
        n, r = self.blocked(nid="0x22222222")
        at(n, "main", 7)["nid"] = "0x22222222"
        at(r, "main", 7)["nid"] = "0x22222222"
        st = self.status(self.COMPLETE[:1])
        code, data, text = self.compare(n, r, "--static", st, "--static-build", "build-n",
                                        nterm="missing_service")
        data = self.assertResult((code, data, text), "observed_blocker")
        b = data["blocker"]
        self.assertEqual((b["operation"], b["entered_at"], b["seq"], b["milestone"], b["nid"]),
                         ("toy_io.read", 7, 8, "files_ready", "0x22222222"))
        self.assertEqual(b["static_row"]["status"], "missing")
        self.assertEqual(data["first_divergence"]["previous_good"]["operation"], "toy_io.open")
        self.assertIn("BLOCKER missing_service toy_io.read at main:8", text)

    def test_observed_blocker_unimplemented_syscall(self):
        n, r = self.blocked(syscall=988)
        st = self.status(self.COMPLETE, used=(402, 988))
        data = self.assertResult(self.compare(n, r, "--static", st, "--static-build", "build-n",
                                              nterm="missing_service"), "observed_blocker")
        self.assertEqual(data["blocker"]["static_row"], {"what": "syscall", "module": "lv2", "id": "988",
                                                         "name": None, "status": "missing"})

    def test_contract_divergence_of_a_reviewed_handler(self):
        n, r = self.pair()
        at(n, "main", 10)["outputs"][0]["after"] = "4345aaaa"
        st = self.status(self.COMPLETE)
        data = self.assertResult(self.compare(n, r, "--static", st, "--static-build", "build-n"),
                                 "contract_divergence")
        self.assertEqual(data["first_divergence"]["bytes"], {"offset": 1, "native": "45", "reference": "44"})

    def test_stall(self):
        n, r = self.pair()
        data = self.assertResult(self.compare(n[:7], r, nterm="stall"), "stall")
        self.assertEqual(data["stall"]["outstanding"], [{"thread": "main", "entered_at": 7,
                                                         "operation": "toy_io.read"}])
        self.assertEqual(data["stall"]["last_milestone"], {"main": "files_ready"})

    def test_stall_with_a_divergence_is_a_divergence(self):
        n, r = self.pair()
        at(n, "main", 5)["result"] = hnd(8)
        self.assertResult(self.compare(n[:7], r, nterm="stall"), "contract_divergence")

    def test_open_call_without_a_stall_is_inconclusive(self):
        n, r = self.pair()
        self.assertReason(self.assertResult(self.compare(n[:7], r), "inconclusive"), "never completes")

    def test_build_mismatch_is_inconclusive(self):
        st = self.status(self.COMPLETE)
        data = self.assertResult(self.compare(*self.pair(), "--static", st, "--static-build", "build-old"),
                                 "inconclusive")
        self.assertReason(data, "the static report is for build build-old")

    def test_changed_run_id_is_inconclusive(self):
        def other(m):
            m["run"] = "run-old"
        data = self.assertResult(self.compare(*self.pair(), nedit=other), "inconclusive")
        self.assertReason(data, "the manifest is from run run-old")

    def test_fatal_from_another_run_is_inconclusive(self):
        st = self.status(self.COMPLETE, fatal="fatal import-unresolved: NID 0x22222222 lr=0x11111111")
        for extra in ([], ["--static-run", "run-old"]):
            data = self.assertResult(self.compare(*self.pair(), "--static", st, "--static-build", "build-n", *extra),
                                     "inconclusive")
            self.assertReason(data, "carries a fatal from run")
        self.assertResult(self.compare(*self.pair(), "--static", st, "--static-build", "build-n",
                                       "--static-run", "run-n"), "pass")

    def test_unknown_syscall_coverage_is_not_a_pass(self):
        st = self.status(self.COMPLETE, syscalls=False)
        data = self.assertResult(self.compare(*self.pair(), "--static", st, "--static-build", "build-n"),
                                 "inconclusive")
        self.assertEqual(data["static"]["syscall_coverage"], "unknown")
        self.assertReason(data, "syscall coverage")

    def test_pass_with_complete_static_evidence(self):
        st = self.status(self.COMPLETE)
        self.assertResult(self.compare(*self.pair(), "--static", st, "--static-build", "build-n"), "pass")

    def test_reference_that_misses_its_ending_is_inconclusive(self):
        n, r = self.pair()
        self.assertReason(self.assertResult(self.compare(n, r[:-1]), "inconclusive"),
                          "did not reach its expected ending")

    def test_headers_that_differ_are_inconclusive(self):
        self.assertReason(self.assertResult(self.compare(*self.pair(), nhead=header("run-n", "build-n", seed="0x2b")),
                                            "inconclusive"), "the headers differ in seed")

    def test_terminal_status_without_its_event_is_inconclusive(self):
        self.assertReason(self.assertResult(self.compare(*self.pair(), nterm="missing_service"), "inconclusive"),
                          "inconsistent status")


class Refused(Base):
    def run_invalid(self, records):
        path = self.write("bad.jsonl", records)
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = service_trace.main(["compare", "--native", path, "--reference", self.trace(*self.args())])
        self.assertEqual(code, 2, err.getvalue())
        return err.getvalue()

    def args(self):
        return toy(*REFERENCE), "run-r", "build-r"

    def good(self):
        evs = toy(*NATIVE)
        return [header("run-n", "build-n")] + evs + [manifest(evs, "run-n")]

    def test_unknown_field(self):
        recs = self.good()
        recs[3]["extra"] = 1
        self.assertIn("unknown field extra", self.run_invalid(recs))

    def test_unknown_event_type(self):
        recs = self.good()
        recs[3]["type"] = "teleport"
        self.assertIn("unknown record type", self.run_invalid(recs))

    def test_unknown_schema(self):
        recs = self.good()
        recs[0]["schema"] = "loom.service/2"
        self.assertIn("schema", self.run_invalid(recs))

    def test_raw_values_are_fixed_width(self):
        recs = self.good()
        recs[3]["result"] = {"type": "ptr", "raw": "0x2000"}
        self.assertIn("8 hex digits", self.run_invalid(recs))

    def test_duplicate_key(self):
        recs = self.good()
        recs[1] = '{"type": "milestone", "thread": "main", "seq": 1, "name": "a", "name": "b"}'
        self.assertIn("given twice", self.run_invalid(recs))

    def test_not_json(self):
        recs = self.good()
        recs[2] = "{not json"
        self.assertIn("not JSON", self.run_invalid(recs))

    def test_nan_is_refused(self):
        recs = self.good()
        recs[2] = json.dumps(recs[2]).replace('"value": 16', '"value": NaN')
        self.assertIn("NaN", self.run_invalid(recs))

    def test_header_first(self):
        recs = self.good()
        recs[0], recs[1] = recs[1], recs[0]
        self.assertIn("header", self.run_invalid(recs))

    def test_output_length_must_match_capacity(self):
        recs = self.good()
        recs[8]["outputs"][0]["after"] = "4142"
        self.assertIn("not 4", self.run_invalid(recs))

    def test_output_needs_a_guard_when_declared(self):
        recs = self.good()
        del recs[8]["outputs"][0]["guard"]
        self.assertIn("guard", self.run_invalid(recs))

    def test_output_arg_must_be_a_pointer(self):
        recs = self.good()
        recs[8]["outputs"][0]["arg"] = 2
        self.assertIn("not a pointer argument", self.run_invalid(recs))

    def test_changes_must_match(self):
        recs = self.good()
        recs[8]["outputs"][0]["changes"] = [{"offset": 0, "bytes": "41"}]
        self.assertIn("changes do not match", self.run_invalid(recs))
        recs[8]["outputs"][0]["changes"] = [{"offset": 0, "bytes": "4142"}]
        recs[-1] = manifest(recs[1:-1], "run-n")
        path = self.write("good.jsonl", recs)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(service_trace.main(["check", path]), 0)

    def test_main_has_no_exit(self):
        recs = self.good()
        recs[-1:-1] = [ev("main", 16, "exit")]
        self.assertIn("main has no exit", self.run_invalid(recs))

    def test_static_needs_its_build(self):
        n = self.trace(*self.args())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            code = service_trace.main(["compare", "--native", n, "--reference", n, "--static", n])
        self.assertEqual(code, 2)
        self.assertIn("--static-build", err.getvalue())

    def test_static_must_be_an_import_status(self):
        n = self.trace(*self.args())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            code = service_trace.main(["compare", "--native", n, "--reference", n, "--static", n,
                                       "--static-build", "b"])
        self.assertEqual(code, 2)


class Output(Base):
    def test_report_is_stable_sorted_and_has_no_paths(self):
        n, r = self.pair()
        at(n, "main", 7)["args"][2] = u32(8)
        first = self.compare(n, r)
        with open(os.path.join(self.dir, f"report{self.n}.json"), encoding="utf-8") as f:
            text1 = f.read()
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        self.dir = other.name
        self.compare(n, r)
        with open(os.path.join(self.dir, f"report{self.n}.json"), encoding="utf-8") as f:
            text2 = f.read()
        self.assertEqual(text1, text2)
        self.assertNotIn(self.tmp.name, text1)
        self.assertNotIn(other.name, text1)
        self.assertEqual(text1, json.dumps(json.loads(text1), indent=1, sort_keys=True) + "\n")
        self.assertEqual(first[1]["schema"], "loom.service-report/1")
        for raw in ("0x00002000", "0x00009000", "8192", "36864"):
            self.assertNotIn(raw, text1)

    def test_command_line_in_isolated_mode(self):
        n, r = self.pair()
        a = self.trace(n, "run-n", "build-n")
        b = self.trace(r, "run-r", "build-r")
        tool = os.path.join(HERE, "service_trace.py")
        p = subprocess.run([sys.executable, "-I", "-B", tool, "compare", "--native", a, "--reference", b],
                           capture_output=True, text=True, check=False)
        self.assertEqual((p.returncode, p.stdout.splitlines()[-1]), (0, "SERVICE PASS"), p.stderr)
        p = subprocess.run([sys.executable, "-I", "-B", tool, "check", a], capture_output=True, text=True,
                           check=False)
        self.assertEqual((p.returncode, p.stdout.splitlines()[-1]), (0, "TRACE OK"), p.stderr)
        p = subprocess.run([sys.executable, "-I", "-B", tool, "compare", "--native", a, "--reference", tool],
                           capture_output=True, text=True, check=False)
        self.assertEqual(p.returncode, 2)

    def test_check_reports_an_incomplete_trace(self):
        path = self.trace(toy(*NATIVE), "run-n", "build-n", footer=False)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(service_trace.main(["check", path]), 1)
        self.assertEqual(buf.getvalue().splitlines()[-1], "TRACE INCOMPLETE")

    def test_fixtures_are_not_mutated_between_runs(self):
        n, r = self.pair()
        keep = copy.deepcopy(n)
        self.compare(n, r)
        self.assertEqual(n, keep)


if __name__ == "__main__":
    unittest.main()
