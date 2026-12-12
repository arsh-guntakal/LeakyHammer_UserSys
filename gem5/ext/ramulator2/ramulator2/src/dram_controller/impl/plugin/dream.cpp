// =============================================================================
// DREAM-C: DRFM-Aware Rowhammer Mitigation (counter-based variant)
// =============================================================================
//
// Faithful implementation of Taneja & Qureshi, "DREAM: Enabling Low-Overhead
// Rowhammer Mitigation via Directed Refresh Management", ISCA '25, §5.
//
// The counting logic lives in dream_tracker.h so that tests can drive it
// directly; this file adapts Ramulator2 requests to it and issues the DRFMab.
//
// HOW THIS DIFFERS FROM THE EARLIER PER-BANK STUB
// -----------------------------------------------
// The previous version of this file (pre-2026-04-25) kept independent counters
// per (bank, row_group) and increments only ever touched the bank that issued
// the ACT. That contradicts the paper, where DRFMab can mitigate one row from
// each of 32 banks of a sub-channel simultaneously, so a *single shared* DCT
// counter is reused across all 32 banks. The rewrite below brings the plugin
// in line with the paper. See §5.1 of AGENTS.md for the implications for
// LeakyHammer experiments.
//
// MAPPING THE PAPER'S NOMENCLATURE ONTO OUR RAMULATOR2 CONFIG
// -----------------------------------------------------------
// The paper assumes a DDR5 channel containing 2 sub-channels of 32 banks each.
// Our DDR5_16Gb_x8 preset has BG=8 × BA=4 = 32 banks per rank, and the rest
// of the system uses `channel: 1, rank: 2`. So:
//
//     1 sub-channel (in the paper's sense)  ==  1 rank (in our config)
//     32 banks per sub-channel              ==  32 banks per rank
//     128 K rows per bank                   ==  64 K rows per bank (DDR5_16Gb)
//
// This means we maintain one DCT *per rank* (== per sub-channel).
//
// PARAMETERS (see dream.yaml)
// ---------------------------
//   threshold         T_TH from the paper. The paper sets T_TH = T_RH/2 to
//                     handle the "table reset" race safely (§5.3).
//   vertical_sharing  k from the paper §5.5. k=1 -> gang of 32 rows, k=2 -> 64,
//                     k=4 -> 128, k=8 -> 256. The DCT shrinks by k and the
//                     plugin issues k DRFMab back-to-back on a threshold hit.
//   grouping          'random' (default, paper §5.2) -> idx = row XOR mask[bank]
//                     'set_assoc'                    -> idx = row
//   reset_period_ns   tREFW (default 32 ms, the paper's value). Used to compute
//                     the spacing of the gradual reset (paper §5.4: every entry
//                     is reset once per tREFW, a few entries per REF).
//   rmaq_entries      Size of the Recent-Mitigated-Address Queue that enforces
//                     the DRFM rate limit (paper §6.3: 18 entries per
//                     sub-channel, holding group IDs; a group mitigated within
//                     the last two tREFI is not mitigated again). 0 disables it.
//   audit_trace_ns    Every this many ns, print the highest count any row has (the
//                     auditor's "MAXROW" line); 0 prints nothing.
//   seed              Determinism for the per-bank XOR masks.
//   debug             Print verbose threshold-hit / config messages.
//   gang_size         Back-compat alias from the old YAML. We just sanity-check
//                     it equals 32 * vertical_sharing and otherwise ignore it.
//
// WHAT WE INTENTIONALLY OMIT
// --------------------------
// Before each DRFMab, the paper has the MC issue 32 ACT+Pre+S commands to
// populate the DAR of every bank. We don't issue them: the DDR5-VRR DRAM impl
// accounts for the 280 ns rank-wide DRFMab stall plus the `RFM: DRFM_sample_ns`
// parameter (131 ns in dream.yaml, 411 ns per round as in the paper), which is
// the only effect a LeakyHammer attacker can observe through latency.
// If you ever need the DAR-populating overhead, inject those ACT+Pre+S
// transactions through `m_ctrl->priority_send(...)` before the DRFMab.
//
// =============================================================================

#include <algorithm>
#include <string>
#include <vector>

