// =============================================================================
// DREAM-R: delayed DRFMsb for randomized trackers (PARA or MINT)
// =============================================================================
//
// Taneja & Qureshi, "DREAM: Enabling Low-Overhead Rowhammer Mitigation via
// Directed Refresh Management", ISCA '25, Sec. 4 and Appendix E. The logic is
// in dream_r_core.h so that tests can drive it directly; this file adapts
// Ramulator2 requests to it and issues the DRFMsb commands.
//
// A DRFMsb of the paper mitigates the banks with the same index in all bank
// groups of a rank. The DDR5-VRR model's DRFMsb blocks one bank, so a round
// sends one DRFMsb per bank group, back to back.
//
// PARAMETERS (see dream_r.yaml)
//   tracker         "para" or "mint".
//   trh             The Rowhammer threshold to tolerate (default 2000). With ATM
//                   the paper uses p = 1/99 and W = 99 at 2000; the
//                   rule is trh / 20 - 1, used unless para_p_inv / mint_window
//                   is set (-1 derives it).
//   atm_threshold   ATM-TH (default 20): more activations to a sampled row
//                   than this force a DRFMsb.
//   rmaq_entries    MINT's rate-limit queue per bank (Sec. 6.1: 2, 3 or 6 for
//                   W of 25, 50 or 100). -1 picks that rule, 0 disables it.
//   audit_trace_ns  Every this many ns, print the highest count any row has
//                   (the auditor's "MAXROW" line); 0 prints nothing.
//   audit_window_ns Every this many ns, forget the auditor's counts, as a
//                   refresh window does; 0 never does.
//   seed, debug.
//
// WHAT WE INTENTIONALLY OMIT
//   The Pre+S commands that write the DAR at row closure, and the dummy ACT +
//   Pre+S of MINT's explicit sampling, are not issued: a row enters the DAR
//   when its ACT is seen, and the DRFMsb follows the ACT that triggers it
//   instead of preceding it. The DRFMsb's own stall (240 ns) is modelled.
// =============================================================================

#include <algorithm>
#include <memory>
#include <string>
#include <vector>

#include "base/base.h"
#include "dram_controller/controller.h"
#include "dram_controller/plugin.h"
#include "dram_controller/impl/plugin/dream_r_core.h"
#include "dram_controller/impl/plugin/rh_audit.h"

namespace Ramulator {

class DREAMR : public IControllerPlugin, public Implementation {
  RAMULATOR_REGISTER_IMPLEMENTATION(IControllerPlugin, DREAMR, "DREAMR",
                                    "DREAM-R delayed DRFMsb for PARA / MINT.")

  private:
    IDRAMController* m_ctrl = nullptr;
    IDRAM*           m_dram = nullptr;

    long m_clk = -1;

    DreamRCore::Config m_cfg;
    std::unique_ptr<DreamRCore> m_core;
    bool m_is_debug = false;

    std::unique_ptr<RhAudit> m_audit;
    long m_audit_trace_ns  = 0;
    long m_audit_window_ns = 0;
    long m_audit_trace_clk  = 0;
    long m_audit_window_clk = 0;
    int  m_interval_peak = 0;
    int m_DRFMsb_cmd_id = -1;
    int m_DRFMsb_req_id = -1;
    int m_rank_level = -1;
    int m_bg_level   = -1;
    int m_bank_level = -1;
    int m_row_level  = -1;

    // Counted by the plugin itself, so tests can check the debug log against
    // numbers that guest output cannot cut in half.
    size_t s_num_acts       = 0;
    size_t s_num_samples    = 0;   // rows that entered a DAR or an MC-SAR
    size_t s_num_rounds     = 0;   // DRFMsb rounds (one per group)
    size_t s_num_drfm       = 0;   // DRFMsb commands queued
    size_t s_valid_dars     = 0;   // sum of valid DARs over rounds (RLP)
    size_t s_atm_rounds     = 0;
    size_t s_window_rounds  = 0;
    size_t s_sample_rounds  = 0;
    size_t s_rmaq_skips     = 0;
    // An audit independent of the tracker: the most activations a row received
    // between mitigations of it (a DRFMsb mitigates each bank's DAR row).
    size_t s_audit_max_row    = 0;
    size_t s_audit_max_victim = 0;
    size_t s_audit_at_mitigation = 0;

