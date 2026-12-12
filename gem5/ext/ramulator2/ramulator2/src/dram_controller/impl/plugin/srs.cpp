// =============================================================================
// SRS: Scalable and Secure Row-Swap
// =============================================================================
//
// Woo, Saileshwar and Nair, "Scalable and Secure Row-Swap: Efficient and Safe
// Row Hammer Mitigation in Memory Systems", HPCA 2023. The logic (tracker,
// permutation table, lazy place-back) is in srs_core.h so that tests can drive
// it directly; this file adapts Ramulator2 requests to it, issues the data
// movement as priority requests and keeps the address mapper's table equal to
// the core's.
//
// PARAMETERS (see srs.yaml)
//   num_hrt_entries  Tracker entries per bank (paper: ACTmax / T_S).
//   num_rit_entries  Real plus mirrored table entries per bank (paper: four per
//                    tracker entry).
//   swap_threshold   T_S.
//   reset_period_ns  The epoch (tREFW).
//   lazy_period_ns   Time between place-backs; 0 means epoch / num_hrt_entries
//                    (paper Sec. 6).
//   seed, debug.
//
// WHAT WE INTENTIONALLY OMIT
//   The per-row swap counters kept in DRAM, and Scale-SRS's pinning of outlier
//   rows in the last-level cache (the paper's "future-proofing" and Scale-SRS
//   designs); the swap buffers' size (a swap and a place-back both move four row
//   transfers through the controller's ordinary DRAM protocol).
// =============================================================================

#include <array>
#include <memory>
#include <string>
#include <unordered_map>
#include <vector>

#include "base/base.h"
#include "dram_controller/controller.h"
#include "dram_controller/plugin.h"
#include "addr_mapper/impl/rit.h"
#include "dram_controller/impl/plugin/rh_audit.h"
#include "dram_controller/impl/plugin/srs_core.h"

namespace Ramulator {

class SRS : public IControllerPlugin, public Implementation {
  RAMULATOR_REGISTER_IMPLEMENTATION(IControllerPlugin, SRS, "SRS", "Scalable and Secure Row-Swap.")

  private:
    IDRAMController* m_ctrl = nullptr;
    IDRAM* m_dram = nullptr;
    LinearMapperBase_with_rit* m_addr_mapper = nullptr;

    SrsCore::Config m_cfg;
    std::unique_ptr<SrsCore> m_core;

    long m_clk = 0;
    long m_reset_period_clk = -1;
    long m_lazy_period_clk = -1;
    int m_reset_period_ns = -1;
    int m_lazy_period_ns = 0;
    bool m_is_debug = false;

    int m_RD_req_id = -1;
    int m_WR_req_id = -1;
    int m_channel_level = -1;
    int m_rank_level = -1;
    int m_bg_level = -1;
    int m_bank_level = -1;
    int m_row_level = -1;
    int m_col_level = -1;
    int m_banks_per_rank = -1;
    int m_banks_per_group = -1;
    int m_num_cls = -1;
    int m_prefetch = -1;

    // Requests the plugin sends for a swap carry this source id, so the tracker
    // does not count the activations they cause.
    static constexpr int k_swap_source_id = -2;
    long m_swap_start_clk = -1;
    long m_swap_last_clk = -1;
    int  m_swap_cols_queued = 0;
    int  m_swap_cols_done = 0;

    // What each row of the episode in progress saw: reads, writes and
    // activations of the swap's own traffic, as the replay checks them.
    std::unordered_map<long, std::array<int, 3>> m_io;
    std::unique_ptr<RhAudit> m_audit;

    size_t s_table_mismatches = 0;
    size_t s_audit_max_row = 0;
    size_t s_audit_max_victim = 0;
    size_t s_swap_acts = 0;
    size_t s_num_acts = 0;
    size_t s_num_swaps = 0;
    size_t s_num_placebacks = 0;
    size_t s_num_eager_placebacks = 0;
    size_t s_num_lazy_calls = 0;

