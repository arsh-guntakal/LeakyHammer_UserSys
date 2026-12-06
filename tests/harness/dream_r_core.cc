// Drives DreamRCore from a script on stdin, for tests/test_dream_r_core.py.
//
// Commands, one per line:
//   init <ranks> <bank_groups> <banks_per_group> <para|mint> <p_inv> <window>
//        <atm> <rmaq> <age> <seed>
//   act <rank> <bank> <row> <clk>
//        prints "act <sampled> <mc_sar> <skipped>" then one
//        "drfm <rank> <group> <valid> <sample|atm|window>" per round and one
//        "explicit <bank> <row>" per explicit sample
//   dar <rank> <bank>   prints "dar <valid> <row> <atm>"
//   sar <rank> <bank>   prints "sar <valid> <can>"

#include <iostream>
#include <memory>
#include <string>

#include "dram_controller/impl/plugin/dream_r_core.h"

using Ramulator::DreamRCore;

int main() {
  std::unique_ptr<DreamRCore> core;
  std::string cmd;
  while (std::cin >> cmd) {
    if (cmd == "init") {
      DreamRCore::Config c;
      std::string t;
      unsigned long seed;
      std::cin >> c.ranks >> c.bank_groups >> c.banks_per_group >> t
               >> c.para_p_inv >> c.mint_window >> c.atm_threshold
               >> c.rmaq_entries >> c.rmaq_age_clk >> seed;
      c.tracker = t == "para" ? DreamRCore::Tracker::Para
                              : DreamRCore::Tracker::Mint;
      c.seed = seed;
      core = std::make_unique<DreamRCore>(c);
    } else if (cmd == "act") {
      int r, b, row; long clk;
      std::cin >> r >> b >> row >> clk;
      auto o = core->activate(r, b, row, clk);
      std::cout << "act " << o.sampled << " " << o.to_mc_sar << " "
                << o.skipped_by_rmaq << "\n";
      for (const auto& d : o.drfm) {
        const char* why = d.reason == DreamRCore::Reason::Atm ? "atm"
                        : d.reason == DreamRCore::Reason::Window ? "window"
                                                                 : "sample";
        std::cout << "drfm " << d.rank << " " << d.group << " "
                  << d.valid_dars << " " << why << "\n";
      }
      for (const auto& e : o.explicit_samples) {
        std::cout << "explicit " << e.first << " " << e.second << "\n";
      }
    } else if (cmd == "dar") {
      int r, b;
      std::cin >> r >> b;
      std::cout << "dar " << core->dar_valid(r, b) << " " << core->dar_row(r, b)
                << " " << core->atm_count(r, b) << "\n";
    } else if (cmd == "sar") {
      int r, b;
      std::cin >> r >> b;
      std::cout << "sar " << core->mc_sar_valid(r, b) << " "
                << core->window_position(r, b) << "\n";
    }
  }
  return 0;
}
