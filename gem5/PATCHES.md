# Changes to the vendored simulator

`gem5/` is **gem5 v24.0.0.0** (upstream: <https://github.com/gem5/gem5>, tag
`v24.0.0.0`) with the changes below. Everything else in this directory is
unmodified upstream. First-party code (attack programs, experiments, tests)
lives in `src/leakyhammer/`, not here.

Verify this list at any time with `tools/gem5-diff`, which compares the
tracked files against a fresh upstream checkout. If you change a vendored
file, add it here.

## Changed upstream files (14)

| Purpose | Files |
|---|---|
| **`mmap_atk` syscall (451).** Lets a simulated program map a page at an *arbitrary physical address*, which is how the attacker picks the DRAM row it hammers or probes. | `src/arch/x86/linux/syscall_tbl64.cc`, `src/sim/syscall_emul.hh`, `src/sim/process.cc`, `src/sim/process.hh` |
| **Ramulator2 as gem5's memory model.** `--mem-type=Ramulator2` and `--ramulator-config=<yaml>`. | `src/mem/SConscript`, `configs/common/MemConfig.py`, `configs/common/Options.py` (also adds `--m5-outdir`) |
| **Optional L3 cache** (unused by the LeakyHammer configs). | `configs/common/CacheConfig.py`, `configs/common/Caches.py`, `src/mem/XBar.py`, `src/cpu/BaseCPU.py` |
| **Per-run `/proc` and `/sys` for guest programs.** The redirect-path fix is ours: it used the wrong directory when `--m5-outdir` was set. | `configs/common/FileSystemConfig.py` |
| Debug print of the parsed arguments. | `configs/deprecated/example/se.py` |
| Extra ignore patterns. | `.gitignore` |

## Added files

| What | Where |
|---|---|
| Ramulator2 gem5 wrapper | `src/mem/Ramulator2.py`, `src/mem/ramulator2.cc`, `src/mem/ramulator2.hh`, `ext/ramulator2/SConscript` |
| Ramulator2 itself (a research fork, see below) | `ext/ramulator2/ramulator2/` |
| Ramulator YAML configs, one per defense | `configs/rhsc/ramulator/` (and `configs/rhsc/base_rhsc.py`) |
| An address-mapping patch for Ramulator | `ramulator-patches/0001-adds-an-easier-address-mapping.patch` |
| Build driver (called by `tools/build`) | `rebuild.sh` |

## Ramulator2 fork

`ext/ramulator2/ramulator2/` is **not** current CMU-SAFARI `ramulator2`: it is
the research lineage used by the RowHammer-defense papers (it has
`BHDRAMController`, the `DDR5-VRR` DRAM model, and the PRAC/RFM/RRS plugins)
and its layout differs from upstream `main`, so there is no clean upstream to
diff against. Treat it as source we maintain. Files we changed or added for
the DREAM-C work:

- `src/dram_controller/impl/plugin/dream.cpp`: the DREAM-C defense plugin
  (listed in `src/dram_controller/CMakeLists.txt`), an adapter over
  `dream_tracker.h`, which holds the counting logic without simulator types so
  that `tests/test_dream_tracker.py` can drive it.
  Its parameter `audit_trace_ns` (default 0, which changes nothing) prints the
  auditor's highest per-row count as a `MAXROW` line at that interval.
- `src/dram/impl/DDR5-VRR.cpp`: the `RFM: DRFM_sample_ns` parameter (default 0)
  adds the time of DREAM-C's 32 ACT and Pre+S commands to a DRFMab, so a round
  blocks the rank for 411 ns as in the paper. See `docs/dream-c.md` for why the
  earlier DRFM timing inflation was reverted.
