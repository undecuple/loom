#!/usr/bin/env bash
# The NID dispatch table and the service registry (hle/pk_hle_registry.*) on synthetic modules and services: the
# units, the same units under AddressSanitizer and UBSan and under ThreadSanitizer, lift/imports/import_status.py over
# the listing and the fatal line the units wrote, and planted faults in a copy of the registry, each of which must
# make the named tests FAIL. Then the guest access and display services and module needs (test_guest.cpp) the same
# way: units, ASan and UBSan, TSan (calls racing the freeze), each header compiled alone as C++ and as C,
# import_status, the guest classes linked beside another library's classes of the same names in namespace pk
# (test_guest_ns*.cpp, at -O0), and planted faults in a copy of the hle folder.
# Prints "HLE PASS checks=N" or "HLE FAIL ..."; exit 0 only on PASS.
#   addons/port_kit/native/test/hle/run_test.sh        (CXX defaults to clang++)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NATIVE="$(cd "$HERE/../.." && pwd)"
REPO="$(cd "$NATIVE/../../.." && pwd)"
CXX="${CXX:-clang++}"
BUILD="$(mktemp -d "${TMPDIR:-/tmp}/hle-build.XXXXXX")" || exit 1
trap 'rm -rf "$BUILD"' EXIT
FLAGS=(-std=c++17 -O2 -Wall -Wextra -Werror -pthread -I "$NATIVE/hle")
REGISTRY="$NATIVE/hle/pk_hle_registry.cpp"
fails=0; checks=0
pass() { checks=$((checks + 1)); echo "PASS $*"; }
fail() { checks=$((checks + 1)); fails=$((fails + 1)); echo "FAIL $*"; }
build() { # name registry-source extra-flags...
    local name="$1" src="$2"; shift 2
    "$CXX" "${FLAGS[@]}" "$@" "$src" "$HERE/test_hle.cpp" -o "$BUILD/$name" 2> "$BUILD/$name.log" || { cat "$BUILD/$name.log"; echo "HLE FAIL build $name"; exit 1; }
}
# Every program run goes through `limited NAME CMD...`: a run over LIMIT seconds is stopped and named in a failure of
# its own at the end, so a hang can neither block the check nor pass for a planted fault that was detected.
LIMIT="${TEST_LIMIT:-300}"
limited() {
    local name="$1"; shift
    timeout -k 5 "$LIMIT" "$@"; local rc=$?
    case $rc in 124|137) echo "$name" >> "$BUILD/over_limit";; esac
    return $rc
}
no_hangs() { if [ -s "$BUILD/over_limit" ]; then fail "time limit: over $LIMIT s: $(tr '\n' ' ' < "$BUILD/over_limit")"; fi; }
build units "$REGISTRY"
build asan "$REGISTRY" -g -fsanitize=address,undefined -fno-sanitize-recover=all
build tsan "$REGISTRY" -g -fsanitize=thread
mkdir "$BUILD/out"
if limited units "$BUILD/units" "$BUILD/out" > "$BUILD/units.log"; then pass "units: $(tail -1 "$BUILD/units.log")"; else grep '^FAIL' "$BUILD/units.log"; fail "units"; fi
if limited asan "$BUILD/asan" > "$BUILD/asan.log" 2>&1; then pass "ASan+UBSan: $(tail -1 "$BUILD/asan.log")"; else tail -20 "$BUILD/asan.log"; fail "ASan+UBSan"; fi
if TSAN_OPTIONS=halt_on_error=1 limited tsan "$BUILD/tsan" > "$BUILD/tsan.log" 2>&1; then pass "TSan: $(tail -1 "$BUILD/tsan.log")"; else tail -20 "$BUILD/tsan.log"; fail "TSan"; fi

# The listing is import_status.py's --registry input. Executables' import lists, made up to match the synthetic rows.
cat > "$BUILD/elf_complete.json" <<'JSON'
{"schema": "loom.elf-imports/1", "modules": [{"name": "ok"}],
 "imports": [{"module": "ok", "nid": "0x00000001"}, {"module": "ok", "nid": "0x00000005"}]}
