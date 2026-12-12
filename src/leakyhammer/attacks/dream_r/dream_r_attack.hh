// Shared by the DREAM-R sender and receiver: a covert channel through the
// group-wide DRFMsb stall.
//
// DREAM-R's tracker (PARA or MINT) is per bank, but a round it triggers
// mitigates the DAR of every bank with the same index in every bank group of
// a rank (one "group") -- see dream_r_core.h. The plugin unconditionally
// issues a DRFMsb to all 8 members of that group, whichever bank's tracker
// triggered the round, so a receiver sharing a bank index with the sender is
// stalled by rounds the sender triggers, not only its own.
//
// Two things make the channel measurable:
//  1. The receiver must not already be saturating its own bank's window on
//     its own. Cycling through many rows (as a generic latency probe does)
//     makes every access a row miss, which drives its own tracker to round
//     at close to the fastest rate the mechanism allows, leaving no room for
//     the sender to add more. A receiver that repeats a SINGLE row instead
//     relies on the row-policy's own cap (its only bank-closing event with
//     nothing else touching the bank) to pace its own activation rate far
//     below that ceiling.
//  2. A DRFMsb stall and the row-policy's forced close-then-reopen of that
//     same single row have overlapping CPU-visible latencies, and every
//     window has some of the receiver's own forced closes. A short training
//     preamble (quiet windows, then windows of 1s) calibrates the decision
//     threshold between the two, as the other defenses' receivers do.
#ifndef DREAM_R_ATTACK_HH_
#define DREAM_R_ATTACK_HH_

#include <algorithm>
#include <stdint.h>
#include <vector>

#include "rowhammer-addr.hh"
#include "rowhammer-side.hh"

#define DREAMR_QUIET_WINDOWS     8   // training: windows with no hammering
#define DREAMR_ACTIVE_WINDOWS    8   // training: windows of hammering (1s)
#define DREAMR_PREAMBLE_WINDOWS  (DREAMR_QUIET_WINDOWS + DREAMR_ACTIVE_WINDOWS)

// A DRFMsb stalls its bank for about 240 ns at the DRAM; the row policy's own
// forced close (cap 16) costs a bare ACT, close to a normal row miss. Both
// show up as CPU-visible latency above a normal hit; the upper bound only
// excludes a periodic refresh (which in this config is far longer).
#define DREAMR_CAP_NS    200
#define DREAMR_UPPER_NS  2000

// What the sender transmits in window "w" of a message of "msg_bits" bits.
inline bool dream_r_window_bit(int w, const std::vector<bool>& message) {
    if (w < DREAMR_PREAMBLE_WINDOWS) return w >= DREAMR_QUIET_WINDOWS;
    return message[w - DREAMR_PREAMBLE_WINDOWS];
}

// Median of the non-negative entries of "v" in [begin, end); -1 marks a
// window the receiver skipped. Returns -1 if there is none.
inline double dream_r_median(const std::vector<int>& v, int begin, int end) {
    std::vector<int> kept;
    for (int i = begin; i < end; i++) if (v[i] >= 0) kept.push_back(v[i]);
    if (kept.empty()) return -1;
    std::sort(kept.begin(), kept.end());
    size_t n = kept.size();
    return n % 2 ? kept[n / 2] : (kept[n / 2 - 1] + kept[n / 2]) / 2.0;
}

// Threshold between the quiet and the active training windows: the midpoint
// of their medians. A window decodes as 1 if its spike count is above it.
inline double dream_r_threshold(const std::vector<int>& counts) {
    double quiet = dream_r_median(counts, 0, DREAMR_QUIET_WINDOWS);
    double active = dream_r_median(counts, DREAMR_QUIET_WINDOWS,
                                   DREAMR_PREAMBLE_WINDOWS);
    return (quiet + active) / 2.0;
}

// Hammers two rows of one bank round-robin for "timeout" ns. Alternating
// between two distinct rows of the same bank conflicts on every access (one
// row must close for the other to open), so every access is a real ACT.
inline void dream_r_hammer(std::vector<char*>& row_ptrs, uint32_t timeout) {
    uint64_t start = m5_rpns();
    size_t idx = 0;
    size_t n = row_ptrs.size();
    while (m5_rpns() - start < timeout) {
        char* p = row_ptrs[idx];
        idx++;
        if (idx >= n) idx = 0;
        asm volatile("clflush (%0)" : : "r" (p) : "memory");
        *(volatile char*)p;
    }
}

// Probes a single row continuously for "timeout" ns and counts latency
// spikes in the DREAM-R detection band. The row policy's own cap (not this
// receiver choosing to touch another row) is what periodically closes it.
inline int dream_r_receive_count(char* row_ptr, uint32_t timeout) {
    uint64_t start = m5_rpns();
    int spikes = 0;
    while (m5_rpns() - start < timeout) {
        asm volatile("clflush (%0)" : : "r" (row_ptr) : "memory");
        uint64_t ns1 = m5_rpns();
        *(volatile char*)row_ptr;
        uint64_t ns2 = m5_rpns();
        uint64_t latency = ns2 - ns1;
        if (latency > DREAMR_CAP_NS && latency < DREAMR_UPPER_NS) spikes++;
    }
    return spikes;
}

#endif  // DREAM_R_ATTACK_HH_