  public:
    void init() override {
      m_cfg.hrt_entries = param<int>("num_hrt_entries").required();
      m_cfg.rit_entries = param<int>("num_rit_entries").required();
      m_cfg.threshold   = param<int>("swap_threshold").required();
      m_reset_period_ns = param<int>("reset_period_ns").required();
      m_lazy_period_ns  = param<int>("lazy_period_ns").default_val(0);
      m_cfg.seed        = (uint64_t) param<int>("seed").default_val(1337);
      m_is_debug        = param<bool>("debug").default_val(false);
    };

    void setup(IFrontEnd* frontend, IMemorySystem* memory_system) override {
      m_ctrl = cast_parent<IDRAMController>();
      m_dram = m_ctrl->m_dram;
      m_addr_mapper = (LinearMapperBase_with_rit*) memory_system->get_ifce<IAddrMapper>();

      m_RD_req_id = m_dram->m_requests("read");
      m_WR_req_id = m_dram->m_requests("write");
      m_channel_level = m_dram->m_levels("channel");
      m_rank_level = m_dram->m_levels("rank");
      m_bg_level = m_dram->m_levels("bankgroup");
      m_bank_level = m_dram->m_levels("bank");
      m_row_level = m_dram->m_levels("row");
      m_col_level = m_dram->m_levels("column");

      m_banks_per_group = m_dram->get_level_size("bank");
      m_banks_per_rank = m_dram->get_level_size("bankgroup") * m_banks_per_group;
      m_cfg.banks = m_dram->get_level_size("rank") * m_banks_per_rank;
      m_cfg.rows = m_dram->get_level_size("row");
      m_prefetch = m_dram->m_internal_prefetch_size;
      m_num_cls = m_dram->get_level_size("column") / m_prefetch;

      m_reset_period_clk = (long) m_reset_period_ns * 1000L / m_dram->m_timing_vals("tCK_ps");
      m_lazy_period_clk = m_lazy_period_ns > 0
          ? (long) m_lazy_period_ns * 1000L / m_dram->m_timing_vals("tCK_ps")
          : std::max(1L, m_reset_period_clk / m_cfg.hrt_entries);

      m_core = std::make_unique<SrsCore>(m_cfg);
      m_audit = std::make_unique<RhAudit>(m_cfg.banks);
      m_addr_mapper->init_rit(m_cfg.banks, m_cfg.rit_entries);

      // The paper sizes the tracker for the most activations a bank can see in
      // an epoch, W, divided by the swap threshold, and the table four times
      // that.
      long max_acts = m_reset_period_clk / m_dram->m_timing_vals("nRC");
      long needed_hrt = (max_acts + m_cfg.threshold - 1) / m_cfg.threshold;
      if (m_cfg.hrt_entries < needed_hrt || m_cfg.rit_entries < 4 * needed_hrt) {
        std::cout << "[Ramulator::SRS] WARNING: " << m_cfg.hrt_entries << " tracker and "
                  << m_cfg.rit_entries << " table entries are fewer than the " << needed_hrt
                  << " and " << 4 * needed_hrt << " that threshold " << m_cfg.threshold
                  << " needs for " << max_acts << " activations per epoch." << std::endl;
      }

      register_stat(s_table_mismatches).name("srs_table_mismatches");
      register_stat(s_audit_max_row).name("srs_audit_max_row");
      register_stat(s_audit_max_victim).name("srs_audit_max_victim");
      register_stat(s_swap_acts).name("srs_swap_acts");
      register_stat(s_num_acts).name("srs_num_acts");
      register_stat(s_num_swaps).name("srs_num_swaps");
      register_stat(s_num_placebacks).name("srs_num_placebacks");
      register_stat(s_num_eager_placebacks)
          .name("srs_num_eager_placebacks");
      register_stat(s_num_lazy_calls).name("srs_num_lazy_calls");

      if (m_is_debug) {
        std::cout << "[Ramulator::SRS] config: hrt_entries=" << m_cfg.hrt_entries
                  << " rit_entries=" << m_cfg.rit_entries
                  << " threshold=" << m_cfg.threshold
                  << " rows=" << m_cfg.rows << " banks=" << m_cfg.banks
                  << " bursts_per_row=" << m_num_cls
                  << " reset_clk=" << m_reset_period_clk
                  << " lazy_clk=" << m_lazy_period_clk
                  << " needed_hrt=" << needed_hrt
                  << " tck_ps=" << m_dram->m_timing_vals("tCK_ps") << std::endl;
      }
    };

