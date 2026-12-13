// A stress-test hammering program for auditing a defense: one process whose
// threads each activate N rows of one bank round-robin, as fast as they can,
// and do nothing else. It is not a covert-channel sender; the defense's own
// counters say how well it was held. gem5 runs each thread on its own core, so
// give it as many CPUs as threads.
//
// Thread t hammers rows FIRST_ROW + t * THREAD_GAP + i * stride, so threads
// never share a row (a second thread on the same row would only add row-buffer
// hits, not activations).
//
// Usage: audit_hammer <rows> <accesses> <stride> <threads>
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
const int FIRST_ROW = 1000;
const int THREAD_GAP = 29000;
DDR5_16Gb_x8 target;

struct Job {
    std::vector<char*> row_ptrs;
    long accesses;
};

static void* hammer(void* arg) {
    Job* job = (Job*) arg;
    int rows = job->row_ptrs.size();
    for (long i = 0; i < job->accesses; i++) {
        char* p = job->row_ptrs[i % rows];
        // A flushed load of a row that was not the last one is an activation.
        asm volatile("clflush (%0)" : : "r"(p) : "memory");
        *(volatile char*)p;
    }
    return 0;
}

int main(int argc, char *argv[]) {
    if (argc < 5) {
        std::cout << "Usage: " << argv[0] << " <rows> <accesses> <stride> <threads>" << std::endl;
        return 1;
    }
    int rows = std::atoi(argv[1]);
    long accesses = std::atol(argv[2]);
    int stride = std::atoi(argv[3]);
    int threads = std::atoi(argv[4]);

    // N_CH, N_RA, CH, RA, BG, BA, RO, CO
    target = DDR5_16Gb_x8(NUM_CHANNEL, NUM_RANKS, 0, 1, 7, 3, 0, 0);
    std::vector<Job> jobs(threads);
    for (int t = 0; t < threads; t++) {
        jobs[t].accesses = accesses;
        for (int i = 0; i < rows; i++) {
            target.row = FIRST_ROW + t * THREAD_GAP + i * stride;
            jobs[t].row_ptrs.push_back((char*) mmap_atk(alloc_size, target.to_physical()));
        }
    }

    sleep_until(SYNC_POINT);
    uint64_t start = m5_rpns();
    std::vector<pthread_t> ids(threads);
    for (int t = 1; t < threads; t++) {
        if (pthread_create(&ids[t], 0, hammer, &jobs[t]) != 0) {
            std::cout << "pthread_create failed" << std::endl;
            return 1;
        }
    }
    hammer(&jobs[0]);
    for (int t = 1; t < threads; t++) pthread_join(ids[t], 0);
    uint64_t end = m5_rpns();
    std::printf("[AUDIT] threads=%d rows=%d accesses=%ld stride=%d elapsed_ns=%lu\n",
                threads, rows, accesses, stride, (unsigned long) (end - start)); FLUSH();
    return 0;
}
