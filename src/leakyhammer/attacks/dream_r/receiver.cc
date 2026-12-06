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

// DREAM-R receiver. Like the RFM receiver, it counts per-window latency spikes,
// but it is tuned to DREAM-R's DRFMsb stall rather than RFM's: it probes two
// rows in another bank group of the sender's bank index, and its detection band
// is set inline (not the shared rfm_receive) because the stall lands elsewhere.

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

// The receiver sits in bank group 0, bank 3, while the sender hammers bank
// group 7, bank 3 (see main). A DRFMsb covers the same bank index in every bank
// group, so the sender's DRFMsbs stall this bank, but the sender's row-buffer
// contention does not reach it. In the sender's own bank that contention is a
// stronger signal than the DRFMsb and masks it.
//
// Detection band and threshold, from the cross-bank measurement: a stalled
// probe lands anywhere in 250-600 ns (the 240 ns stall on top of an activation
// or a refresh); windows in which the sender hammers average ~4.6 hits in this
// band against ~3.7 when it idles, and "more than 4" separates them best.
// Re-tune from the "[RECV] Counts:" line this receiver prints.
#define DREAM_R_LO_NS   250
#define DREAM_R_HI_NS   600
#define ASSERT_THRESH   4       // strictly-greater band-hits per window => 1

const int NUM_CHANNEL = 1;
const int NUM_RANKS = 2;
const int alloc_size = 64;
DDR5_16Gb_x8 target;

// Counts probe loads whose latency falls in the DRFMsb band during one window.
// Probes TWO rows round-robin (row-buffer conflicts), so every access is a
// fresh activation with a clean ~116 ns baseline that a stall stands out from
// (a single-row probe smears its baseline across the band).
static int dream_r_band_count(std::vector<char*>& row_ptrs, uint32_t timeout) {
    int ctr = 0;
    unsigned k = 0;
    uint64_t start = m5_rpns();
    while (m5_rpns() - start < timeout) {
        char* target_row = row_ptrs[(k++) & 1];
        asm volatile("clflush (%0)" : : "r" (target_row) : "memory");
        uint64_t ns1 = m5_rpns();
        *(volatile char*)target_row;
        uint64_t ns2 = m5_rpns();
        uint64_t latency = ns2 - ns1;
        if (latency > DREAM_R_LO_NS && latency < DREAM_R_HI_NS) {
            ctr++;
        }
    }
    return ctr;
}

int main(int argc, char *argv[]) {
    if (argc < 4) {
        std::cout << "Usage: " << argv[0] << " <txn_period> <msg_bytes> <data_pattern>" << std::endl;
        return 1;
    }

    uint32_t txn_period = std::atoi(argv[1]);
    int msg_bytes = std::atoi(argv[2]);
    char data_pattern = std::strtol(argv[3], NULL, 16);

    // Leave margin so a probe that lands in a stall does not overrun the
    // window (see the RFM receiver's note); DRFMsb stalls are short, but keep
    // the same safety margin.
    uint32_t txn_timeout = txn_period - 8000;

    srand(0xdead);
    // N_CH, N_RA, CH, RA, BG, BA, RO, CO: bank group 0, bank 3 (the sender
    // hammers bank group 7, bank 3).
    target = DDR5_16Gb_x8(NUM_CHANNEL, NUM_RANKS, 0, 1, 0, 3, 0, 0);

    std::vector<char*> row_ptrs(ROW_COUNT, nullptr);
    for (int i = 0; i < ROW_COUNT; i++) {
        target.row = i + 1;
        row_ptrs[i] = (char*) mmap_atk(alloc_size, target.to_physical());
        assert(row_ptrs[i] != MAP_FAILED);
    }

    std::printf("[RECV] Timeout: %d band: %d-%d thresh: %d\n",
                txn_timeout, DREAM_R_LO_NS, DREAM_R_HI_NS, ASSERT_THRESH); FLUSH();
    std::vector<bool> message(msg_bytes * 8, false);
    std::vector<int> counts(msg_bytes * 8, 0);

    sleep_until(SYNC_POINT);
    uint64_t next_window = m5_rpns() + txn_period;

    std::printf("[RECV] End of first window: %lu\n", next_window); FLUSH();
    int min_sleep_assert = std::numeric_limits<int>::max();
    int n_resyncs = 0;
    int total_skipped_bits = 0;
    uint64_t ns1 = m5_rpns();
    for(size_t i = 0; i < message.size(); i++) {
        int c = dream_r_band_count(row_ptrs, txn_timeout);
        counts[i] = c;
        message[i] = c > ASSERT_THRESH;
        next_window += txn_period;
        int slack = (int)(next_window - m5_rpns());
        min_sleep_assert = std::min<int>(min_sleep_assert, slack);

        // Phase-resync, as in the RFM receiver: if the loop overran by one or
        // more periods, skip ahead so we re-align with the sender's bit clock.
        uint64_t now = m5_rpns();
        if (now > next_window) {
            uint64_t behind = now - next_window;
            uint64_t skip = (behind + txn_period - 1) / txn_period;
            for (uint64_t s = 0; s < skip && i + 1 < message.size(); s++) {
                ++i;
                message[i] = false;
                counts[i] = -1;
                ++total_skipped_bits;
            }
            next_window += skip * txn_period;
            ++n_resyncs;
        }
        sleep_until(next_window);
    }
    uint64_t ns2 = m5_rpns();
    uint64_t latency = ns2 - ns1;
    std::printf("[RECV] MinSleepAssert: %d\n", min_sleep_assert); FLUSH();
    std::printf("[RECV] Resyncs: %d (%d bits skipped)\n",
                n_resyncs, total_skipped_bits); FLUSH();

    std::printf("[RECV] Received in %ld ns\n", latency);
    std::printf("[RECV] Binary: ");
    for(bool bit: message) {
        std::printf("%d", (int) bit);
    }
    std::printf("\n"); FLUSH();

    // Per-window raw band-hit counts, so the band/threshold can be re-tuned
    // offline against the known sent pattern without re-simulating.
    std::printf("[RECV] Counts:");
    for (int c : counts) {
        std::printf(" %d", c);
    }
    std::printf("\n"); FLUSH();

    std::vector<int> correct(msg_bytes * 8, 0);
    for (int i = 0; i < msg_bytes * 8; i++) {
        int bit_idx = i % 8;
        correct[i] = (data_pattern >> (7 - bit_idx)) & 1;
    }
    int errors = 0;
    for (size_t i = 0; i < message.size(); i++) {
        if (message[i] != (bool) correct[i]) {
            errors++;
        }
    }
    std::printf("[RECV] Error rate: %f\n", (errors/(float)message.size())); FLUSH();

    return 0;
}