JSON
cat > "$BUILD/elf_full.json" <<'JSON'
{"schema": "loom.elf-imports/1", "modules": [{"name": "demo"}],
 "imports": [{"module": "demo", "nid": "0x00000001"}, {"module": "demo", "nid": "0x00000003"},
             {"module": "demo", "nid": "0x00000004"}, {"module": "demo", "nid": "0x00000005"},
             {"module": "demo", "nid": "0x00000009"}, {"module": "other", "nid": "0x00000010"}]}
JSON
status() { limited import_status python3 -B "$REPO/lift/imports/import_status.py" "$@"; }
if out="$(status --registry "$BUILD/out/registry_complete.json" --imports "$BUILD/elf_complete.json")" &&
   grep -q '^IMPORTS demo modules=1 imports=2 native=1 reviewed_stub=1 missing=0' <<< "$out" && tail -1 <<< "$out" | grep -qx 'IMPORTS PASS'; then
    pass "import_status reads a complete listing: $(grep '^IMPORTS demo' <<< "$out")"
else echo "$out"; fail "import_status: complete listing"; fi
out="$(status --registry "$BUILD/out/registry_full.json" --imports "$BUILD/elf_full.json" --fatal "$BUILD/out/fatal_no_row.txt" --json "$BUILD/status.json")"; rc=$?
if [ $rc -eq 1 ] && grep -q "^PROBLEM registry: 0x00000003 demo.Open: status 'service-missing'" <<< "$out" &&
   grep -q '^PROBLEM demo 0x00000009: missing' <<< "$out" &&
   grep -q "^FIRST FATAL import-unresolved: \[demo\] FATAL import-unresolved on guest thread 'main': NID 0x00000009 has no row" <<< "$out" &&
   python3 -c 'import json, sys; f = json.load(open(sys.argv[1]))["fatal"]; sys.exit(f["nids"] != [9])' "$BUILD/status.json"; then
    pass "import_status fails a listing with gaps and reads the fatal line (exit $rc)"
else echo "$out"; fail "import_status: listing with gaps (exit $rc)"; fi

# Each kind of miss: import_status must read the NID from the fatal line the units wrote, and mark that row alone.
for kind in no_row:0x00000009 no_handler:0x00000004 service_missing:0x00000003 service_unimplemented:0x00000010; do
    name="${kind%%:*}" nid="${kind#*:}"
    out="$(status --registry "$BUILD/out/registry_full.json" --imports "$BUILD/elf_full.json" --fatal "$BUILD/out/fatal_$name.txt" --json "$BUILD/status_$name.json")"
    if python3 - "$BUILD/status_$name.json" "$nid" <<'PY'
import json, sys
status = json.load(open(sys.argv[1]))
fatal, nid = status["fatal"], int(sys.argv[2], 16)
marked = [r["id"] for r in status["rows"] if r["in_fatal"]]
sys.exit(not (fatal and fatal["kind"] == "import-unresolved" and fatal["unparsed"] is None and fatal["nids"] == [nid]
              and marked == [f"0x{nid:08X}"]))
PY
    then pass "import_status parses the $name fatal line: $(grep '^FIRST FATAL' <<< "$out" | head -1 | sed 's/.*: //')"
    else grep '^FIRST FATAL' <<< "$out"; fail "import_status: the $name fatal line"; fi
done

