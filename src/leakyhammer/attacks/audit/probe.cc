// A latency probe for comparing a defense when it is idle and when it is
// hammered. One thread (the probe) times back-to-back flushed loads, cycling
// through many rows of one bank so that none of them is activated often enough
// to reach a back-off threshold itself. A second thread hammers rows of another
// bank, or, with zero rows, starts and does nothing, so the two runs have the
// same threads and memory layout. gem5 needs two CPUs.
//
// The hammer is in bank group 7, bank 3. The probe is in bank group 6, and by
// default in bank 0, so the two share no DRFMsb (which covers one bank index in
// every bank group). With the optional <probe_bank> 3 it shares the hammer's
// bank index, so a defense whose mitigation stalls that index stalls the probe.
//
// Prints "[LAT] <ns>" per probe access, in order.
//
// Usage: audit_probe <hammer_rows> <probe_accesses> <probe_rows> <stride>
//                    [<probe_bank>]
#define __STDC_FORMAT_MACROS

#include <inttypes.h>
#include <pthread.h>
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
const int HAMMER_FIRST_ROW = 1000;
const int PROBE_FIRST_ROW = 20000;
DDR5_16Gb_x8 target;

struct HammerJob {
    std::vector<char*> row_ptrs;
};

static volatile int probe_done = 0;

static void* hammer(void* arg) {
    HammerJob* job = (HammerJob*) arg;
    int rows = job->row_ptrs.size();
    if (rows == 0) return 0;
    for (long i = 0; !probe_done; i++) {
        char* p = job->row_ptrs[i % rows];
        asm volatile("clflush (%0)" : : "r"(p) : "memory");
        *(volatile char*)p;
    }
    return 0;
}

int main(int argc, char *argv[]) {
    if (argc < 5) {
        std::cout << "Usage: " << argv[0]
                  << " <hammer_rows> <probe_accesses> <probe_rows> <stride>" << std::endl;
        return 1;
    }
    int hammer_rows = std::atoi(argv[1]);
    long accesses = std::atol(argv[2]);
    int probe_rows = std::atoi(argv[3]);
    int stride = std::atoi(argv[4]);
    int probe_bank = argc > 5 ? std::atoi(argv[5]) : 0;

    // N_CH, N_RA, CH, RA, BG, BA, RO, CO
    HammerJob job;
    target = DDR5_16Gb_x8(NUM_CHANNEL, NUM_RANKS, 0, 1, 7, 3, 0, 0);
    for (int i = 0; i < hammer_rows; i++) {
        target.row = HAMMER_FIRST_ROW + i * stride;
        job.row_ptrs.push_back((char*) mmap_atk(alloc_size, target.to_physical()));
    }
    std::vector<char*> probe_ptrs;
    target = DDR5_16Gb_x8(NUM_CHANNEL, NUM_RANKS, 0, 1, 6, probe_bank, 0, 0);
    for (int i = 0; i < probe_rows; i++) {
        target.row = PROBE_FIRST_ROW + i;
        probe_ptrs.push_back((char*) mmap_atk(alloc_size, target.to_physical()));
    }
    std::vector<uint32_t> latencies(accesses, 0);

    sleep_until(SYNC_POINT);
    pthread_t id;
    if (pthread_create(&id, 0, hammer, &job) != 0) {
        std::cout << "pthread_create failed" << std::endl;
        return 1;
    }
    uint64_t start = m5_rpns();
    for (long i = 0; i < accesses; i++) {
        char* p = probe_ptrs[i % probe_rows];
        asm volatile("clflush (%0)" : : "r"(p) : "memory");
        *(volatile char*)p;
        uint64_t end = m5_rpns();
        latencies[i] = end - start;
        start = end;
    }
    probe_done = 1;
    pthread_join(id, 0);
    for (long i = 0; i < accesses; i++) {
        std::printf("[LAT] %u\n", latencies[i]);
    }
    FLUSH();
    return 0;
}
