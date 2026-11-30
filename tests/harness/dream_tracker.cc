// Drives DreamTracker from a script on stdin, for tests/test_dream_tracker.py.
//
// Commands, one per line:
//   init <ranks> <banks> <rows> <T> <k> <random|set_assoc> <seed> <rmaq> <age> <reset_clk>
//   act <rank> <bank> <row> <clk>    prints "act <index> <count> <none|mitigate|skip>"
//   advance <clk>                    prints "reset <rank> <index>" per entry reset
//   mask <rank> <bank> <segment>     prints "mask <value>"
//   index <rank> <bank> <row>        prints "index <value>"
//   gang <rank> <bank> <segment> <index>   prints the row of that gang member
//   count <rank> <index>             prints "count <value>"

#include <iostream>
#include <memory>
#include <string>

#include "dram_controller/impl/plugin/dream_tracker.h"

using Ramulator::DreamTracker;

int main() {
  std::unique_ptr<DreamTracker> t;
  std::string cmd;
  while (std::cin >> cmd) {
    if (cmd == "init") {
      DreamTracker::Config c;
      std::string g;
      std::cin >> c.ranks >> c.banks_per_rank >> c.rows_per_bank >> c.threshold
               >> c.vertical_sharing >> g >> c.seed >> c.rmaq_entries
               >> c.rmaq_age_clk >> c.clk_per_entry_reset;
      c.grouping = g == "set_assoc" ? DreamTracker::Grouping::SetAssoc
                                    : DreamTracker::Grouping::Random;
      t = std::make_unique<DreamTracker>(c);
    } else if (cmd == "act") {
      int r, b, row; long clk;
      std::cin >> r >> b >> row >> clk;
      auto res = t->activate(r, b, row, clk);
      const char* a = res.action == DreamTracker::Action::None ? "none"
                    : res.action == DreamTracker::Action::Mitigate ? "mitigate"
                    : "skip";
      std::cout << "act " << res.index << " " << res.count << " " << a << "\n";
    } else if (cmd == "advance") {
      long clk;
      std::cin >> clk;
      t->advance(clk, [](int r, int i, long) {
        std::cout << "reset " << r << " " << i << "\n";
      });
    } else if (cmd == "mask") {
      int r, b, s;
      std::cin >> r >> b >> s;
      std::cout << "mask " << t->mask(r, b, s) << "\n";
    } else if (cmd == "gang") {
      int r, b, seg, idx;
      std::cin >> r >> b >> seg >> idx;
      std::cout << "gang " << t->gang_row(r, b, seg, idx) << "\n";
    } else if (cmd == "index") {
      int r, b, row;
      std::cin >> r >> b >> row;
      std::cout << "index " << t->index(r, b, row) << "\n";
    } else if (cmd == "count") {
      int r, i;
      std::cin >> r >> i;
      std::cout << "count " << t->count(r, i) << "\n";
    }
  }
  return 0;
}