# Planted faults, each in a copy of the registry: the named tests must fail.
plant() { # name sed-expression test...
    local name="$1" expr="$2"; shift 2
    sed -e "$expr" "$REGISTRY" > "$BUILD/plant_$name.cpp"
    if cmp -s "$REGISTRY" "$BUILD/plant_$name.cpp"; then fail "plant $name: the expression changed nothing"; return; fi
    build "plant_$name" "$BUILD/plant_$name.cpp"
    mkdir "$BUILD/out_$name"
    if limited "plant_$name" "$BUILD/plant_$name" "$BUILD/out_$name" > "$BUILD/plant_$name.log"; then fail "plant $name not detected"; return; fi
    local t missed=""
    for t in "$@"; do grep -q "^FAIL $t: " "$BUILD/plant_$name.log" || missed+=" $t"; done
    if [ -z "$missed" ]; then pass "plant $name detected by $*: $(grep -c '^FAIL' "$BUILD/plant_$name.log") failing checks"
    else fail "plant $name: no failure in$missed"; fi
}
plant duplicates_allowed 's/std::string dup = duplicate_of(s, m);/std::string dup = duplicate_of(s, m); dup.clear();/' \
    duplicate_refused_same_module duplicate_refused_across_modules
plant abi_unchecked 's/return abi == PK_HLE_ABI_VERSION;/(void)abi; return true;/' abi_mismatch_refused
plant unknown_nid_ok 's/if (!r) return note_miss(s, PK_HLE_UNKNOWN_NID, PK_HLE_MISS_NO_ROW, nid, nullptr, nullptr, out);/if (!r) return PK_HLE_OK;/' \
    unknown_nid_typed_error
plant missing_service_runs 's/if (!r.service) return PK_HLE_MISS_SERVICE_MISSING;/if (!r.service) return 0;/' \
    unimplemented_names_service listing_stable
plant call_ex_global_miss 's/    if (out) \*out = mine;/    if (out) pk_hle_first_miss(out);/' \
    call_ex_own_miss call_ex_threads
plant late_refusal_lost 's/    if (s.first_err != PK_HLE_OK) { \/\/ before the freeze/    if (!s.frozen.load(std::memory_order_relaxed) \&\& s.first_err != PK_HLE_OK) { \/\/ before the freeze/' \
    registration_after_freeze_refused
plant lookup_untyped 's/    return why ? PK_HLE_UNIMPLEMENTED : PK_HLE_OK;/    return PK_HLE_OK;/' \
    lookup_typed
plant registration_order 's/s.rows.insert(s.rows.begin() + (std::ptrdiff_t)lower_bound_nid(s.rows, r.nid), r);/s.rows.push_back(r);/' \
    listing_stable
plant old_listing_removed_first 's/    const bool written = std::fwrite/    std::remove(path);\n    const bool written = std::fwrite/' \
    listing_write_keeps_old
plant close_error_ignored 's/const bool closed = std::fclose(f) == 0;/const bool closed = (std::fclose(f), true);/' \
    listing_write_keeps_old read_limit

# port.guest, gcm.display and module needs (test_guest.cpp) on a fake port and a sample generic module. Builds take
# the headers from one folder, so a planted copy of the folder replaces them all.
GFLAGS=(-std=c++17 -O2 -Wall -Wextra -Werror -pthread)
gbuild() { # name hle-folder extra-flags...
    local name="$1" dir="$2"; shift 2
    "$CXX" "${GFLAGS[@]}" -I "$dir" "$@" "$dir/pk_hle_registry.cpp" "$HERE/test_guest.cpp" -o "$BUILD/$name" 2> "$BUILD/$name.log" || { cat "$BUILD/$name.log"; echo "HLE FAIL build $name"; exit 1; }
}
# Each hle header first in an otherwise empty file, as C++ and as C (every one has a C part): a header that leans on
# an include made before it (the units include <cstdint> first) fails here.
CC="${CC:-clang}"
mkdir "$BUILD/alone"
for h in pk_hle.h pk_hle_registry.h pk_guest.h pk_gcm_display.h; do
    printf '#include "%s"\n' "$h" > "$BUILD/alone/${h%.h}.cpp"
    cp "$BUILD/alone/${h%.h}.cpp" "$BUILD/alone/${h%.h}.c"
    if "$CXX" -std=c++17 -Wall -Wextra -Werror -I "$NATIVE/hle" -c "$BUILD/alone/${h%.h}.cpp" -o "$BUILD/alone/${h%.h}.cpp.o" 2> "$BUILD/alone/${h%.h}.cpp.log"
    then pass "header $h alone as C++"; else head -5 "$BUILD/alone/${h%.h}.cpp.log"; fail "header $h alone as C++"; fi
    if "$CC" -std=c11 -Wall -Wextra -Werror -I "$NATIVE/hle" -c "$BUILD/alone/${h%.h}.c" -o "$BUILD/alone/${h%.h}.c.o" 2> "$BUILD/alone/${h%.h}.c.log"
    then pass "header $h alone as C"; else head -5 "$BUILD/alone/${h%.h}.c.log"; fail "header $h alone as C"; fi