- `src/dram_controller/impl/plugin/dream_r.cpp` and `dream_r_core.h`: the DREAM-R
  defense (core logic in the header, testable by `tests/test_dream_r_core.py`),
  and `rh_audit.h`, its independent count of unmitigated activations per row
  (`tests/test_rh_audit.py`). `dream_r.cpp` is listed in
  `src/dram_controller/CMakeLists.txt`; `configs/rhsc/ramulator/dream_r.yaml` is its
  configuration.
  The auditor's `current_max()` gives the highest count any row holds right now
  (a histogram of counts, so it falls when that row is mitigated). `dream_r.cpp`
  takes `audit_trace_ns` (print that highest count, as a `MAXROW` line, at that
  interval) and `audit_window_ns` (forget the counts every refresh window); both
  default to 0, which leaves results as they were. `dream_r.yaml` sets
  `trh: 1024`.
- `src/dram/impl/DDR5-VRR.cpp`: DRFMsb is a per-bank command (its same-bank
  prerequisite deadlocked the controller); see `docs/fidelity/dream-r.md`.

- `src/dram_controller/impl/plugin/srs.cpp` and `srs_core.h`: the SRS defense
  (logic in the header, testable by `tests/test_srs_core.py`).
- `src/dram_controller/impl/plugin/rh_audit.h` and `src/dram_controller/CMakeLists.txt`
  (lists `srs.cpp`): a passive per-row activation counter the plugin reports as
  `srs_audit_max_row` and `srs_audit_max_victim`.
- `src/addr_mapper/impl/rit.{h,cpp}`: `rit_set` and `rit_erase`, single entries
  without a pair, which a permutation table needs.
- `src/dram_controller/impl/plugin/tprac.cpp`: TPRAC's timing-based RFM
  scheduler, ported from the TPRAC authors' artifact (listed in
  `src/dram_controller/CMakeLists.txt`; see `docs/tprac.md`).
- `src/dram/impl/DDR5-VRR.cpp`: a comment (see `docs/dream-c.md` for why the
  DRFM timing inflation was reverted); PRAC's row-cycle timings (`nRAS`, `nRP`,
  `nRC`, `nRTP`, `nWR`) are assigned the specified values instead of raised
  with `max()` (this changes results: `docs/fidelity/prac.md`); and a start-up
  print of the effective values, so a run's log records them.
- `src/dram_controller/impl/plugin/prac/prac.cpp`: `reset_period_ns` (every
  counter clears once per tREFW; set to 32 ms in `prac.yaml` and `tprac.yaml`)
  and the `prac_peak_count` / `prac_peak_at_mitigation` statistics. The debug
  lines of an activation and of a mitigation end with the clock (`Clk: <n>`),
  for `metrics.parse_row_events`.

`rrs.cpp` (Randomized Row-Swap) came with the original LeakyHammer artifact.
It was then checked against the paper (`docs/fidelity/rrs.md`) and changed:

- `src/dram_controller/impl/plugin/rrs.cpp`: rewritten as an adapter around
  `rrs_core.h` (swap traffic no longer counted, a correct swap geometry and
  re-swap, the program's row tracked, a replayable debug trace).
- `src/dram_controller/impl/plugin/rrs_core.h`: the RRS decisions (tracker,
  table, partner choice, eviction), header-only so tests can compile it.
- `src/dram_controller/impl/plugin/rh_audit.h`: counts activations per physical
  row, independently of the tracker.
- `src/addr_mapper/impl/rit.cpp`: `is_rit_locked` no longer inserts an entry
  for an absent row (a latent bug: no caller asked about one; PRAC and RFM load
  the mapper but never call it, and their results are unchanged;
  `tests/test_rit.py`).
- `configs/rhsc/ramulator/rrs.yaml`: tracker and table sized by the paper's
  rule for the threshold.

## Why these live in the tree

The Ramulator plugins are compiled into `libramulator.so` by Ramulator's own
CMake, against its internal headers, so they stay beside it. (Compiling a
plugin from outside the tree works with one CMake edit, such as
`${LEAKYHAMMER_PLUGIN_DIR}/dream.cpp` in `target_sources`; we tested it, but
did not adopt it, to keep `libramulator.so` buildable from this directory
alone.) The guest attack programs, by contrast, never link against gem5: they
use only `gem5/m5ops.h` and `libm5.a`, so they live in the Python package.
