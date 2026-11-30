// =============================================================================
// DREAM-R's sampling and delayed-mitigation logic, without any simulator types
// =============================================================================
//
// Taneja & Qureshi, "DREAM: Enabling Low-Overhead Rowhammer Mitigation via
// Directed Refresh Management", ISCA '25, Sec. 4 and Appendix E (Listings 1
// and 2). A randomized tracker (PARA or MINT) samples activated rows into a
// per-bank DRFM Address Register (DAR). The DRFMsb that mitigates the DARs is
// delayed until a second row has to enter an occupied DAR, so that the other
// banks of the 8-bank group the command covers have valid DARs by then
// (Rowhammer-mitigation level parallelism, RLP). Active Target-Row Monitoring
// (ATM) counts activations to the sampled row and forces the DRFM when they
// exceed a threshold.
//
// A DRFMsb covers the banks with the same index in every bank group of a rank
// ("a group"). The header is plain C++ so that a test can feed it activation
// sequences directly (tests/test_dream_r_core.py); the Ramulator2 plugin in
// dream_r.cpp adapts simulator requests to it.
// =============================================================================

#pragma once

#include <cstdint>
#include <deque>
#include <random>
#include <stdexcept>
#include <utility>
#include <vector>

namespace Ramulator {

class DreamRCore {
  public:
    enum class Tracker { Para, Mint };
    enum class Reason { Sample, Atm, Window };

    struct Config {
      int     ranks            = 2;
      int     bank_groups      = 8;
      int     banks_per_group  = 4;   // a DRFMsb group has bank_groups banks
      Tracker tracker          = Tracker::Mint;
      int     para_p_inv       = 99;  // PARA samples with probability 1/para_p_inv
      int     mint_window      = 99;  // MINT's W
      int     atm_threshold    = 20;  // ATM-TH; more activations than this force a DRFM
      int     rmaq_entries     = 0;   // per bank; 0 disables the MINT rate limit
      long    rmaq_age_clk     = 0;   // two tREFI
      uint64_t seed            = 1;
    };

    // One DRFMsb the caller must issue: to the banks with index "group" of
    // every bank group of "rank".
    struct Drfm {
      int    rank;
      int    group;
      int    valid_dars;  // banks of the group that had a row in the DAR
      Reason reason;
      // The row each bank of the group had in its DAR (-1: none), by bank
      // within the rank, in the order of members(group).
      std::vector<std::pair<int, int>> rows;
    };

    // What one activation did. "sampled" is set when its row entered a DAR
    // (implicit sampling) or the MC-side register (MINT, DAR occupied).
    struct Outcome {
      std::vector<Drfm> drfm;
      bool sampled = false;
      bool to_mc_sar = false;
      bool skipped_by_rmaq = false;
      std::vector<std::pair<int, int>> explicit_samples;  // (bank, row) into a DAR
    };

    explicit DreamRCore(const Config& cfg) : m_cfg(cfg), m_rng(cfg.seed) {
      if (cfg.mint_window <= 0 || cfg.para_p_inv <= 0 || cfg.bank_groups <= 0) {
        throw std::invalid_argument("DreamRCore: bad window, probability or groups");
      }
      int banks = cfg.bank_groups * cfg.banks_per_group;
      m_bank.assign(cfg.ranks, std::vector<Bank>(banks));
      for (auto& rank : m_bank) {
        for (auto& b : rank) b.san = (int) (m_rng() % (uint64_t) cfg.mint_window);
      }
    }

    int banks_per_rank() const { return m_cfg.bank_groups * m_cfg.banks_per_group; }
    int group_of(int bank) const { return bank % m_cfg.banks_per_group; }
    bool dar_valid(int rank, int bank) const { return m_bank[rank][bank].dar_valid; }
    int dar_row(int rank, int bank) const { return m_bank[rank][bank].dar_row; }
    int atm_count(int rank, int bank) const { return m_bank[rank][bank].atm; }
    bool mc_sar_valid(int rank, int bank) const { return m_bank[rank][bank].sar_valid; }
    int window_position(int rank, int bank) const { return m_bank[rank][bank].can; }