    void update(bool request_found, ReqBuffer::iterator& req_it) override {
      m_clk++;

      if (m_clk % m_reset_period_clk == 0) {
        m_core->new_epoch();
        m_addr_mapper->rit_unlock();
        m_audit->new_window();
        if (m_is_debug) {
          std::cout << "[Ramulator::SRS] RESET clk=" << m_clk << std::endl;
        }
      }

      if (m_clk % m_lazy_period_clk == 0) {
        s_num_lazy_calls++;
        apply(m_core->lazy());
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
      // Read before the call: a triggered activation swaps the row away.
      int logical = m_core->logical_of(bank, row);
      auto res = m_core->activate(bank, row);
      s_num_acts++;
      if (m_is_debug) {
        std::cout << "[Ramulator::SRS] ACT bank=" << bank
                  << " row=" << logical << " phys=" << row
                  << " count=" << res.count << " spill=" << res.spill
                  << " clk=" << m_clk << std::endl;
      }
      if (res.triggered) apply(res);
    }

  private:
    int flat_bank(const AddrVec_t& av) const {
      return av[m_rank_level] * m_banks_per_rank
             + av[m_bg_level] * m_banks_per_group + av[m_bank_level];
    }

    // Brings the address mapper's table to what the core now holds and sends
    // the data movement.
    void apply(const SrsCore::Result& res) {
      s_num_eager_placebacks += res.eager;
      // The data movement first, then the table that now describes it.
      for (const auto& s : res.swaps) {
        (s.placeback ? s_num_placebacks : s_num_swaps)++;
        issue_swap(s.bank, s.a, s.b, s.placeback);
      }
      for (const auto& c : res.changes) {
        if (c.physical < 0) {
          m_addr_mapper->rit_erase(c.bank, c.logical);
        } else {
          m_addr_mapper->rit_set(c.bank, c.logical, c.physical, c.lock);
        }
        if (m_is_debug) {
          std::cout << "[Ramulator::SRS] MAP bank=" << c.bank << " logical=" << c.logical
                    << " physical=" << c.physical << " clk=" << m_clk << std::endl;
        }
      }
      // The mapper's table must be the core's: the same size, and the same
      // place for every row a change touched.
      for (const auto& c : res.changes) {
        int placed = m_core->physical_of(c.bank, c.logical);
        int want = placed == c.logical ? -1 : placed;
        if (m_addr_mapper->check_rit(c.bank, c.logical) != want
            || (int) m_addr_mapper->m_row_indirection_table[c.bank].size()
                   != m_core->displaced(c.bank)) {
          s_table_mismatches++;
        }
      }
    }

    void issue_swap(int bank, int a, int b, bool placeback) {
      if (m_swap_start_clk < 0) m_swap_start_clk = m_clk;
      m_swap_cols_queued += 4 * m_num_cls;
      if (m_is_debug) {
        std::cout << "[Ramulator::SRS] SWAP bank=" << bank << " a=" << a << " b=" << b
                  << " kind=" << (placeback ? "placeback" : "swap")
                  << " clk=" << m_clk << std::endl;
      }
      AddrVec_t av(m_dram->m_levels.size(), -1);
      av[m_channel_level] = 0;
      int rank = bank / m_banks_per_rank;
      int in_rank = bank % m_banks_per_rank;
      av[m_rank_level] = rank;
      av[m_bg_level] = in_rank / m_banks_per_group;
      av[m_bank_level] = in_rank % m_banks_per_group;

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
          throw std::runtime_error("SRS: the priority queue is too small for a swap");
        }
      }
    }

    void end_swap_episode() {
      if (m_is_debug) {
        for (const auto& e : m_io) {
          std::cout << "[Ramulator::SRS] SWAP-IO bank=" << e.first / 131072L
                    << " row=" << e.first % 131072L << " rd=" << e.second[0]
                    << " wr=" << e.second[1] << " act=" << e.second[2] << std::endl;
        }
        std::cout << "[Ramulator::SRS] SWAP-END start=" << m_swap_start_clk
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
