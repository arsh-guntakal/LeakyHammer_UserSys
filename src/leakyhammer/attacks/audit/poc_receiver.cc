// The second core of the audit: the same hammering program on rows far from
// the first core's, so two requesters keep the bank busy (a row can then gain
// activations inside an alert's window, as the specification allows).
// A worst-case hammering program for auditing a defense: it activates N rows of
// one bank round-robin, as fast as it can, and does nothing else. It is not a
// covert-channel sender; the defense's own counters say how well it was held.
//
// Usage: audit_poc_receiver <rows> <accesses> <stride>
#define __STDC_FORMAT_MACROS

#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>

#include <iostream>
#include <vector>

#include "rowhammer-addr.hh"
#include "rowhammer-side.hh"

const int NUM_CHANNEL = 1;
const int NUM_RANKS = 2;
const int alloc_size = 64;
const int FIRST_ROW = 30000;
DDR5_16Gb_x8 target;

int main(int argc, char *argv[]) {
    if (argc < 4) {
        std::cout << "Usage: " << argv[0] << " <rows> <accesses> <stride>" << std::endl;
        return 1;
    }
    int rows = std::atoi(argv[1]);
    long accesses = std::atol(argv[2]);
    int stride = std::atoi(argv[3]);

    // N_CH, N_RA, CH, RA, BG, BA, RO, CO
    target = DDR5_16Gb_x8(NUM_CHANNEL, NUM_RANKS, 0, 1, 7, 3, 0, 0);
    std::vector<char*> row_ptrs(rows, 0);
    for (int i = 0; i < rows; i++) {
        target.row = FIRST_ROW + i * stride;
        row_ptrs[i] = (char*) mmap_atk(alloc_size, target.to_physical());
    }

    sleep_until(SYNC_POINT);
    uint64_t start = m5_rpns();
    for (long i = 0; i < accesses; i++) {
        char* p = row_ptrs[i % rows];
        // A flushed load of a row that was not the last one is an activation.
        asm volatile("clflush (%0)" : : "r"(p) : "memory");
        *(volatile char*)p;
    }
    uint64_t end = m5_rpns();
    std::printf("[AUDIT] rows=%d accesses=%ld stride=%d elapsed_ns=%lu\n", rows,
                accesses, stride, (unsigned long) (end - start)); FLUSH();
    return 0;
}