#include "base/base.h"
#include "dram_controller/controller.h"
#include "dram_controller/plugin.h"
#include "dram_controller/impl/plugin/dream_tracker.h"
#include "dram_controller/impl/plugin/rh_audit.h"

namespace Ramulator {

class DREAM : public IControllerPlugin, public Implementation {
  RAMULATOR_REGISTER_IMPLEMENTATION(IControllerPlugin, DREAM, "DREAM",
                                    "DREAM-C Rowhammer Mitigation (cross-bank shared DCT, paper-accurate).")

  private:
    IDRAMController* m_ctrl = nullptr;
    IDRAM*           m_dram = nullptr;

    long m_clk = -1;

    DreamTracker::Config m_cfg;
    std::unique_ptr<DreamTracker> m_tracker;
    int  m_reset_period_ns = -1;
    bool m_is_debug        = false;

    // Counted by the plugin itself, so a test can check the debug log against
    // numbers that guest output cannot cut in half.
    size_t s_num_acts       = 0;
    size_t s_num_mitigation = 0;
    size_t s_num_drfm       = 0;
    size_t s_num_skips      = 0;
    // An audit independent of the tracker: the most activations a row received
    // between mitigations of it (a DRFMab mitigates its whole gang), and the
    // most a victim row's two neighbors received.
    size_t s_audit_max_row    = 0;
    size_t s_audit_max_victim = 0;
    size_t s_audit_at_mitigation = 0;

    std::unique_ptr<RhAudit> m_audit;
    int m_DRFMab_cmd_id = -1;
    long m_window_clk = 0;
    long m_audit_trace_ns  = 0;
    long m_audit_trace_clk = 0;
    int  m_interval_peak   = 0;
    int m_DRFMab_req_id = -1;
    int m_rank_level = -1;
    int m_bank_level = -1;
    int m_row_level  = -1;

  public:
    void init() override {
      m_cfg.threshold        = param<int>("threshold").required();
      m_cfg.vertical_sharing = param<int>("vertical_sharing").default_val(1);
      m_reset_period_ns      = param<int>("reset_period_ns").default_val(32000000);
      m_cfg.seed             = param<int>("seed").default_val(42);
      m_cfg.rmaq_entries     = param<int>("rmaq_entries").default_val(18);
      m_is_debug             = param<bool>("debug").default_val(false);
      m_audit_trace_ns       = param<int>("audit_trace_ns").default_val(0);

      std::string g = param<std::string>("grouping").default_val(std::string("random"));
      if (g == "random" || g == "Random" || g == "RANDOM") {
        m_cfg.grouping = DreamTracker::Grouping::Random;
      } else if (g == "set_assoc" || g == "SetAssoc" || g == "set-assoc"
                 || g == "set_associative" || g == "SET_ASSOC") {
        m_cfg.grouping = DreamTracker::Grouping::SetAssoc;
      } else {
        throw ConfigurationError(
            "DREAM: unknown grouping '{}'. Use 'random' or 'set_assoc'.", g);
      }

      // Back-compat alias from the old YAML: gang_size = 32 * vertical_sharing.
      int gang_size = param<int>("gang_size").default_val(-1);
      if (gang_size > 0 && gang_size != 32 * m_cfg.vertical_sharing) {
        std::cout << "[Ramulator::DREAM] WARNING: gang_size=" << gang_size
                  << " disagrees with 32 * vertical_sharing="
                  << (32 * m_cfg.vertical_sharing)
                  << ". Trusting vertical_sharing." << std::endl;
      }

      if (m_cfg.threshold <= 0) {
        throw ConfigurationError("DREAM: threshold must be > 0 (got {}).",
                                 m_cfg.threshold);
      }
      if (m_cfg.vertical_sharing <= 0) {
        throw ConfigurationError("DREAM: vertical_sharing must be > 0 (got {}).",
                                 m_cfg.vertical_sharing);
      }
    };