done

gbuild guest "$NATIVE/hle"
gbuild guest_asan "$NATIVE/hle" -g -fsanitize=address,undefined -fno-sanitize-recover=all
gbuild guest_tsan "$NATIVE/hle" -g -fsanitize=thread
mkdir "$BUILD/gout"
if limited guest "$BUILD/guest" "$BUILD/gout" > "$BUILD/guest.log"; then pass "guest units: $(tail -1 "$BUILD/guest.log")"; else grep '^FAIL' "$BUILD/guest.log"; fail "guest units"; fi
if limited guest_asan "$BUILD/guest_asan" > "$BUILD/guest_asan.log" 2>&1; then pass "guest ASan+UBSan: $(tail -1 "$BUILD/guest_asan.log")"; else tail -20 "$BUILD/guest_asan.log"; fail "guest ASan+UBSan"; fi
if TSAN_OPTIONS=halt_on_error=1 limited guest_tsan "$BUILD/guest_tsan" > "$BUILD/guest_tsan.log" 2>&1; then pass "guest TSan: $(tail -1 "$BUILD/guest_tsan.log")"; else tail -20 "$BUILD/guest_tsan.log"; fail "guest TSan"; fi
# The other library's file goes first on the link line, so where a mangled name clashes the linker keeps its copy.
# -O0, so no call is inlined. A hardened toolchain adds -D_FORTIFY_SOURCE after these flags, and glibc warns that it
# needs -O (fortify is then off): -Wno-error=#warnings still prints that warning, and any other, but doesn't fail.
nsbuild() { # name hle-folder
    local name="$1" dir="$2"
    "$CXX" -std=c++17 -O0 -Wno-error=#warnings -Wall -Wextra -Werror -I "$dir" "$HERE/test_guest_ns_other.cpp" "$HERE/test_guest_ns.cpp" -o "$BUILD/$name" 2> "$BUILD/$name.log" || { cat "$BUILD/$name.log"; echo "HLE FAIL build $name"; exit 1; }
}
nsbuild guest_ns "$NATIVE/hle"
if limited guest_ns "$BUILD/guest_ns" > "$BUILD/guest_ns.log"; then pass "guest namespace: $(tail -1 "$BUILD/guest_ns.log")"; else grep '^FAIL' "$BUILD/guest_ns.log"; fail "guest namespace"; fi
cat > "$BUILD/elf_sample.json" <<'JSON'
{"schema": "loom.elf-imports/1", "modules": [{"name": "sample"}],
 "imports": [{"module": "sample", "nid": "0x5A000001"}, {"module": "sample", "nid": "0x5A000003"}]}
JSON
out="$(status --registry "$BUILD/gout/guest_registry_complete.json" --imports "$BUILD/elf_sample.json")"
if tail -1 <<< "$out" | grep -qx 'IMPORTS PASS'; then pass "import_status: the sample module with both services passes"
else echo "$out"; fail "import_status: the sample module with both services"; fi
out="$(status --registry "$BUILD/gout/guest_registry_missing.json" --imports "$BUILD/elf_sample.json" --fatal "$BUILD/gout/guest_fatal_missing.txt" --json "$BUILD/status_guest.json")"; rc=$?
if [ $rc -eq 1 ] && grep -q "^PROBLEM registry: 0x5A000001 sample.SetSource: status 'service-missing'" <<< "$out" &&
   python3 - "$BUILD/status_guest.json" <<'PY'
