// Copyright 2015, Google, Inc.
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// RRS fingerprinting spy. This is the paper's fingerprinting routine in
// miniature: each window it probes a single row of its own and counts how
// many swap-length stalls it observes. A swap is an all-rank stall on the
// shared memory controller, so the spy sees the victim's swaps even though it
// probes an unrelated row. The per-window counts form a trace; a classifier
// maps the trace back to the victim's profile.
//
// Two differences from the covert-channel receiver, both so the count is an
// honest per-window measurement rather than a one-bit decision:
//   - it probes rows far from the victim's pair (rows 8 and 9, not the
//     covert receiver's rows 1 and 2, which overlapped the sender's row 1);
//   - it counts every swap in the window with the fingerprinting floor
//     (RRS_FP_SWAP_FLOOR_NS, below a single ~2 us swap) instead of the
//     covert receiver's 3000 ns floor that misses single swaps.
// Its probe row is mostly a row hit, but refreshes close it, so it slowly
// gathers activations and self-triggers about one swap every few windows.
// That floor is small and the same for every victim; the validity check in
// the fingerprint experiment measures it.
//
// With a third argument of 1 the spy also prints each window's start time
// ("[SPY] window <i> <t_ns>") and every probe's start time and latency
// ("[SPY] lat <t_ns> <lat_ns>") after the run, for the swap-latency
// experiment. The samples are buffered and printed only at the end, so the
// printing does not disturb the timed loop.

#define __STDC_FORMAT_MACROS

#include <assert.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include <iostream>
#include <limits>
#include <vector>

#include "rowhammer-addr.hh"
#include "rowhammer-side.hh"
#include "fingerprint.hh"

#define ROW_COUNT       2
// Upper bound on recorded probes; a 20 us window holds a few hundred.
#define MAX_SAMPLES     200000

const int NUM_CHANNEL = 1;
const int NUM_RANKS = 2;
const int alloc_size = 64;
DDR5_16Gb_x8 target;

int main(int argc, char *argv[]) {
    if (argc < 3) {
        std::cout << "Usage: " << argv[0]
                  << " <txn_period> <trace_len> [dump_latency]" << std::endl;
        return 1;
    }

    uint32_t rrs_txn_period = std::atoi(argv[1]);
    int trace_len = std::atoi(argv[2]);
    bool dump_latency = argc > 3 && std::atoi(argv[3]) != 0;
    uint32_t rrs_timeout = rrs_txn_period - 500;

    srand(0xdead);
    // N_CH, N_RA, CH, RA, BG, BA, RO, CO
    target = DDR5_16Gb_x8(NUM_CHANNEL, NUM_RANKS, 0, 1, 0, 0, 0, 0);

    // The spy's own rows, well away from the victim's pair (rows 0, 1).
    std::vector<char*> row_ptrs(ROW_COUNT, 0);
    for (int i = 0; i < ROW_COUNT; i++) {
        target.row = i + 8;
        row_ptrs[i] = (char*) mmap_atk(alloc_size, target.to_physical());
        assert(row_ptrs[i] != MAP_FAILED);
    }

    std::printf("[SPY] Timeout: %d\n", rrs_timeout); FLUSH();
    std::vector<int> trace(trace_len, 0);
    std::vector<LatencySample> samples;
    std::vector<uint64_t> window_starts;
    if (dump_latency) {
        samples.reserve(MAX_SAMPLES);
        window_starts.reserve(trace_len);
    }

    sleep_until(SYNC_POINT);
    uint64_t next_window = m5_rpns() + rrs_txn_period;
    std::printf("[SPY] End of first window: %lu\n", next_window); FLUSH();
    uint64_t t0 = next_window - rrs_txn_period;

    int min_sleep_assert = std::numeric_limits<int>::max();
    for (int i = 0; i < trace_len; i++) {
        if (dump_latency) {
            window_starts.push_back(m5_rpns() - t0);
            trace[i] = rrs_spy_window_trace(row_ptrs, rrs_timeout, t0,
                                            samples, MAX_SAMPLES);
        } else {
            trace[i] = rrs_spy_window(row_ptrs, rrs_timeout);
        }
        next_window += rrs_txn_period;
        min_sleep_assert =
            std::min<int>(min_sleep_assert, (int)(next_window - m5_rpns()));
        sleep_until(next_window);
    }
    std::printf("[SPY] MinSleepAssert: %d\n", min_sleep_assert); FLUSH();

    std::printf("[SPY] trace:");
    for (int c : trace) {
        std::printf(" %d", c);
    }
    std::printf("\n"); FLUSH();

    for (size_t i = 0; i < window_starts.size(); i++) {
        std::printf("[SPY] window %zu %lu\n", i, window_starts[i]);
    }
    for (const LatencySample& s : samples) {
        std::printf("[SPY] lat %lu %lu\n", s.t, s.lat);
    }
    FLUSH();

    return 0;
}
