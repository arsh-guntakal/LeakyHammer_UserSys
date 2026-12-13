// =============================================================================
// A passive RowHammer auditor: how many activations did a row get unmitigated?
// =============================================================================
//
// A defense's job is to bound the activations a row receives before its
// neighbors are refreshed. This counts them, independently of the defense's
// own bookkeeping, from the activations the controller issues and the
// mitigations the defense performs, so a test can check the bound the paper
// claims (for example "no row reaches T_RH activations") against what a
// worst-case hammering program actually achieves in the simulator.
//
// For each (bank, row) it keeps the activations since the last mitigation of
// that row (the aggressor count). A victim row's exposure is the sum of the
// counts of its two neighbors (double-sided hammering). The header is plain
// C++ so that a test can drive it directly (tests/test_rh_audit.py).
// =============================================================================

#pragma once

#include <algorithm>
#include <map>
#include <unordered_map>
#include <vector>

namespace Ramulator {

class RhAudit {
  public:
    explicit RhAudit(int banks) : m_counts(banks) {}

    // One activation of a physical row.
    void activate(int bank, int row) {
      auto& counts = m_counts[bank];
      int c = ++counts[row];
      if (c > 1) forget(c - 1);
      m_rows_at[c]++;
      m_max_row = std::max(m_max_row, c);
      // Both neighbors of the row see the new activation.
      for (int victim : {row - 1, row + 1}) {
        if (victim < 0) continue;
        int exposure = exposure_of(bank, victim);
        m_max_victim = std::max(m_max_victim, exposure);
      }
      m_acts++;
    }

    // The defense mitigated this aggressor: its neighbors were refreshed (or,
    // for a swap, its activations stopped counting against them).
    void mitigate(int bank, int row) {
      auto it = m_counts[bank].find(row);
      if (it != m_counts[bank].end()) {
        m_row_at_mitigation = std::max(m_row_at_mitigation, it->second);
        if (it->second > 0) forget(it->second);
        it->second = 0;
      }
      m_mitigations++;
    }

    // A refresh window ended: every row's neighbors were refreshed.
    void new_window() {
      for (auto& bank : m_counts) bank.clear();
      m_rows_at.clear();
    }

    int count(int bank, int row) const {
      auto it = m_counts[bank].find(row);
      return it == m_counts[bank].end() ? 0 : it->second;
    }
    int exposure_of(int bank, int victim) const {
      return count(bank, victim - 1) + count(bank, victim + 1);
    }

    // The highest count any row has right now (it falls when that row is
    // mitigated), for drawing the count over time.
    int current_max() const {
      return m_rows_at.empty() ? 0 : m_rows_at.rbegin()->first;
    }

    // The largest number of activations any row had received unmitigated, and
    // the largest sum over a victim's two neighbors, at any time.
    int max_row() const { return m_max_row; }
    int max_victim() const { return m_max_victim; }
    // The largest count a row had when it was mitigated.
    int max_row_at_mitigation() const { return m_row_at_mitigation; }
    long acts() const { return m_acts; }
    long mitigations() const { return m_mitigations; }

  private:
    // A row left the count "c" (it was activated again or mitigated).
    void forget(int c) {
      auto it = m_rows_at.find(c);
      if (--it->second == 0) m_rows_at.erase(it);
    }

    std::vector<std::unordered_map<int, int>> m_counts;
    std::map<int, long> m_rows_at;  // count -> rows holding it
    int  m_max_row = 0;
    int  m_max_victim = 0;
    int  m_row_at_mitigation = 0;
    long m_acts = 0;
    long m_mitigations = 0;
};

}       // namespace Ramulator