import json, sys
fatal = json.load(open(sys.argv[1]))["fatal"]
sys.exit(not (fatal and fatal["kind"] == "import-unresolved" and fatal["nids"] == [0x5A000001]))
PY
then pass "import_status: a missing port.guest marks the module's rows and parses the fatal line (exit $rc)"
else echo "$out"; fail "import_status: a missing port.guest (exit $rc)"; fi

# Planted faults, each in a copy of the hle folder with one file changed: the named tests must fail. gplant runs the
# guest units, nsplant the namespace pair, tplant the guest units under TSan (halt_on_error), where a data race
# reported while the named test runs (its line is the last before the report) counts as that test failing.
plant_in() { # kind name file sed-expression test...
    local kind="$1" name="$2" file="$3" expr="$4"; shift 4
    mkdir "$BUILD/gplant_$name"
    cp "$NATIVE/hle/"* "$BUILD/gplant_$name/"
    sed -e "$expr" "$NATIVE/hle/$file" > "$BUILD/gplant_$name/$file"
    if cmp -s "$NATIVE/hle/$file" "$BUILD/gplant_$name/$file"; then fail "plant $name: the expression changed nothing"; return; fi
    case $kind in
    guest) gbuild "gplant_$name.bin" "$BUILD/gplant_$name" -Wno-unused-parameter;; # a plant may leave a parameter unread
    ns) nsbuild "gplant_$name.bin" "$BUILD/gplant_$name";;
    tsan) gbuild "gplant_$name.bin" "$BUILD/gplant_$name" -Wno-unused-parameter -g -fsanitize=thread;;
    esac
    if TSAN_OPTIONS=halt_on_error=1 limited "gplant_$name" "$BUILD/gplant_$name.bin" > "$BUILD/gplant_$name.log" 2>&1; then fail "plant $name not detected"; return; fi
    local t missed="" raced=""
    if [ "$kind" = tsan ] && grep -q '^WARNING: ThreadSanitizer: data race' "$BUILD/gplant_$name.log"; then
        raced="$(sed -n '/^WARNING: ThreadSanitizer: data race/q;/^\(PASS\|FAIL\|note\) /p' "$BUILD/gplant_$name.log" | tail -1 | sed 's/^[A-Za-z]* \([^:]*\):.*/\1/')"
    fi
    for t in "$@"; do grep -q "^FAIL $t: " "$BUILD/gplant_$name.log" || [ "$raced" = "$t" ] || missed+=" $t"; done
    if [ -z "$missed" ]; then pass "plant $name detected by $*: $(grep -c '^FAIL' "$BUILD/gplant_$name.log") failing checks${raced:+, a data race in $raced}"
    else fail "plant $name: no failure in$missed"; fi
}
gplant() { plant_in guest "$@"; }
nsplant() { plant_in ns "$@"; }
tplant() { plant_in tsan "$@"; }
gplant window_no_bounds pk_guest.h 's/    return n <= w->size && (uint64_t)ea <= w->size - n;/    return 1;/' \
    window_bounds mem_refused_whole
gplant window_end_overflow pk_guest.h 's/ || n > 0x100000000ull - ea) return 0;/) return 0;/;s/n <= w->size && (uint64_t)ea <= w->size - n;/(uint64_t)ea + n <= w->size;/' \
    window_bounds mem_overflow_refused
gplant window_end_wrap32 pk_guest.h 's/ || n > 0x100000000ull - ea) return 0;/) return 0;/;s/n <= w->size && (uint64_t)ea <= w->size - n;/(uint32_t)(ea + n) <= w->size;/' \
    window_bounds mem_overflow_refused
gplant window_partial_write pk_guest.h 's/    if (!pk_guest_window_ok(w, ea, n) || (n && !src)) return 0;/    if (!src) return 0; if (!pk_guest_window_ok(w, ea, n)) { if (ea \&\& ea < w->size) memcpy(w->base + ea, src, (size_t)(w->size - ea)); return 0; }/' \
    mem_refused_whole
