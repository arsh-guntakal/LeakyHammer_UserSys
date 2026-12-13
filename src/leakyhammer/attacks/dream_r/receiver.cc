// DREAM-R receiver: a single probe row in a different bank group than the
// sender's, at the same bank index (shares the sender's DRFMsb group, see
// dream_r_attack.hh). Counts latency spikes per window and decodes against a
// threshold calibrated from a training preamble.
//
// Usage: dream_r_receiver <txn_period> <msg_bytes> <data_pattern>

#define __STDC_FORMAT_MACROS

#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>

#include <iostream>
#include <limits>
#include <vector>

#include "dream_r_attack.hh"
#include "rowhammer-addr.hh"
#include "rowhammer-side.hh"

// Different bank group than the sender's (7), same bank index (3): a member
// of the same DRFMsb group.
#define RECV_BG   6
#define RECV_BA   3
#define RECV_ROW  20000

const int NUM_CHANNEL = 1;
const int NUM_RANKS = 2;
const int alloc_size = 64;
DDR5_16Gb_x8 target;

int main(int argc, char *argv[]) {
    if (argc < 4) {
        std::cout << "Usage: " << argv[0]
                  << " <txn_period> <msg_bytes> <data_pattern>" << std::endl;
        return 1;
    }

    uint32_t txn_period = std::atoi(argv[1]);
    int msg_bytes = std::atoi(argv[2]);
    char data_pattern = std::strtol(argv[3], NULL, 16);
    uint32_t timeout = txn_period - 2000;

    target = DDR5_16Gb_x8(NUM_CHANNEL, NUM_RANKS, 0, 1, RECV_BG, RECV_BA,
                          RECV_ROW, 0);
    char* row_ptr = (char*) mmap_atk(alloc_size, target.to_physical());

    std::printf("[DREAMR-RECV] single-row: bg=%d ba=%d row=%d, "
                "preamble=%d+%d windows\n",
                RECV_BG, RECV_BA, RECV_ROW,
                DREAMR_QUIET_WINDOWS, DREAMR_ACTIVE_WINDOWS); FLUSH();
    std::printf("[DREAMR-RECV] Timeout: %d\n", timeout); FLUSH();

    std::vector<bool> message(msg_bytes * 8, false);
    int total_windows = DREAMR_PREAMBLE_WINDOWS + (int) message.size();
    std::vector<int> window_counts(total_windows, -1);

    sleep_until(SYNC_POINT);
    uint64_t next_window = m5_rpns() + txn_period;
    std::printf("[DREAMR-RECV] End of first window: %lu\n", next_window); FLUSH();

    int min_sleep_assert = std::numeric_limits<int>::max();
    int n_resyncs = 0;
    int total_skipped_bits = 0;
    uint64_t ns1 = m5_rpns();
    for (int i = 0; i < total_windows; i++) {
        window_counts[i] = dream_r_receive_count(row_ptr, timeout);
        next_window += txn_period;
        int slack = (int)(next_window - m5_rpns());
        min_sleep_assert = std::min<int>(min_sleep_assert, slack);

        uint64_t now = m5_rpns();
        if (now > next_window) {
            uint64_t behind = now - next_window;
            uint64_t skip = (behind + txn_period - 1) / txn_period;
            for (uint64_t s = 0; s < skip && i + 1 < total_windows; s++) {
                ++i;
                if (i >= DREAMR_PREAMBLE_WINDOWS) ++total_skipped_bits;
            }
            next_window += skip * txn_period;
            ++n_resyncs;
        }
        sleep_until(next_window);
    }
    uint64_t ns2 = m5_rpns();

    double threshold = dream_r_threshold(window_counts);
    std::vector<int> spike_counts(message.size(), -1);
    for (size_t i = 0; i < message.size(); i++) {
        spike_counts[i] = window_counts[DREAMR_PREAMBLE_WINDOWS + i];
        message[i] = spike_counts[i] >= 0 && spike_counts[i] > threshold;
    }
    std::printf("[DREAMR-RECV] Calibration: quiet median %.1f, active median %.1f, "
                "threshold %.2f\n",
                dream_r_median(window_counts, 0, DREAMR_QUIET_WINDOWS),
                dream_r_median(window_counts, DREAMR_QUIET_WINDOWS,
                               DREAMR_PREAMBLE_WINDOWS),
                threshold);
    std::printf("[DREAMR-RECV] MinSleepAssert: %d\n", min_sleep_assert);
    std::printf("[DREAMR-RECV] Resyncs: %d (%d bits skipped)\n",
                n_resyncs, total_skipped_bits);
    std::printf("[DREAMR-RECV] Received in %ld ns\n", (long)(ns2 - ns1));
    std::printf("[DREAMR-RECV] Binary: ");
    for (bool bit : message) std::printf("%d", (int) bit);
    std::printf("\n"); FLUSH();

    int max_count = 0;
    long total_spikes = 0;
    for (int c : spike_counts) {
        if (c > max_count) max_count = c;
        if (c > 0) total_spikes += c;
    }
    std::vector<int> hist(max_count + 1, 0);
    for (int c : spike_counts) if (c >= 0) hist[c]++;
    std::printf("[DREAMR-RECV] Spike histogram (count: nWindows): ");
    for (int v = 0; v <= max_count; v++) std::printf("%d:%d ", v, hist[v]);
    std::printf("\n");
    std::printf("[DREAMR-RECV] Total spikes: %ld over %zu windows (mean %.2f)\n",
                total_spikes, message.size(),
                (double) total_spikes / (double) message.size());
    FLUSH();

    std::vector<int> correct(msg_bytes * 8, 0);
    for (int i = 0; i < msg_bytes * 8; i++) {
        int bit_idx = i % 8;
        correct[i] = (data_pattern >> (7 - bit_idx)) & 1;
    }
    int errors = 0;
    for (size_t i = 0; i < message.size(); i++) {
        if ((int) message[i] != correct[i]) errors++;
    }
    std::printf("[DREAMR-RECV] Errors: %d / %d\n", errors, msg_bytes * 8);
    std::printf("[DREAMR-RECV] Error rate: %f\n",
                (errors / (float) message.size())); FLUSH();

    return 0;
}
