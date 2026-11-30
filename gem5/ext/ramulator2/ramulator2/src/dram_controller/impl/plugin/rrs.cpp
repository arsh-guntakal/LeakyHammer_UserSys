// =============================================================================
// RRS: Randomized Row-Swap
// =============================================================================
//
// Saileshwar, Wang, Qureshi and Nair, "Randomized Row-Swap: Mitigating Row
// Hammer by Breaking Spatial Correlation between Aggressor and Victim Rows",
// ASPLOS 2022. The logic (tracker, symmetric table, swap decisions) is in
// rrs_core.h so that tests can drive it directly; this file adapts Ramulator2
// requests to it, issues the data movement as priority requests and keeps the
// address mapper's table equal to the core's.
//
// PARAMETERS (see rrs.yaml)
//   num_hrt_entries  Tracker entries per bank (paper: ACTmax / T_S).
//   num_rit_entries  Table entries per bank, both directions (paper: four per
//                    tracker entry).
//   rss_threshold    T_S.
//   reset_period_ns  The epoch (tREFW).
//   debug.
// =============================================================================

#include <algorithm>
#include <memory>
#include <array>
#include <string>
#include <unordered_map>
#include <vector>

#include "base/base.h"
#include "dram_controller/controller.h"
#include "dram_controller/plugin.h"
#include "addr_mapper/impl/rit.h"
#include "dram_controller/impl/plugin/rh_audit.h"
#include "dram_controller/impl/plugin/rrs_core.h"

namespace Ramulator {

class RRS : public IControllerPlugin, public Implementation {
  RAMULATOR_REGISTER_IMPLEMENTATION(IControllerPlugin, RRS, "RRS", "Randomized Row-Swap.")

  private:
    IDRAM* m_dram = nullptr;
    LinearMapperBase_with_rit* m_addr_mapper = nullptr;

    RrsCore::Config m_cfg;
    std::unique_ptr<RrsCore> m_core;

    long m_clk = 0;
    int m_reset_period_ns = -1;
    long m_reset_period_clk = -1;
    bool m_is_debug = false;

    int m_RD_req_id = -1;
    int m_WR_req_id = -1;
    int m_rank_level = -1;
    int m_bank_level = -1;
    int m_row_level = -1;
    int m_col_level = -1;
    int m_banks_per_rank = -1;
    int m_num_cls = -1;
    int m_prefetch = -1;
    long m_needed_hrt = -1;

    // Requests the plugin sends for a swap carry this source id, so the tracker
    // does not count the activations they cause.
    static constexpr int k_swap_source_id = -2;
    // One episode is the swaps queued together; it ends when every column
    // command they queued has issued.
    long m_swap_start_clk = -1;
    long m_swap_last_clk = -1;
    int  m_swap_cols_queued = 0;
    int  m_swap_cols_done = 0;

    // What each row of the episode in progress saw: reads, writes and
    // activations of the swap's own traffic, as the replay checks them.
    std::unordered_map<long, std::array<int, 3>> m_io;
    // Rows inserted in the table this epoch, to check they unlock.
    std::vector<std::pair<int, int>> m_epoch_rows;
    std::unique_ptr<RhAudit> m_audit;

    // statistics
    size_t s_table_mismatches = 0;
    size_t s_audit_max_row = 0;
    size_t s_audit_max_victim = 0;
    size_t s_swap_acts = 0;
    int s_num_swaps = 0;
    int s_num_unswaps = 0;
    int s_num_reswaps = 0;

  public:
    void init() override {
      m_cfg.hrt_entries = param<int>("num_hrt_entries").required();
      m_cfg.rit_entries = param<int>("num_rit_entries").required();
      m_cfg.threshold = param<int>("rss_threshold").required();
      m_reset_period_ns = param<int>("reset_period_ns").required();
      m_is_debug = param<bool>("debug").default_val(false);
    };

