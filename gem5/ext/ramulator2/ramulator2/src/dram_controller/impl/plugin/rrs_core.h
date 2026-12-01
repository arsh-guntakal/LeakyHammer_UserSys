// =============================================================================
// Randomized Row-Swap: tracker, symmetric indirection table, swap decisions
// =============================================================================
//
// Saileshwar, Wang, Qureshi and Nair, "Randomized Row-Swap: Mitigating Row
// Hammer by Breaking Spatial Correlation between Aggressor and Victim Rows",
// ASPLOS 2022. The logic is plain C++ so that a test can drive it directly
// (tests/test_rrs_core.py); the Ramulator2 plugin in rrs.cpp adapts simulator
// requests to it, issues the data movement and keeps the address mapper's table
// equal to the core's.
//
// Rows are numbered as the controller sees them: a "physical" row is the row an
// activation opens (after the table's redirection). The tracker counts the row
// the program addressed (the "logical" row), which, because the table holds
// symmetric pairs, is the physical row's partner when it has one.
// =============================================================================

#pragma once

#include <algorithm>
#include <cstdint>
#include <random>
#include <stdexcept>
#include <unordered_map>
#include <utility>
#include <vector>

namespace Ramulator {

class RrsCore {
  public:
    struct Config {
      int      banks       = 64;
      int      rows        = 65536;
      int      hrt_entries = 1700;   // tracker entries per bank
      int      rit_entries = 6800;   // table entries per bank, both directions
      int      threshold   = 800;    // T_S
    };

    // One step of a mitigation, in the order the plugin must carry it out.
    struct Step {
      enum Kind { Swap, Insert, Remove } kind;
      int  bank;
      int  a;
      int  b;
      bool unswap;   // a Swap that undoes a pair the table holds
    };

    struct Result {
      int  count = 0;   // the row's tracker count after this activation; 0 if untracked
      int  spill = 0;   // the bank's spillover counter
      bool triggered = false;
      std::vector<Step> steps;
    };

    explicit RrsCore(const Config& cfg) : m_cfg(cfg), m_gen(1337), m_evict(1) {
      if (cfg.threshold <= 0 || cfg.rit_entries < 4) {
        throw std::invalid_argument("RrsCore: bad threshold or table size");
      }
      m_dist = std::uniform_int_distribution<int>(0, cfg.rows - 1);
      m_bank.resize(cfg.banks);
    }

    // The row a table pair holds with "row" (-1 if none).
    int partner(int bank, int row) const {
      auto it = m_bank[bank].rit.find(row);
      return it == m_bank[bank].rit.end() ? -1 : it->second.dst;
    }
    bool locked(int bank, int row) const {
      auto it = m_bank[bank].rit.find(row);
      return it != m_bank[bank].rit.end() && it->second.lock;
    }
    int table_size(int bank) const { return (int) m_bank[bank].rit.size(); }
    int tracked(int bank) const { return (int) m_bank[bank].hrt.size(); }
    long swaps() const { return m_swaps; }
    long unswaps() const { return m_unswaps; }
    long reswaps() const { return m_reswaps; }

    // Counts one activation of a physical row and, at a multiple of the
    // threshold, decides the swap.
    Result activate(int bank, int row) {
      Result res;
      Bank& b = m_bank[bank];
      // The table is symmetric: a swapped row's partner is its address.
      int pair = partner(bank, row);
      int tracked_row = pair == -1 ? row : pair;
      auto it = b.hrt.find(tracked_row);
      if (it != b.hrt.end()) {
        it->second++;
      } else if ((int) b.hrt.size() < m_cfg.hrt_entries) {
        b.hrt[tracked_row] = 1;
      } else {
        int victim = -1;
        for (const auto& e : b.hrt) {
          if (e.second == b.spill) { victim = e.first; break; }
        }
        if (victim >= 0) {
          b.hrt.erase(victim);
          b.hrt[tracked_row] = b.spill + 1;
        } else {
          b.spill++;
          res.spill = b.spill;
          return res;
        }
      }
      res.count = b.hrt[tracked_row];
      res.spill = b.spill;
      if (res.count % m_cfg.threshold != 0) return res;
      res.triggered = true;

      if (pair != -1 && locked(bank, row)) {
        // Swapped in this epoch: both halves move on, to two new rows.
        make_room(bank, res);
        int dst0 = random_row(bank, row);
        int dst1 = random_row(bank, row, dst0);
        remove(bank, row, pair, res);
        swap(bank, row, dst0, false, res);
        swap(bank, pair, dst1, false, res);
        insert(bank, row, dst0, res);
        insert(bank, pair, dst1, res);
        m_swaps += 2;
        m_reswaps++;
      } else if (pair != -1) {
        // Swapped in a previous epoch: undo the pair, then move the hot row
        // (back at its home, "pair") to a new random row.
        int dst = random_row(bank, pair);
        swap(bank, row, pair, true, res);
        remove(bank, row, pair, res);
        m_unswaps++;
        swap(bank, pair, dst, false, res);
        insert(bank, pair, dst, res);
        m_swaps++;
      } else {
        make_room(bank, res);
        int dst = random_row(bank, row);
        swap(bank, row, dst, false, res);
        insert(bank, row, dst, res);
        m_swaps++;
      }
      return res;
    }

