// =============================================================================
// Scalable and Secure Row-Swap: tracker, permutation table, lazy place-back
// =============================================================================
//
// Woo, Saileshwar and Nair, "Scalable and Secure Row-Swap: Efficient and Safe
// Row Hammer Mitigation in Memory Systems", HPCA 2023 (arXiv 2212.12613). The
// logic is plain C++ so that a test can drive it directly
// (tests/test_srs_core.py); the Ramulator2 plugin in srs.cpp adapts simulator
// requests to it and issues the data movement.
//
// What differs from Randomized Row-Swap:
//  - Swap only. A row that reaches the threshold again is swapped with a new
//    random row and the earlier swap is NOT undone, so the table holds chains
//    (A to C, C to B, B to A), not fixed pairs, and the aggressor's original
//    row is activated once, not once per round (Sec. 5).
//  - The table is two halves, the real table (a row to where it is) and the
//    mirrored one (a place to the row that is there); together they are a
//    permutation of the bank's rows (Fig. 9).
//  - A lock bit is set on every entry a swap touches and cleared when the
//    epoch ends; only unlocked (previous-epoch) entries are ever placed back.
//  - Placing back is lazy: one entry per bank every epoch / entries cycles,
//    not when the table is full (Sec. 6). An eager place-back remains as a
//    fallback if a swap finds no room.
//
// Rows are numbered as the controller sees them: a "physical" row is the row
// an activation opens (after the table's redirection), a "logical" row is the
// row a program addresses.
// =============================================================================

#pragma once

#include <cstdint>
#include <random>
#include <stdexcept>
#include <unordered_map>
#include <utility>
#include <vector>

namespace Ramulator {

class SrsCore {
  public:
    struct Config {
      int      banks         = 64;
      int      rows          = 65536;
      int      hrt_entries   = 1700;   // tracker entries per bank
      int      rit_entries   = 6800;   // real + mirrored entries per bank
      int      threshold     = 800;    // T_S
      uint64_t seed          = 1;
    };

    // The data of two physical rows of a bank trade places.
    struct Swap {
      int bank;
      int a;
      int b;
      bool placeback;  // a lazy or eager place-back, not a mitigation swap
    };

    // A row's table entry after a swap: "physical" is where the logical row
    // is now, or -1 when it is back home and the entry is gone.
    struct Change {
      int bank;
      int logical;
      int physical;
      bool lock;
    };

    struct Result {
      int  count = 0;   // the row's tracker count after this activation; 0 if untracked
      int  spill = 0;   // the bank's spillover counter
      bool triggered = false;
      std::vector<Swap> swaps;
      std::vector<Change> changes;
    };

    explicit SrsCore(const Config& cfg) : m_cfg(cfg), m_rng(cfg.seed) {
      if (cfg.threshold <= 0 || cfg.rit_entries < 4) {
        throw std::invalid_argument("SrsCore: bad threshold or table size");
      }
      m_bank.resize(cfg.banks);
    }

    int physical_of(int bank, int logical) const {
      auto it = m_bank[bank].real.find(logical);
      return it == m_bank[bank].real.end() ? logical : it->second.physical;
    }
    int logical_of(int bank, int physical) const {
      auto it = m_bank[bank].mirror.find(physical);
      return it == m_bank[bank].mirror.end() ? physical : it->second;
    }
    bool locked(int bank, int logical) const {
      auto it = m_bank[bank].real.find(logical);
      return it != m_bank[bank].real.end() && it->second.lock;
    }
    // Rows that are not where their number says; also the real table's size.
    int displaced(int bank) const { return (int) m_bank[bank].real.size(); }
    int tracked(int bank) const { return (int) m_bank[bank].hrt.size(); }
    int capacity() const { return m_cfg.rit_entries / 2; }