    void setup(IFrontEnd* frontend, IMemorySystem* memory_system) override {
      m_ctrl = cast_parent<IDRAMController>();
      m_dram = m_ctrl->m_dram;
      m_addr_mapper = (LinearMapperBase_with_rit*) memory_system->get_ifce<IAddrMapper>();

      m_reset_period_clk = (long) m_reset_period_ns * 1000L / m_dram->m_timing_vals("tCK_ps");

      m_RD_req_id = m_dram->m_requests("read");
      m_WR_req_id = m_dram->m_requests("write");
      m_rank_level = m_dram->m_levels("rank");
      m_bank_level = m_dram->m_levels("bank");
      m_row_level = m_dram->m_levels("row");
      m_col_level = m_dram->m_levels("column");

      m_banks_per_rank = m_dram->get_level_size("bankgroup") == -1 ?
                         m_dram->get_level_size("bank") :
                         m_dram->get_level_size("bankgroup") * m_dram->get_level_size("bank");
      m_cfg.banks = m_dram->get_level_size("rank") * m_banks_per_rank;
      m_cfg.rows = m_dram->get_level_size("row");
      m_prefetch = m_dram->m_internal_prefetch_size;
      m_num_cls = m_dram->get_level_size("column") / m_prefetch;

      m_core = std::make_unique<RrsCore>(m_cfg);
      m_addr_mapper->init_rit(m_cfg.banks, m_cfg.rit_entries);
      m_audit = std::make_unique<RhAudit>(m_cfg.banks);

      // The paper sizes the tracker for the most activations a bank can see in
      // an epoch, W, divided by the swap threshold, and the table for two
      // tuples (four entries) per tracker entry.
      long max_acts = m_reset_period_clk / m_dram->m_timing_vals("nRC");
      m_needed_hrt = (max_acts + m_cfg.threshold - 1) / m_cfg.threshold;
      if (m_cfg.hrt_entries < m_needed_hrt || m_cfg.rit_entries < 4 * m_needed_hrt) {
        std::cout << "[Ramulator::RRS] WARNING: " << m_cfg.hrt_entries << " tracker and "
                  << m_cfg.rit_entries << " table entries are fewer than the " << m_needed_hrt
                  << " and " << 4 * m_needed_hrt << " that threshold " << m_cfg.threshold
                  << " needs for " << max_acts << " activations per epoch." << std::endl;
      }

      register_stat(s_num_swaps).name("rss_num_swaps");
      register_stat(s_num_unswaps).name("rss_num_unswaps");
      register_stat(s_num_reswaps).name("rss_num_reswaps");
      // The mapper's table and the core's must agree after every step.
      register_stat(s_table_mismatches).name("rss_table_mismatches");
      // An audit independent of the tracker: the most activations a physical row
      // received in an epoch (swap traffic included), and the swap traffic's own.
      register_stat(s_audit_max_row).name("rss_audit_max_row");
      register_stat(s_audit_max_victim).name("rss_audit_max_victim");
      register_stat(s_swap_acts).name("rss_swap_acts");

      if (m_is_debug) {
        std::cout << "[Ramulator::RRS] config: hrt_entries=" << m_cfg.hrt_entries
                  << " rit_entries=" << m_cfg.rit_entries
                  << " threshold=" << m_cfg.threshold
                  << " rows=" << m_cfg.rows
                  << " banks=" << m_cfg.banks
                  << " bursts_per_row=" << m_num_cls
                  << " reset_clk=" << m_reset_period_clk
                  << " needed_hrt=" << m_needed_hrt
                  << " tck_ps=" << m_dram->m_timing_vals("tCK_ps") << std::endl;
      }
    };

    void update(bool request_found, ReqBuffer::iterator& req_it) override {
      m_clk++;

      if (m_clk % m_reset_period_clk == 0) {
        m_core->new_epoch();
        m_addr_mapper->rit_unlock();
        for (const auto& r : m_epoch_rows) {
          if (m_addr_mapper->check_rit(r.first, r.second) != -1
              && m_addr_mapper->is_rit_locked(r.first, r.second)) {
            s_table_mismatches++;
          }
        }
        m_epoch_rows.clear();
        m_audit->new_window();
        if (m_is_debug) {
          std::cout << "[Ramulator::RRS] RESET clk=" << m_clk << std::endl;
        }
      }

      if (!request_found) return;

      bool opens = m_dram->m_command_meta(req_it->command).is_opening
                   && m_dram->m_command_scopes(req_it->command) == m_row_level;
      if (opens) {
        int b = flat_bank(req_it->addr_vec);
        int r = req_it->addr_vec[m_row_level];
        m_audit->activate(b, r);
        s_audit_max_row = m_audit->max_row();
        s_audit_max_victim = m_audit->max_victim();
        if (req_it->source_id == k_swap_source_id) {
          s_swap_acts++;
          m_io[(long) b * 131072L + r][2]++;
        }
      }

      if (req_it->source_id == k_swap_source_id) {
        if (m_dram->m_command_meta(req_it->command).is_accessing) {
          int b = flat_bank(req_it->addr_vec);
          int r = req_it->addr_vec[m_row_level];
          m_io[(long) b * 131072L + r][req_it->type_id == m_RD_req_id ? 0 : 1]++;
          m_swap_last_clk = m_clk;
          if (++m_swap_cols_done == m_swap_cols_queued) end_swap_episode();
        }
        return;
      }

      if (!(m_dram->m_command_meta(req_it->command).is_opening
            && m_dram->m_command_scopes(req_it->command) == m_row_level)) {
        return;
      }

      int bank = flat_bank(req_it->addr_vec);
      int row = req_it->addr_vec[m_row_level];
      // Read before the call: the table is symmetric, so the row's partner is
      // the row the program addressed.
      int partner = m_core->partner(bank, row);
      int hrt_row = partner == -1 ? row : partner;
      auto res = m_core->activate(bank, row);
      if (m_is_debug) {
        std::cout << "[Ramulator::RRS] ACT bank=" << bank << " row=" << hrt_row
                  << " phys=" << row << " count=" << res.count
                  << " spill=" << res.spill << " clk=" << m_clk << std::endl;
      }
      if (!res.triggered) return;

      for (const auto& step : res.steps) {
        switch (step.kind) {
          case RrsCore::Step::Swap:
            issue_swap(step.bank, step.a, step.b);
            break;
          case RrsCore::Step::Insert:
            if (m_is_debug) {
              std::cout << "[Ramulator::RRS] RIT-INSERT bank=" << step.bank << " a=" << step.a
                        << " b=" << step.b << " clk=" << m_clk << std::endl;
            }
            m_addr_mapper->rit_insert_entry(step.bank, step.a, step.b);
            m_epoch_rows.push_back({step.bank, step.a});
            m_epoch_rows.push_back({step.bank, step.b});
            break;
          case RrsCore::Step::Remove:
            if (m_is_debug) {
              std::cout << "[Ramulator::RRS] RIT-REMOVE bank=" << step.bank << " a=" << step.a
                        << " b=" << step.b << " clk=" << m_clk << std::endl;
            }
            m_addr_mapper->rit_remove_entry(step.bank, step.a, step.b);
            break;
        }
      }
      // The mapper's table must be the core's: the same size, and the same
      // partner for every row a step touched.
      for (const auto& step : res.steps) {
        if ((int) m_addr_mapper->m_row_indirection_table[step.bank].size()
            != m_core->table_size(step.bank)) {
          s_table_mismatches++;
        }
        for (int row : {step.a, step.b}) {
          if (m_addr_mapper->check_rit(step.bank, row)
              != m_core->partner(step.bank, row)) {
            s_table_mismatches++;
          }
        }
      }
      s_num_swaps = (int) m_core->swaps();
      s_num_unswaps = (int) m_core->unswaps();
      s_num_reswaps = (int) m_core->reswaps();
    }

