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

// DREAM-R proof-of-concept receiver: decodes a short message using the same
// DRFMsb-tuned detection band as the DREAM-R receiver.

// This is required on Mac OS X for getting PRI* macros #defined.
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
#include <vector>
#include <limits>

#include "rowhammer-addr.hh"
#include "rowhammer-side.hh"

#define ROW_COUNT       2

// Keep in step with receiver.cc.
#define DREAM_R_LO_NS   250
#define DREAM_R_HI_NS   350
#define ASSERT_THRESH   1

const int NUM_CHANNEL = 1;
const int NUM_RANKS = 2;
const int alloc_size = 64;
DDR5_16Gb_x8 target;

// Decodes one window; prints the per-window band-hit count for inspection.
static bool dream_r_receive_poc(char* target_row, uint32_t timeout) {
    int ctr = 0;
    uint64_t start = m5_rpns();
    while (m5_rpns() - start < timeout) {
        asm volatile("clflush (%0)" : : "r" (target_row) : "memory");
        uint64_t ns1 = m5_rpns();
        *(volatile char*)target_row;
        uint64_t ns2 = m5_rpns();
        uint64_t latency = ns2 - ns1;
        if (latency > DREAM_R_LO_NS && latency < DREAM_R_HI_NS) {
            ctr++;
        }
    }
    std::printf("[RECV] Received: %d (%d DRFMsb)\n", ctr > ASSERT_THRESH, ctr);
    FLUSH();
    return ctr > ASSERT_THRESH;
}

int main(int argc, char *argv[]) {
    if (argc < 4) {
        std::cout << "Usage: " << argv[0] << " <txn_period> <msg_bytes> <data_pattern>" << std::endl;
        return 1;
    }

    uint32_t txn_period = std::atoi(argv[1]);
    int msg_bytes = std::atoi(argv[2]);
    uint32_t txn_timeout = txn_period - 500;

    srand(0xdead);
    // N_CH, N_RA, CH, RA, BG, BA, RO, CO
    target = DDR5_16Gb_x8(NUM_CHANNEL, NUM_RANKS, 0, 1, 7, 3, 0, 0);

    std::vector<char*> row_ptrs(ROW_COUNT, nullptr);
    for (int i = 0; i < ROW_COUNT; i++) {
        target.row = i + 1;
        row_ptrs[i] = (char*) mmap_atk(alloc_size, target.to_physical());
        assert(row_ptrs[i] != MAP_FAILED);
    }

    std::printf("[RECV] Timeout: %d\n", txn_timeout); FLUSH();
    std::vector<bool> message(msg_bytes * 8, false);

    sleep_until(SYNC_POINT);
    uint64_t next_window = m5_rpns() + txn_period;

    std::printf("[RECV] End of first window: %lu\n", next_window); FLUSH();
    int min_sleep_assert = std::numeric_limits<int>::max();
    uint64_t ns1 = m5_rpns();
    for(size_t i = 0; i < message.size(); i++) {
        message[i] = dream_r_receive_poc(row_ptrs[0], txn_timeout);
        next_window += txn_period;
        min_sleep_assert = std::min<int>(min_sleep_assert, next_window - m5_rpns());
        sleep_until(next_window);
    }
    uint64_t ns2 = m5_rpns();
    uint64_t latency = ns2 - ns1;
    std::printf("[RECV] MinSleepAssert: %d\n", min_sleep_assert); FLUSH();

    std::printf("[RECV] Received in %ld ns\n", latency);
    std::printf("[RECV] Binary: ");
    for(bool bit: message) {
        std::printf("%d", (int) bit);
    }
    std::printf("\n"); FLUSH();

    return 0;
}