  public:
    void init() override {
      std::string t = param<std::string>("tracker").default_val(std::string("mint"));
      if (t == "mint" || t == "MINT") {
        m_cfg.tracker = DreamRCore::Tracker::Mint;
      } else if (t == "para" || t == "PARA") {
        m_cfg.tracker = DreamRCore::Tracker::Para;
      } else {
        throw ConfigurationError("DREAMR: unknown tracker '{}'. Use 'para' or 'mint'.", t);
      }
      int trh = param<int>("trh").default_val(2000);
      int derived = std::max(1, trh / 20 - 1);
      m_cfg.para_p_inv    = param<int>("para_p_inv").default_val(-1);
      m_cfg.mint_window   = param<int>("mint_window").default_val(-1);
      if (m_cfg.para_p_inv <= 0)  m_cfg.para_p_inv  = derived;
      if (m_cfg.mint_window <= 0) m_cfg.mint_window = derived;
      m_cfg.atm_threshold = param<int>("atm_threshold").default_val(20);
      m_cfg.rmaq_entries  = param<int>("rmaq_entries").default_val(-1);
      m_cfg.seed          = (uint64_t) param<int>("seed").default_val(1);
      m_is_debug          = param<bool>("debug").default_val(false);
      m_audit_trace_ns    = param<int>("audit_trace_ns").default_val(0);
      m_audit_window_ns   = param<int>("audit_window_ns").default_val(0);

      if (m_cfg.rmaq_entries < 0) {
        m_cfg.rmaq_entries = (m_cfg.tracker == DreamRCore::Tracker::Para) ? 0
                           : (m_cfg.mint_window <= 25 ? 2
                              : (m_cfg.mint_window <= 50 ? 3 : 6));
      }
    };

    void setup(IFrontEnd* /*frontend*/, IMemorySystem* /*memory_system*/) override {
      m_ctrl = cast_parent<IDRAMController>();
      m_dram = m_ctrl->m_dram;

      if (!m_dram->m_commands.contains("DRFMsb")) {
        throw ConfigurationError(
            "DREAMR needs a DRAM impl with DRFMsb. Use DDR5-VRR.");
      }
      m_DRFMsb_req_id = m_dram->m_requests("same-bank-directed-rfm");
      m_DRFMsb_cmd_id = m_dram->m_commands("DRFMsb");

      m_rank_level = m_dram->m_levels("rank");
      m_bg_level   = m_dram->m_levels("bankgroup");
      m_bank_level = m_dram->m_levels("bank");
      m_row_level  = m_dram->m_levels("row");

      m_cfg.ranks           = m_dram->get_level_size("rank");
      m_cfg.bank_groups     = m_dram->get_level_size("bankgroup");
      m_cfg.banks_per_group = m_dram->get_level_size("bank");
      m_cfg.rmaq_age_clk    = 2L * m_dram->m_timing_vals("nREFI");

      m_core = std::make_unique<DreamRCore>(m_cfg);

      register_stat(s_num_acts).name("dream_r_num_acts");
      register_stat(s_num_samples).name("dream_r_num_samples");
      register_stat(s_num_rounds).name("dream_r_num_rounds");
      register_stat(s_num_drfm).name("dream_r_num_drfm");
      register_stat(s_valid_dars).name("dream_r_valid_dars");
      register_stat(s_atm_rounds).name("dream_r_atm_rounds");
      register_stat(s_window_rounds).name("dream_r_window_rounds");
      register_stat(s_sample_rounds).name("dream_r_sample_rounds");
      register_stat(s_rmaq_skips).name("dream_r_rmaq_skips");
      register_stat(s_audit_max_row).name("dream_r_audit_max_row");
      register_stat(s_audit_max_victim).name("dream_r_audit_max_victim");
      register_stat(s_audit_at_mitigation).name("dream_r_audit_at_mitigation");
      long tck_ps = m_dram->m_timing_vals("tCK_ps");
      m_audit_trace_clk  = m_audit_trace_ns * 1000 / tck_ps;
      m_audit_window_clk = m_audit_window_ns * 1000 / tck_ps;
      m_audit = std::make_unique<RhAudit>(m_cfg.ranks * m_cfg.bank_groups
                                          * m_cfg.banks_per_group);

      if (m_is_debug) {
        std::cout << "[Ramulator::DREAMR] config: tracker="
                  << (m_cfg.tracker == DreamRCore::Tracker::Para ? "para" : "mint")
                  << " para_p_inv=" << m_cfg.para_p_inv
                  << " mint_window=" << m_cfg.mint_window
                  << " atm_threshold=" << m_cfg.atm_threshold
                  << " rmaq_entries=" << m_cfg.rmaq_entries
                  << " rmaq_age_clk=" << m_cfg.rmaq_age_clk
                  << " ranks=" << m_cfg.ranks
                  << " bank_groups=" << m_cfg.bank_groups
                  << " banks_per_group=" << m_cfg.banks_per_group
                  << " tck_ps=" << m_dram->m_timing_vals("tCK_ps")
                  << " ndrfmsb=" << m_dram->m_timing_vals("nDRFMsb")
                  << " seed=" << m_cfg.seed << std::endl;
      }
    };