  private:
    int flat_bank(const AddrVec_t& av) const {
      int bank = av[m_bank_level];
      int accumulated = 1;
      for (int i = m_bank_level - 1; i >= m_rank_level; i--) {
        accumulated *= m_dram->m_organization.count[i + 1];
        bank += av[i] * accumulated;
      }
      return bank;
    }

    // One swap of two rows through the channel, as a burst of reads then
    // writes that the controller serves ahead of everything else.
    void issue_swap(int bank, int a, int b) {
      if (m_swap_start_clk < 0) m_swap_start_clk = m_clk;
      m_swap_cols_queued += 4 * m_num_cls;
      if (m_is_debug) {
        std::cout << "[Ramulator::RRS] SWAP bank=" << bank << " src=" << a
                  << " dst=" << b << " clk=" << m_clk << std::endl;
      }
      AddrVec_t av(m_dram->m_levels.size(), -1);
      av[m_dram->m_levels("channel")] = 0;
      int rank = bank / m_banks_per_rank;
      int in_rank = bank % m_banks_per_rank;
      int per_group = m_dram->get_level_size("bank");
      av[m_rank_level] = rank;
      av[m_dram->m_levels("bankgroup")] = in_rank / per_group;
      av[m_bank_level] = in_rank % per_group;

      // Read both rows into the two buffers, then write each to the other's place.
      send_row(av, a, m_RD_req_id);
      send_row(av, b, m_RD_req_id);
      send_row(av, b, m_WR_req_id);
      send_row(av, a, m_WR_req_id);
    }

    void send_row(AddrVec_t av, int row, int req_id) {
      av[m_row_level] = row;
      for (int cl = 0; cl < m_num_cls; cl++) {
        av[m_col_level] = cl * m_prefetch;
        Request r(av, req_id);
        r.source_id = k_swap_source_id;
        if (!m_ctrl->priority_send(r)) {
          throw std::runtime_error("RRS: the priority queue is too small for a swap");
        }
      }
    }

    void end_swap_episode() {
      if (m_is_debug) {
        for (const auto& e : m_io) {
          std::cout << "[Ramulator::RRS] SWAP-IO bank=" << e.first / 131072L
                    << " row=" << e.first % 131072L << " rd=" << e.second[0]
                    << " wr=" << e.second[1] << " act=" << e.second[2] << std::endl;
        }
        std::cout << "[Ramulator::RRS] SWAP-END start=" << m_swap_start_clk
                  << " last=" << m_swap_last_clk << " cmds=" << m_swap_cols_done
                  << std::endl;
      }
      m_io.clear();
      m_swap_start_clk = -1;
      m_swap_cols_queued = 0;
      m_swap_cols_done = 0;
    }
};

}       // namespace Ramulator
