// RRS website-fingerprinting helpers, shared by "victim.cc" and "spy.cc".
//
// These live here rather than in "common/rowhammer-side.cc" on purpose: that
// file is linked into every attack program, and changing a guest program's
// layout changes measured results (see CLAUDE.md). Keeping them in a header
// only the fingerprinting programs include leaves every other binary as is.

#ifndef RRS_FINGERPRINT_HH_
#define RRS_FINGERPRINT_HH_

#include <cstddef>
#include <cstdint>
#include <vector>

#include "rowhammer-side.hh"

// The covert-channel receiver's 3000 ns floor (RRS_SWAP_CAP_NS) misses a
// single swap (~2.04 us CPU-visible), so it only ever sees queued re-swaps.
// The fingerprinting programs count single swaps too, so they use a lower
// floor, still well above a row miss and a refresh (~0.3 us). Keep in sync
// with SWAP_FLOOR_NS in the Python experiments.
#define RRS_FP_SWAP_FLOOR_NS 1500

// Victim: drive the row pair for one window at the given intensity level
// (0 idle, 1 one swap then stop, 2 sustained hammering for the window).
static inline void rrs_victim_window(std::vector<char*>& row_ptrs, int level,
                                     uint32_t timeout) {
    // Level 0 is an idle window: the caller sleeps through it.
    if (level <= 0) {
        return;
    }

    uint64_t start = m5_rpns();
    size_t idx = 0;
    size_t n = row_ptrs.size();

    while (m5_rpns() - start < timeout) {
        char* target = row_ptrs[idx];
        idx++;
        if (idx >= n) idx = 0;

        asm volatile("clflush (%0)" : : "r"(target) : "memory");

        uint64_t ns1 = m5_rpns();
        *(volatile char*)target;
        uint64_t ns2 = m5_rpns();

        uint64_t lat = ns2 - ns1;

        // A swap just happened. Level 1 wants exactly one, so stop; level 2
        // keeps hammering for the rest of the window to force re-swaps.
        if (lat > RRS_FP_SWAP_FLOOR_NS && lat < RRS_PERIODIC_CAP_NS) {
            if (level == 1) {
                return;
            }
        }
    }
}

// Spy: probe one row for the window and return the number of swap-length
// stalls seen.
static inline int rrs_spy_window(std::vector<char*>& row_ptrs,
                                 uint32_t timeout) {
    uint64_t start = m5_rpns();

    char* probe = row_ptrs[0];
    int swap_ctr = 0;

    while (m5_rpns() - start < timeout) {
        asm volatile("clflush (%0)" : : "r"(probe) : "memory");

        uint64_t ns1 = m5_rpns();
        *(volatile char*)probe;
        uint64_t ns2 = m5_rpns();

        uint64_t lat = ns2 - ns1;

        if (lat > RRS_FP_SWAP_FLOOR_NS && lat < RRS_PERIODIC_CAP_NS) {
            swap_ctr++;
        }
    }

    return swap_ctr;
}

// One probe: when it started (ns since the first window) and how long it took.
struct LatencySample {
    uint64_t t;
    uint64_t lat;
};

// Like rrs_spy_window, but also records every probe in "samples" (until it
// holds "cap"). The caller reserves "cap" up front, so recording never
// reallocates inside the timed loop.
static inline int rrs_spy_window_trace(std::vector<char*>& row_ptrs,
                                       uint32_t timeout, uint64_t t0,
                                       std::vector<LatencySample>& samples,
                                       size_t cap) {
    uint64_t start = m5_rpns();

    char* probe = row_ptrs[0];
    int swap_ctr = 0;

    while (m5_rpns() - start < timeout) {
        asm volatile("clflush (%0)" : : "r"(probe) : "memory");

        uint64_t ns1 = m5_rpns();
        *(volatile char*)probe;
        uint64_t ns2 = m5_rpns();

        uint64_t lat = ns2 - ns1;

        if (samples.size() < cap) {
            samples.push_back({ns1 - t0, lat});
        }
        if (lat > RRS_FP_SWAP_FLOOR_NS && lat < RRS_PERIODIC_CAP_NS) {
            swap_ctr++;
        }
    }

    return swap_ctr;
}

#endif  // RRS_FINGERPRINT_HH_