    // Counts one activation of "row" in "bank" (the bank's index within the
    // rank: bank_group * banks_per_group + bank).
    Outcome activate(int rank, int bank, int row, long clk) {
      Outcome out;
      Bank& b = m_bank[rank][bank];

      // ATM: the sampled row has been activated more than ATM-TH times.
      if (b.dar_valid && b.dar_row == row) {
        if (++b.atm > m_cfg.atm_threshold) {
          fire(rank, group_of(bank), Reason::Atm, out);
        }
      }

      if (m_cfg.tracker == Tracker::Para) {
        if (m_rng() % (uint64_t) m_cfg.para_p_inv == 0) {
          // Listing 1: a DRFMsb first if the DAR is occupied, then sample.
          if (b.dar_valid) fire(rank, group_of(bank), Reason::Sample, out);
          fill_dar(rank, bank, row, clk);
          out.sampled = true;
        }
      } else {
        if (b.can == m_cfg.mint_window) {
          // A new window. If an activation was held back in MC-SAR, trigger
          // the DRFMsb, then sample every held row of the group into its DAR.
          b.san = (int) (m_rng() % (uint64_t) m_cfg.mint_window);
          b.can = 0;
          if (b.sar_valid) {
            fire(rank, group_of(bank), Reason::Window, out);
            for (int m : members(group_of(bank))) {
              Bank& other = m_bank[rank][m];
              if (other.sar_valid) {
                fill_dar(rank, m, other.sar_row, clk);
                out.explicit_samples.push_back({m, other.sar_row});
                other.sar_valid = false;
              }
            }
          }
        }
        if (b.can == b.san) {
          if (rmaq_hit(b, row, clk)) {
            out.skipped_by_rmaq = true;
          } else if (!b.dar_valid) {
            fill_dar(rank, bank, row, clk);
            out.sampled = true;
          } else {
            b.sar_valid = true;
            b.sar_row = row;
            out.to_mc_sar = true;
          }
        }
        b.can++;
      }
      return out;
    }

    std::vector<int> members(int group) const {
      std::vector<int> m;
      for (int g = 0; g < m_cfg.bank_groups; g++) {
        m.push_back(g * m_cfg.banks_per_group + group);
      }
      return m;
    }

  private:
    struct Bank {
      bool dar_valid = false;
      int  dar_row   = -1;
      int  atm       = 0;
      int  can       = 0;   // MINT: current activation number in the window
      int  san       = 0;   // MINT: selected activation number
      bool sar_valid = false;
      int  sar_row   = -1;
      std::deque<std::pair<int, long>> rmaq;  // (row, clock when sampled)
    };

    // Issues a DRFMsb for a group: every DAR of the group is mitigated and
    // becomes invalid, and ATM stops watching its row.
    void fire(int rank, int group, Reason reason, Outcome& out) {
      int valid = 0;
      std::vector<std::pair<int, int>> rows;
      for (int m : members(group)) {
        Bank& bank = m_bank[rank][m];
        if (bank.dar_valid) valid++;
        rows.push_back({m, bank.dar_valid ? bank.dar_row : -1});
        bank.dar_valid = false;
        bank.atm = 0;
      }
      out.drfm.push_back({rank, group, valid, reason, rows});
    }

    void fill_dar(int rank, int bank, int row, long clk) {
      Bank& b = m_bank[rank][bank];
      b.dar_valid = true;
      b.dar_row = row;
      b.atm = 0;
      if (m_cfg.tracker == Tracker::Mint && m_cfg.rmaq_entries > 0) {
        if ((int) b.rmaq.size() >= m_cfg.rmaq_entries) b.rmaq.pop_front();
        b.rmaq.push_back({row, clk});
      }
    }

    // True if the selected row was sampled within the last two tREFI, so its
    // sampling is skipped (paper Sec. 6.1).
    bool rmaq_hit(Bank& b, int row, long clk) {
      if (m_cfg.rmaq_entries <= 0) return false;
      while (!b.rmaq.empty() && clk - b.rmaq.front().second >= m_cfg.rmaq_age_clk) {
        b.rmaq.pop_front();
      }
      for (const auto& e : b.rmaq) {
        if (e.first == row) return true;
      }
      return false;
    }

    Config m_cfg;
    std::mt19937_64 m_rng;
    std::vector<std::vector<Bank>> m_bank;
};

}       // namespace Ramulator
