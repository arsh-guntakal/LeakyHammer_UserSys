// =============================================================================
// DREAM-C's tracking logic, without any simulator types
// =============================================================================
//
// The DREAM-Counter-Table (DCT), the grouping function, the gradual table reset
// and the rate limit of Taneja & Qureshi, "DREAM: Enabling Low-Overhead
// Rowhammer Mitigation via Directed Refresh Management", ISCA '25 (Sec. 5 and
// Sec. 6.3). It is a header of plain C++ so that a test can feed it activation
// sequences directly (tests/test_dream_tracker.py); the Ramulator2 plugin in
// dream.cpp only adapts simulator requests to it.
//
// A "rank" here is what the paper calls a sub-channel: 32 banks that one
// DRFMab mitigates together, one row per bank.
// =============================================================================

#pragma once

#include <cstdint>
#include <deque>
#include <random>
#include <stdexcept>
#include <utility>
#include <vector>

namespace Ramulator {

class DreamTracker {
  public:
    enum class Grouping { Random, SetAssoc };
    enum class Action { None, Mitigate, Skip };

    struct Config {
      int      ranks             = 2;
      int      banks_per_rank    = 32;
      int      rows_per_bank     = 65536;
      int      threshold         = 40;  // T_TH
      int      vertical_sharing  = 1;   // k: rows per bank in one gang
      Grouping grouping          = Grouping::Random;
      int      seed              = 42;
      int      rmaq_entries      = 18;  // 0 disables the rate limit
      long     rmaq_age_clk      = 0;   // two tREFI
      long     clk_per_entry_reset = 1; // one entry per rank this often
    };

    struct Result {
      int    index;   // DCT entry the ACT was counted in
      int    count;   // the entry's value before this ACT
      Action action;
    };

    explicit DreamTracker(const Config& cfg) : m_cfg(cfg) {
      if (cfg.threshold <= 0 || cfg.vertical_sharing <= 0
          || cfg.rows_per_bank % cfg.vertical_sharing != 0) {
        throw std::invalid_argument("DreamTracker: bad threshold or sharing");
      }
      m_entries = cfg.rows_per_bank / cfg.vertical_sharing;
      m_dct.assign(cfg.ranks, std::vector<int>(m_entries, 0));
      m_cursor.assign(cfg.ranks, 0);
      m_rmaq.assign(cfg.ranks, {});

      // std::mt19937_64 and an explicit modulo, not uniform_int_distribution:
      // the latter's mapping is implementation-defined, and the guest's mask
      // replicator (rowhammer-side.cc) must draw the same numbers. Segment 0
      // of every bank is drawn first so that k=1 keeps that sequence.
      std::mt19937_64 rng((uint64_t) cfg.seed);
      m_mask.assign(cfg.ranks, std::vector<std::vector<int>>(
          cfg.banks_per_rank, std::vector<int>(cfg.vertical_sharing, 0)));
      for (int r = 0; r < cfg.ranks; r++) {
        for (int b = 0; b < cfg.banks_per_rank; b++) {
          m_mask[r][b][0] = (int) (rng() % (uint64_t) m_entries);
        }
      }
      for (int r = 0; r < cfg.ranks; r++) {
        for (int b = 0; b < cfg.banks_per_rank; b++) {
          for (int s = 1; s < cfg.vertical_sharing; s++) {
            int mask;
            bool unique;
            do {
              mask = (int) (rng() % (uint64_t) m_entries);
              unique = true;
              for (int t = 0; t < s; t++) unique = unique && m_mask[r][b][t] != mask;
            } while (!unique);
            m_mask[r][b][s] = mask;
          }
        }
      }
    }

    int entries() const { return m_entries; }
    int mask(int rank, int bank, int segment = 0) const {
      return m_mask[rank][bank][segment];
    }
    int count(int rank, int index) const { return m_dct[rank][index]; }

    // The DCT entry a row of a bank is counted in. With vertical sharing, a
    // bank's rows are split into k segments of "entries" rows, each with its
    // own mask, so a gang holds k randomly placed rows of every bank.
    int index(int rank, int bank, int row) const {
      int low = row % m_entries;
      if (m_cfg.grouping == Grouping::SetAssoc) return low;
      return low ^ m_mask[rank][bank][row / m_entries];
    }

    // The row of a bank that segment "segment" of the gang of table entry
    // "idx" holds: the inverse of index(). A DRFMab mitigates, in every bank, the
    // row of the gang's current segment.
    int gang_row(int rank, int bank, int segment, int idx) const {
      int low = m_cfg.grouping == Grouping::SetAssoc
                  ? idx
                  : idx ^ m_mask[rank][bank][segment];
      return segment * m_entries + low;
    }

    // Resets the entries that fall due by "clk": one per rank every
    // clk_per_entry_reset, cycling through the table. "on_reset" is called
    // with (rank, index, clk) for each.
    template <typename F>
    void advance(long clk, F on_reset) {
      while (clk - m_last_reset >= m_cfg.clk_per_entry_reset) {
        m_last_reset += m_cfg.clk_per_entry_reset;
        for (int r = 0; r < m_cfg.ranks; r++) {
          m_dct[r][m_cursor[r]] = 0;
          on_reset(r, m_cursor[r], clk);
          m_cursor[r] = (m_cursor[r] + 1) % m_entries;
        }
      }
    }
    void advance(long clk) { advance(clk, [](int, int, long) {}); }

    // Counts one activation (paper Sec. 5.4): a counter below T_TH is
    // incremented; a counter equal to T_TH triggers a mitigation round and
    // restarts at 1 (the activation that follows the DRFMab). The rate limit
    // (Sec. 6.3) turns a round for a group mitigated within two tREFI into a
    // skip, which still restarts the counter.
    Result activate(int rank, int bank, int row, long clk) {
      int idx = index(rank, bank, row);
      int& counter = m_dct[rank][idx];
      Result res{idx, counter, Action::None};
      if (counter < m_cfg.threshold) {
        counter++;
        return res;
      }
      res.action = rmaq_hit_or_insert(rank, idx, clk) ? Action::Skip
                                                      : Action::Mitigate;
      counter = 1;
      return res;
    }

  private:
    bool rmaq_hit_or_insert(int rank, int group, long clk) {
      if (m_cfg.rmaq_entries <= 0) return false;
      auto& q = m_rmaq[rank];
      while (!q.empty() && clk - q.front().second >= m_cfg.rmaq_age_clk) {
        q.pop_front();
      }
      for (const auto& e : q) {
        if (e.first == group) return true;
      }
      if ((int) q.size() >= m_cfg.rmaq_entries) q.pop_front();
      q.push_back({group, clk});
      return false;
    }

    Config m_cfg;
    int    m_entries = 0;
    long   m_last_reset = 0;
    std::vector<std::vector<int>> m_dct;
    std::vector<std::vector<std::vector<int>>> m_mask;
    std::vector<int> m_cursor;
    std::vector<std::deque<std::pair<int, long>>> m_rmaq;
};

}       // namespace Ramulator