gplant fill_partial pk_guest.h 's/        if (!ok(ea, n)) return refuse("fill", ea, n);//' \
    partial_fill
gplant missing_need_ok pk_hle_registry.cpp 's/    case PK_HLE_UNKNOWN_SERVICE: return PK_HLE_MISS_SERVICE_MISSING;/    case PK_HLE_UNKNOWN_SERVICE: return 0;/' \
    need_missing need_order
gplant need_version_unchecked pk_hle_registry.cpp 's/    if (d->version != version || d->ops_size != ops_size) return PK_HLE_VERSION;//' \
    need_version
gplant flip_kind_unchecked pk_gcm_display.h 's/    if (r->kind != PK_FLIP_DISPLAY_BUFFER && r->kind != PK_FLIP_RESC_SOURCE) return PK_DISPLAY_BAD_KIND;//' \
    flip_request_check
gplant flip_status_copy pk_gcm_display.h 's/    std::uint32_t flip_status() const { return ops_->flip_status(ops_->self); }/    std::uint32_t flip_status() const { static const std::uint32_t once = ops_->flip_status(ops_->self); return once; }/' \
    sample_row flip_status_live
gplant call_args_unchecked pk_guest.h 's/    if (n > PK_GUEST_MAX_ARGS) {/    if (n > 16) {/' \
    call_more_than_8
gplant provider_answer_passed pk_gcm_display.h 's/        if (q == PK_DISPLAY_OK || q == PK_DISPLAY_QUEUE_FULL) return q;/        return q;/' \
    queue_provider_contract
gplant refuse_noop pk_guest.h 's/        ops_->fatal(ctx_, PK_GUEST_FATAL_MEM, t);//' \
    guest_mem_refuse sample_out_params
gplant stack_off_by_8 pk_guest.h 's/#define PK_GUEST_ARG_AREA 0x30u/#define PK_GUEST_ARG_AREA 0x28u/' \
    stack_args stack_arg_userdata
gplant stack_slot_high_word pk_guest.h 's/        return m.read(ea, b, 8) ? be_load64(b) : 0;/        return m.read(ea, b, 4) ? be_load32(b) : 0;/' \
    stack_args stack_arg_userdata
gplant stack_slot_low_word pk_guest.h 's/        return m.read(ea, b, 8) ? be_load64(b) : 0;/        return m.read(ea + 4, b, 4) ? be_load32(b) : 0;/' \
    stack_args
gplant stack_ninth_from_r10 pk_guest.h 's/        if (n < PK_GUEST_REG_ARGS) return args_\[n\];/        if (n < PK_GUEST_REG_ARGS || n == 8) return args_[n == 8 ? 7 : n];/' \
    stack_args stack_arg_userdata
gplant stack_no_refusal pk_guest.h 's/        if (!m.ok(ea, 8)) return m.refuse(what, ea, 8), 0;/        if (!m.ok(ea, 8)) return 0;/' \
    stack_arg_refused
gplant stack_unnamed_refusal pk_guest.h 's/        if (!m.ok(ea, 8)) return m.refuse(what, ea, 8), 0;//' \
    stack_arg_refused
gplant stack_slot_wraps pk_guest.h 's/    if (at > 0x100000000ull - 8) return 0;//' \
    stack_arg_refused
gplant stack_live_r1 pk_guest.h 's|        const u32 sp = sp_; // the entry r1, never the live register|        (void)sp_; const u32 sp = u32(ops_->gpr(ctx_, 1));|' \
    stack_arg_entry_r1
gplant guest_newer_provider_accepted pk_hle_registry.cpp 's/    if (d->version != version || d->ops_size != ops_size) return PK_HLE_VERSION;/    if (d->version < version || d->ops_size != ops_size) return PK_HLE_VERSION;/' \
    guest_v2_provider_v1_need