    void setup(IFrontEnd* /*frontend*/, IMemorySystem* /*memory_system*/) override {
      m_ctrl = cast_parent<IDRAMController>();
      m_dram = m_ctrl->m_dram;

      if (!m_dram->m_commands.contains("DRFMab")) {
        throw ConfigurationError(
            "DREAM is not compatible with a DRAM impl that lacks DRFMab. "
            "Use DDR5-VRR or another DDR5 impl that exposes DRFMab.");
      }
      m_DRFMab_req_id = m_dram->m_requests("directed-rfm");
      m_DRFMab_cmd_id = m_dram->m_commands("DRFMab");

      m_rank_level = m_dram->m_levels("rank");
      m_bank_level = m_dram->m_levels("bank");
      m_row_level  = m_dram->m_levels("row");

      m_cfg.ranks          = m_dram->get_level_size("rank");
      m_cfg.banks_per_rank = (m_dram->get_level_size("bankgroup") == -1)
                               ? m_dram->get_level_size("bank")
                               : m_dram->get_level_size("bankgroup")
                                   * m_dram->get_level_size("bank");
      m_cfg.rows_per_bank  = m_dram->get_level_size("row");
      if (m_cfg.rows_per_bank % m_cfg.vertical_sharing != 0) {
        throw ConfigurationError(
            "DREAM: vertical_sharing ({}) must divide num_rows_per_bank ({}).",
            m_cfg.vertical_sharing, m_cfg.rows_per_bank);
      }
      int entries = m_cfg.rows_per_bank / m_cfg.vertical_sharing;

      // Every entry is reset once per reset period, spread evenly (paper
      // Sec. 5.4), and a group is not mitigated twice within two tREFI.
      long reset_period_clk = (long) m_reset_period_ns * 1000L
                              / m_dram->m_timing_vals("tCK_ps");
      m_cfg.clk_per_entry_reset = std::max(1L, reset_period_clk / (long) entries);
      m_cfg.rmaq_age_clk = 2L * m_dram->m_timing_vals("nREFI");

      m_tracker = std::make_unique<DreamTracker>(m_cfg);

      register_stat(s_num_acts).name("dream_num_acts");
      register_stat(s_num_mitigation).name("dream_num_mitigation");
      register_stat(s_num_drfm).name("dream_num_drfm");
      register_stat(s_num_skips).name("dream_num_skips");
      register_stat(s_audit_max_row).name("dream_audit_max_row");
      register_stat(s_audit_max_victim).name("dream_audit_max_victim");
      register_stat(s_audit_at_mitigation).name("dream_audit_at_mitigation");
      m_audit = std::make_unique<RhAudit>(m_cfg.ranks * m_cfg.banks_per_rank);
      m_window_clk = (long) m_reset_period_ns * 1000L / m_dram->m_timing_vals("tCK_ps");
      m_audit_trace_clk = m_audit_trace_ns * 1000L / m_dram->m_timing_vals("tCK_ps");

      // Always printed (not gated on debug) so guest-side runs can be checked
      // against the simulator's view of the random grouping.
      std::cout << "[Ramulator::DREAM] random_masks (seed=" << m_cfg.seed
                << ", num_entries=" << entries << "):" << std::endl;
      for (int r = 0; r < m_cfg.ranks; r++) {
        std::cout << "[Ramulator::DREAM]   rank=" << r << ":";
        for (int b = 0; b < m_cfg.banks_per_rank; b++) {
          std::cout << " " << m_tracker->mask(r, b);
        }
        std::cout << std::endl;
      }

      if (m_is_debug) {
        std::cout << "[Ramulator::DREAM] config: "
                  << "grouping="
                  << (m_cfg.grouping == DreamTracker::Grouping::Random
                        ? "random" : "set_assoc")
                  << " threshold=" << m_cfg.threshold
                  << " vertical_sharing=" << m_cfg.vertical_sharing
                  << " ranks(=sub-channels)=" << m_cfg.ranks
                  << " banks_per_subch=" << m_cfg.banks_per_rank
                  << " dct_entries_per_subch=" << entries
                  << " reset_period_ns=" << m_reset_period_ns
                  << " rmaq_entries=" << m_cfg.rmaq_entries
                  << " rmaq_age_clk=" << m_cfg.rmaq_age_clk
                  << " tck_ps=" << m_dram->m_timing_vals("tCK_ps")
                  << " ndrfmab=" << m_dram->m_timing_vals("nDRFMab")
                  << " clk_per_entry_reset=" << m_cfg.clk_per_entry_reset
                  << " seed=" << m_cfg.seed
                  << std::endl;
      }
    };

