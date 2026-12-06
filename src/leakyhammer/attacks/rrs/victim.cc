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

// RRS fingerprinting victim ("website"). Unlike the covert-channel sender,
// this program is not cooperating with the attacker: it just replays a fixed
// per-window activation profile, the stand-in for the DRAM-row access pattern
// a particular website would produce while loading. Each window the victim
// drives its row pair at one of three intensity levels:
//   0  idle          -- no hammering, no swap
//   1  single swap   -- hammer until the first swap, then stop
//   2  sustained      -- hammer the whole window (repeated re-swaps)
// The sequence of levels is the victim's signature; the spy recovers an
// approximation of it from swap-stall timing and a classifier maps it back to
// the website.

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

#define ROW_COUNT   2

const int NUM_CHANNEL = 1;
const int NUM_RANKS = 2;
const int alloc_size = 64;
DDR5_16Gb_x8 target;

int main(int argc, char *argv[]) {
    if (argc < 4) {
        std::cout << "Usage: " << argv[0]
                  << " <txn_period> <trace_len> <profile_levels>" << std::endl;
        return 1;
    }

    uint32_t rrs_txn_period = std::atoi(argv[1]);
    int trace_len = std::atoi(argv[2]);
    std::string profile(argv[3]);

    if (static_cast<int>(profile.size()) != trace_len) {
        std::printf("[VICTIM] profile length %zu != trace_len %d\n",
                    profile.size(), trace_len); FLUSH();
        return 1;
    }

    // One level per window, parsed from the digit string.
    std::vector<int> levels;
    for (char c : profile) {
        levels.push_back(c - '0');
    }

    uint32_t rrs_timeout = rrs_txn_period - 500;
    std::printf("[VICTIM] txn_period: %d trace_len: %d profile: %s\n",
                rrs_txn_period, trace_len, profile.c_str()); FLUSH();

    srand(0xbeef);
    // N_CH, N_RA, CH, RA, BG, BA, RO, CO
    // The victim's own row pair, rank 1 bank 0, rows 0 and 1.
    target = DDR5_16Gb_x8(NUM_CHANNEL, NUM_RANKS, 0, 1, 0, 0, 0, 0);

    std::vector<char*> row_ptrs(ROW_COUNT, 0);
    for (int i = 0; i < ROW_COUNT; i++) {
        target.row = i;
        row_ptrs[i] = (char*) mmap_atk(alloc_size, target.to_physical());
        assert(row_ptrs[i] != MAP_FAILED);
    }

    std::printf("[VICTIM] Timeout: %d\n", rrs_timeout); FLUSH();

    sleep_until(SYNC_POINT);
    uint64_t next_window = m5_rpns() + rrs_txn_period;
    std::printf("[VICTIM] End of first window: %lu\n", next_window); FLUSH();

    int min_sleep_assert = std::numeric_limits<int>::max();
    for (int i = 0; i < trace_len; i++) {
        rrs_victim_window(row_ptrs, levels[i], rrs_timeout);
        next_window += rrs_txn_period;
        min_sleep_assert =
            std::min<int>(min_sleep_assert, (int)(next_window - m5_rpns()));
        sleep_until(next_window);
    }
    std::printf("[VICTIM] MinSleepAssert: %d\n", min_sleep_assert); FLUSH();

    return 0;
}