    // An epoch ends: the tracker clears and every table entry unlocks.
    void new_epoch() {
      for (auto& b : m_bank) {
        b.hrt.clear();
        b.spill = 0;
        for (auto& e : b.rit) e.second.lock = false;
      }
    }

  private:
    struct Entry {
      int  dst;
      bool lock;
    };
    struct Bank {
      std::unordered_map<int, int> hrt;
      int spill = 0;
      std::unordered_map<int, Entry> rit;
    };

    // A random row of the bank that is not the swapped row, tracked or in the
    // table (so it has had fewer than T_S activations this epoch).
    int random_row(int bank, int row, int other = -1) {
      const Bank& b = m_bank[bank];
      for (int tries = 0; tries < 1000000; tries++) {
        int r = m_dist(m_gen);
        if (!b.hrt.count(r) && !b.rit.count(r) && r != row && r != other) {
          return r;
        }
      }
      throw std::runtime_error("RrsCore: no row left to swap with");
    }

    void swap(int bank, int a, int b, bool unswap, Result& res) {
      res.steps.push_back({Step::Swap, bank, a, b, unswap});
    }
    void insert(int bank, int a, int b, Result& res) {
      Bank& bk = m_bank[bank];
      bk.rit[a] = {b, true};
      bk.rit[b] = {a, true};
      if ((int) bk.rit.size() > m_cfg.rit_entries) {
        throw std::runtime_error("RrsCore: the table is over its capacity");
      }
      res.steps.push_back({Step::Insert, bank, a, b, false});
    }
    void remove(int bank, int a, int b, Result& res) {
      Bank& bk = m_bank[bank];
      bk.rit.erase(a);
      bk.rit.erase(b);
      res.steps.push_back({Step::Remove, bank, a, b, false});
    }

    // A bank cannot hold more pairs than it has rows to pair: a table sized
    // for a low threshold can be larger than that, and would run out of
    // partners before it ever filled, so it counts as full earlier.
    int capacity() const { return std::min(m_cfg.rit_entries, m_cfg.rows - 4); }

    // A full table first undoes one previous-epoch pair that the tracker does
    // not hold (lazy eviction, as the paper describes, but on demand).
    void make_room(int bank, Result& res) {
      Bank& b = m_bank[bank];
      if ((int) b.rit.size() < capacity()) return;
      std::vector<int> candidates;
      for (const auto& e : b.rit) {
        if (!e.second.lock && !b.hrt.count(e.first)
            && !b.hrt.count(e.second.dst)) {
          candidates.push_back(e.first);
        }
      }
      if (candidates.empty()) {
        throw std::runtime_error("RrsCore: no unlocked pair to evict");
      }
      std::sort(candidates.begin(), candidates.end());
      int a = candidates[m_evict() % candidates.size()];
      int c = b.rit[a].dst;
      swap(bank, a, c, true, res);
      remove(bank, a, c, res);
      m_unswaps++;
    }

    Config m_cfg;
    std::mt19937 m_gen;
    std::mt19937_64 m_evict;
    std::uniform_int_distribution<int> m_dist;
    std::vector<Bank> m_bank;
    long m_swaps = 0;
    long m_unswaps = 0;
    long m_reswaps = 0;
};

}       // namespace Ramulator