    void update(bool request_found, ReqBuffer::iterator& req_it) override {
      m_clk++;

      m_tracker->advance(m_clk, [this](int rank, int idx, long clk) {
        if (m_is_debug) {
          std::cout << "[Ramulator::DREAM] RESET rank=" << rank
                    << " idx=" << idx << " clk=" << clk << std::endl;
        }
      });

      if (m_window_clk > 0 && m_clk % m_window_clk == 0) {
        m_audit->new_window();
        m_interval_peak = 0;
      }
      if (m_audit_trace_clk > 0 && m_clk % m_audit_trace_clk == 0) {
        std::cout << "[Ramulator::DREAM] MAXROW clk=" << m_clk
                  << " cur=" << m_audit->current_max()
                  << " peak=" << m_interval_peak << std::endl;
        m_interval_peak = m_audit->current_max();
      }

      if (!request_found) return;

      // A DRFMab, as it issues, mitigates one row of every bank of the rank: the
      // member of the gang its round named (table entry and segment).
      if (req_it->command == m_DRFMab_cmd_id) {
        int rank = req_it->addr_vec[m_rank_level];
        for (int bank = 0; bank < m_cfg.banks_per_rank; bank++) {
          m_audit->mitigate(rank * m_cfg.banks_per_rank + bank,
                            m_tracker->gang_row(rank, bank, req_it->scratchpad[1],
                                                req_it->scratchpad[0]));
        }
        s_audit_at_mitigation = m_audit->max_row_at_mitigation();
        return;
      }

      // Only row-opening commands at row scope (ACT) are counted.
      if (!(m_dram->m_command_meta(req_it->command).is_opening
            && m_dram->m_command_scopes(req_it->command) == m_row_level)) {
        return;
      }

      // DDR5 levels: channel, rank, bankgroup, bank, row, column. The bank
      // within the rank flattens (bankgroup, bank).
      int rank = req_it->addr_vec[m_rank_level];
      int bank_in_rank = req_it->addr_vec[m_bank_level];
      int accumulated  = 1;
      for (int i = m_bank_level - 1; i > m_rank_level; i--) {
        accumulated *= m_dram->m_organization.count[i + 1];
        bank_in_rank += req_it->addr_vec[i] * accumulated;
      }
      int row = req_it->addr_vec[m_row_level];

      auto res = m_tracker->activate(rank, bank_in_rank, row, m_clk);
      s_num_acts++;
      m_audit->activate(rank * m_cfg.banks_per_rank + bank_in_rank, row);
      s_audit_max_row = m_audit->max_row();
      s_audit_max_victim = m_audit->max_victim();
      m_interval_peak = std::max(m_interval_peak, m_audit->current_max());
      if (m_is_debug) {
        std::cout << "[Ramulator::DREAM] ACT rank=" << rank
                  << " bank=" << bank_in_rank << " row=" << row
                  << " idx=" << res.index << " count=" << res.count
                  << " clk=" << m_clk << std::endl;
      }
      if (res.action == DreamTracker::Action::None) return;

      bool skipped = res.action == DreamTracker::Action::Skip;
      if (skipped) s_num_skips++; else s_num_mitigation++;
      if (m_is_debug) {
        std::cout << "[Ramulator::DREAM] "
                  << (skipped ? "RMAQ skip:" : "T_TH hit:")
                  << " rank=" << rank << " bank_in_rank=" << bank_in_rank
                  << " row=" << row << " dct_idx=" << res.index
                  << " clk=" << m_clk;
        if (!skipped) {
          std::cout << " -> issuing " << m_cfg.vertical_sharing << " DRFMab";
        }
        std::cout << std::endl;
      }

      // Vertical sharing (paper Sec. 5.5): a gang of 32k rows is mitigated by
      // k back-to-back DRFMab commands; k=1 is the Sec. 5.4 case.
      if (!skipped) {
        for (int k = 0; k < m_cfg.vertical_sharing; k++) {
          Request drfm_req(req_it->addr_vec, m_DRFMab_req_id);
          drfm_req.scratchpad[0] = res.index;
          drfm_req.scratchpad[1] = k;
          if (!m_ctrl->priority_send(drfm_req)) {
            throw std::runtime_error("DREAM: could not queue a DRFMab");
          }
          s_num_drfm++;
        }
      }
    }
};

}       // namespace Ramulator
