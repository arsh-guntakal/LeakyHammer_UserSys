// DREAM-R sender: hammers two rows of one bank (bank group 7, bank index 3)
// to trigger the bank's tracker and, through it, a group-wide DRFMsb round
// (see dream_r_attack.hh). Protocol matches the other covert-channel
// senders: a message bit per window, preceded by a training preamble.
//
// Usage: dream_r_sender <txn_period> <msg_bytes> <data_pattern>

#define __STDC_FORMAT_MACROS

#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>

#include <iostream>
#include <limits>
#include <string>
#include <vector>

#include "dream_r_attack.hh"
#include "rowhammer-addr.hh"
#include "rowhammer-side.hh"

#define SENDER_BG     7
#define SENDER_BA     3
#define SENDER_ROW    1000
#define SENDER_STRIDE 2
#define SENDER_ROWS   2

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
    std::string pattern_str(argv[3]);

    if (pattern_str.size() > 1 && pattern_str[0] == '0' &&
        (pattern_str[1] == 'x' || pattern_str[1] == 'X')) {
        pattern_str = pattern_str.substr(2);
    }
    if (pattern_str.size() % 2 != 0) pattern_str = "0" + pattern_str;
    std::vector<uint8_t> data_pattern_bytes;
    for (size_t i = 0; i < pattern_str.size(); i += 2) {
        data_pattern_bytes.push_back(
            (uint8_t) std::strtoul(pattern_str.substr(i, 2).c_str(), nullptr, 16));
    }

    uint32_t timeout = txn_period - 500;
    std::printf("[DREAMR-SEND] txn_period: %d msg_bytes: %d data_pattern: %s\n",
                txn_period, msg_bytes, pattern_str.c_str()); FLUSH();

    std::vector<char*> row_ptrs(SENDER_ROWS, 0);
    target = DDR5_16Gb_x8(NUM_CHANNEL, NUM_RANKS, 0, 1, SENDER_BG, SENDER_BA, 0, 0);
    for (int i = 0; i < SENDER_ROWS; i++) {
        target.row = SENDER_ROW + i * SENDER_STRIDE;
        row_ptrs[i] = (char*) mmap_atk(alloc_size, target.to_physical());
    }

    std::vector<bool> data_pattern_bits;
    for (uint8_t byte : data_pattern_bytes) {
        for (int bit = 7; bit >= 0; bit--) {
            data_pattern_bits.push_back((byte >> bit) & 1);
        }
    }
    std::vector<bool> message(msg_bytes * 8, 0);
    size_t pattern_size = data_pattern_bits.size();
    for (int i = 0; i < msg_bytes * 8; i++) {
        message[i] = data_pattern_bits[i % pattern_size];
    }
    std::printf("[DREAMR-SEND] Binary: ");
    for (size_t i = 0; i < message.size(); i++) {
        std::printf("%d", static_cast<int>(message[i]));
    }
    std::printf("\n"); FLUSH();

    sleep_until(SYNC_POINT);
    uint64_t next_window = m5_rpns() + txn_period;
    std::printf("[DREAMR-SEND] End of first window: %lu\n", next_window); FLUSH();

    int min_sleep_assert = std::numeric_limits<int>::max();
    int total_windows = DREAMR_PREAMBLE_WINDOWS + (int) message.size();
    for (int i = 0; i < total_windows; i++) {
        if (dream_r_window_bit(i, message)) {
            dream_r_hammer(row_ptrs, timeout);
        }
        next_window += txn_period;
        min_sleep_assert = std::min<int>(
            min_sleep_assert, (int)(next_window - m5_rpns()));
        sleep_until(next_window);
    }
    std::printf("[DREAMR-SEND] MinSleepAssert: %d\n", min_sleep_assert);

    return 0;
}