    void update(bool request_found, ReqBuffer::iterator& req_it) override {
      m_clk++;
      if (m_audit_window_clk > 0 && m_clk % m_audit_window_clk == 0) {
        m_audit->new_window();
        m_interval_peak = 0;
      }
      if (m_audit_trace_clk > 0 && m_clk % m_audit_trace_clk == 0) {
        std::cout << "[Ramulator::DREAMR] MAXROW clk=" << m_clk
                  << " cur=" << m_audit->current_max()
                  << " peak=" << m_interval_peak << std::endl;
        m_interval_peak = m_audit->current_max();
      }
      if (!request_found) return;

      // A DRFMsb, as it issues to a bank, mitigates the row in that bank's DAR
      // (carried in the request when the round was decided).
      if (req_it->command == m_DRFMsb_cmd_id) {
        int rank = req_it->addr_vec[m_rank_level];
        int bank = req_it->addr_vec[m_bg_level] * m_cfg.banks_per_group
                   + req_it->addr_vec[m_bank_level];
        if (req_it->scratchpad[0] >= 0) {
          m_audit->mitigate(rank * m_cfg.bank_groups * m_cfg.banks_per_group + bank,
                            req_it->scratchpad[0]);
          s_audit_at_mitigation = m_audit->max_row_at_mitigation();
        }
        return;
      }

      // Only row-opening commands at row scope (ACT) are counted.
      if (!(m_dram->m_command_meta(req_it->command).is_opening
            && m_dram->m_command_scopes(req_it->command) == m_row_level)) {
        return;
      }

      int rank = req_it->addr_vec[m_rank_level];
      int bank = req_it->addr_vec[m_bg_level] * m_cfg.banks_per_group
                 + req_it->addr_vec[m_bank_level];
      int row  = req_it->addr_vec[m_row_level];

      auto out = m_core->activate(rank, bank, row, m_clk);
      s_num_acts++;
      m_audit->activate(rank * m_cfg.bank_groups * m_cfg.banks_per_group + bank, row);
      s_audit_max_row = m_audit->max_row();
      s_audit_max_victim = m_audit->max_victim();
      m_interval_peak = std::max(m_interval_peak, m_audit->current_max());
      if (m_is_debug) {
        std::cout << "[Ramulator::DREAMR] ACT rank=" << rank << " bank=" << bank
                  << " row=" << row << " clk=" << m_clk << std::endl;
      }
      if (out.skipped_by_rmaq) {
        s_rmaq_skips++;
        if (m_is_debug) {
          std::cout << "[Ramulator::DREAMR] RMAQ skip rank=" << rank << " bank=" << bank
                    << " row=" << row << " clk=" << m_clk << std::endl;
        }
      }

      // A DRFMsb round comes before the sampling it makes room for.
      for (const auto& d : out.drfm) {
        s_num_rounds++;
        s_valid_dars += d.valid_dars;
        const char* why = d.reason == DreamRCore::Reason::Atm ? "atm"
                        : d.reason == DreamRCore::Reason::Window ? "window" : "sample";
        (d.reason == DreamRCore::Reason::Atm ? s_atm_rounds
         : d.reason == DreamRCore::Reason::Window ? s_window_rounds : s_sample_rounds)++;
        if (m_is_debug) {
          std::cout << "[Ramulator::DREAMR] DRFM rank=" << d.rank << " group=" << d.group
                    << " reason=" << why << " valid=" << d.valid_dars
                    << " clk=" << m_clk << std::endl;
        }
        for (int bg = 0; bg < m_cfg.bank_groups; bg++) {
          AddrVec_t av = req_it->addr_vec;
          av[m_rank_level] = d.rank;
          av[m_bg_level]   = bg;
          av[m_bank_level] = d.group;
          Request drfm_req(av, m_DRFMsb_req_id);
          drfm_req.scratchpad[0] = d.rows[bg].second;
          if (!m_ctrl->priority_send(drfm_req)) {
            throw std::runtime_error("DREAMR: could not queue a DRFMsb");
          }
          s_num_drfm++;
        }
      }
      // Explicit samples come before the selection of the same activation.
      for (const auto& e : out.explicit_samples) {
        s_num_samples++;
        if (m_is_debug) {
          std::cout << "[Ramulator::DREAMR] SAMPLE rank=" << rank << " bank=" << e.first
                    << " row=" << e.second << " kind=explicit clk=" << m_clk << std::endl;
        }
      }
      if (out.sampled || out.to_mc_sar) {
        s_num_samples++;
        if (m_is_debug) {
          std::cout << "[Ramulator::DREAMR] SAMPLE rank=" << rank << " bank=" << bank
                    << " row=" << row << " kind=" << (out.to_mc_sar ? "mcsar" : "implicit")
                    << " clk=" << m_clk << std::endl;
        }
      }
    }
};

}       // namespace Ramulator