gplant guest_older_provider_accepted pk_hle_registry.cpp 's/    if (d->version != version || d->ops_size != ops_size) return PK_HLE_VERSION;/    if (d->version > version || d->ops_size != ops_size) return PK_HLE_VERSION;/' \
    guest_v1_provider_v2_need need_version
gplant window_past_4gib pk_guest.h 's/ || n > 0x100000000ull - ea) return 0;/) return 0;/' \
    window_4gib_end
gplant guestmem_wrap_unchecked pk_guest.h 's/    static bool wraps(u32 ea, u64 n) { return n > 0x100000000ull - ea; }/    static bool wraps(u32, u64) { return false; }/' \
    guestmem_no_wrap
gplant zero_length_shortcut pk_guest.h 's/        if (wraps(ea, n)) return refuse("read", ea, n);/        if (n == 0) return true; if (wraps(ea, n)) return refuse("read", ea, n);/' \
    mem_zero_length
gplant shared_slot_allowed pk_hle_registry.cpp 's/!same_need(o, n)/!same_need(o, o)/' \
    need_shared_slot
gplant bigger_table_accepted pk_hle_registry.cpp 's/    if (d->version != version || d->ops_size != ops_size) return PK_HLE_VERSION;/    if (d->version != version || d->ops_size < ops_size) return PK_HLE_VERSION;/' \
    need_version
gplant miss_service_dropped pk_hle_registry.cpp 's/why, why ? svc : nullptr};/why, nullptr};/' \
    need_missing need_version need_order
gplant need_unnamed_module_allowed pk_hle_registry.cpp 's/    if (!n->module->name || !\*n->module->name) return refuse(s, PK_HLE_BAD, what + ": its module has no name", err, cap);//' \
    need_module_unnamed
gplant args_live pk_guest.h 's/        if (n < PK_GUEST_REG_ARGS) return args_\[n\];/        if (n < PK_GUEST_REG_ARGS) return ops_->gpr(ctx_, 3 + n);/' \
    args_after_call
gplant fargs_live pk_guest.h 's/    double f(unsigned n) const { return n >= 1 \&\& n <= PK_GUEST_FPR_ARGS ? fargs_\[n - 1\] : ops_->fpr(ctx_, n); }/    double f(unsigned n) const { return ops_->fpr(ctx_, n); }/' \
    args_after_call
nsplant guest_namespace_shared pk_guest.h 's|^namespace pk::hle {|namespace pk {|;s|^} // namespace pk::hle|} namespace pk::hle { using namespace ::pk; } // the plant|' \
    guest_namespace_own
gplant need_without_rows_allowed pk_hle_registry.cpp 's/    if (need_without_rows(s, \&why)) {/    if (!need_without_rows(s, \&why) \&\& !why.empty()) {/' \
    need_module_unregistered
gplant need_twin_unnamed pk_hle_registry.cpp 's/            if (!twin \&\& std::strcmp(r.module->name, n->module->name) == 0) twin = r.module;//' \
    need_module_unregistered
gplant rows_refusal_kept pk_hle_registry.cpp 's/        copy_out(why, err, cap);/        refuse(s, PK_HLE_BAD, why, err, cap);/' \
    need_rows_late
gplant need_size_zero_allowed pk_hle_registry.cpp '/    if (n->ops_size == 0)/,+1d' \
    need_size_zero
gplant put_str_allocates_first pk_guest.h 's/        if (wraps(ea, cap) || !ok(ea, cap)) return refuse("put_str", ea, cap);//' \
    put_str_checks_first
tplant frozen_before_slots pk_hle_registry.cpp 's/^    s.frozen.store(1, std::memory_order_release);$//;s/^    std::string why;/    s.frozen.store(1, std::memory_order_release);\n&/' \
    need_threads

no_hangs
if [ $fails -eq 0 ]; then echo "HLE PASS checks=$checks"; exit 0; fi
echo "HLE FAIL $fails/$checks"; exit 1