    // Counts one activation of a physical row, for the logical row that lives
    // there. At a multiple of the threshold the row is swapped with a random one, once (never undoing an earlier
    // swap), after placing back an entry if the table has no room.
    Result activate(int bank, int row) {
      Result res;
      Bank& b = m_bank[bank];
      // The tracker counts the row the program addressed, not the row the
      // table sent the activation to, so a row keeps its count when it moves.
      int logical = logical_of(bank, row);
      auto it = b.hrt.find(logical);
      if (it != b.hrt.end()) {
        it->second++;
      } else if ((int) b.hrt.size() < m_cfg.hrt_entries) {
        b.hrt[logical] = 1;
      } else {
        int victim = -1;
        for (const auto& e : b.hrt) {
          if (e.second == b.spill) { victim = e.first; break; }
        }
        if (victim >= 0) {
          b.hrt.erase(victim);
          b.hrt[logical] = b.spill + 1;
        } else {
          b.spill++;
          res.spill = b.spill;
          return res;
        }
      }
      res.count = b.hrt[logical];
      res.spill = b.spill;
      if (res.count % m_cfg.threshold != 0) return res;

      res.triggered = true;
      // The swap can add two entries to the real table; make room first.
      while (displaced(bank) + 2 > capacity()) {
        if (!place_back_one(bank, res)) {
          throw std::runtime_error("SrsCore: the table holds only locked entries");
        }
      }
      int partner = random_row(bank, row);
      swap_physical(bank, row, partner, false, res);
      return res;
    }

    // The periodic place-back: one previous-epoch entry of every bank that has
    // one goes back toward home.
    Result lazy() {
      Result res;
      for (int bank = 0; bank < m_cfg.banks; bank++) place_back_one(bank, res);
      return res;
    }

    // An epoch ends: the tracker clears and every entry unlocks.
    void new_epoch() {
      for (auto& b : m_bank) {
        b.hrt.clear();
        b.spill = 0;
        for (auto& e : b.real) e.second.lock = false;
      }
    }

  private:
    struct Entry {
      int  physical;
      bool lock;
    };
    struct Bank {
      std::unordered_map<int, int> hrt;
      int spill = 0;
      std::unordered_map<int, Entry> real;   // logical -> physical, if displaced
      std::unordered_map<int, int> mirror;   // physical -> logical, if displaced
    };

    // A random row of the bank that is not the swapped row, not tracked and
    // not displaced (as RRS's destination rule; the SRS paper says only "a
    // random row").
    int random_row(int bank, int row) {
      const Bank& b = m_bank[bank];
      for (int tries = 0; tries < 1000000; tries++) {
        int r = (int) (m_rng() % (uint64_t) m_cfg.rows);
        if (r != row && !b.hrt.count(r) && !b.mirror.count(r)
            && !b.real.count(r)) {
          return r;
        }
      }
      throw std::runtime_error("SrsCore: no row left to swap with");
    }

    void set_map(int bank, int logical, int physical, Result& res) {
      Bank& b = m_bank[bank];
      auto old = b.real.find(logical);
      if (old != b.real.end()) b.mirror.erase(old->second.physical);
      if (physical == logical) {
        b.real.erase(logical);
        res.changes.push_back({bank, logical, -1, false});
      } else {
        b.real[logical] = {physical, true};
        b.mirror[physical] = logical;
        res.changes.push_back({bank, logical, physical, true});
      }
    }

    // Trades the contents of two physical rows: whichever logical rows are
    // there trade places, and the entries of both are locked.
    void swap_physical(int bank, int a, int b, bool placeback, Result& res) {
      int la = logical_of(bank, a);
      int lb = logical_of(bank, b);
      // Clear both before setting either so the mirror never holds a
      // physical row twice.
      Bank& bk = m_bank[bank];
      for (int l : {la, lb}) {
        auto old = bk.real.find(l);
        if (old != bk.real.end()) {
          bk.mirror.erase(old->second.physical);
          bk.real.erase(old);
        }
      }
      set_map(bank, la, b, res);
      set_map(bank, lb, a, res);
      res.swaps.push_back({bank, a, b, placeback});
    }

    // Moves one unlocked entry of a bank back toward home: the row goes to its
    // own place and the row that was there takes its former place.
    bool place_back_one(int bank, Result& res) {
      Bank& b = m_bank[bank];
      std::vector<int> candidates;
      for (const auto& e : b.real) {
        if (!e.second.lock) candidates.push_back(e.first);
      }
      if (candidates.empty()) return false;
      int logical = candidates[m_rng() % candidates.size()];
      swap_physical(bank, b.real.at(logical).physical, logical, true, res);
      return true;
    }

    Config m_cfg;
    std::mt19937_64 m_rng;
    std::vector<Bank> m_bank;
};

}       // namespace Ramulator
