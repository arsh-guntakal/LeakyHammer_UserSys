// Drives RrsCore from a script on stdin, for tests/test_rrs_core.py.
//
// Commands, one per line:
//   init <banks> <rows> <hrt> <rit> <threshold>
//   act <bank> <row>     prints "act <count> <spill> <triggered>", then one
//                        "swap <bank> <a> <b> <unswap>", "insert <bank> <a> <b>"
//                        or "remove <bank> <a> <b>" per step
//   epoch | partner <bank> <row> | locked <bank> <row> | size <bank>
//   counts               prints "counts <swaps> <unswaps> <reswaps>"
//   ping                 prints "pong" (a session reads up to it)

#include <iostream>
#include <memory>
#include <string>

#include "dram_controller/impl/plugin/rrs_core.h"

using Ramulator::RrsCore;

int main() {
  std::unique_ptr<RrsCore> core;
  std::string cmd;
  while (std::cin >> cmd) {
    try {
      if (cmd == "init") {
        RrsCore::Config c;
        std::cin >> c.banks >> c.rows >> c.hrt_entries >> c.rit_entries
                 >> c.threshold;
        core = std::make_unique<RrsCore>(c);
      } else if (cmd == "act") {
        int b, row;
        std::cin >> b >> row;
        auto r = core->activate(b, row);
        std::cout << "act " << r.count << " " << r.spill << " " << r.triggered
                  << "\n";
        for (const auto& s : r.steps) {
          const char* k = s.kind == RrsCore::Step::Swap ? "swap"
                        : s.kind == RrsCore::Step::Insert ? "insert" : "remove";
          std::cout << k << " " << s.bank << " " << s.a << " " << s.b;
          if (s.kind == RrsCore::Step::Swap) std::cout << " " << s.unswap;
          std::cout << "\n";
        }
      } else if (cmd == "epoch") {
        core->new_epoch();
      } else if (cmd == "partner") {
        int b, r;
        std::cin >> b >> r;
        std::cout << "partner " << core->partner(b, r) << "\n";
      } else if (cmd == "locked") {
        int b, r;
        std::cin >> b >> r;
        std::cout << "locked " << core->locked(b, r) << "\n";
      } else if (cmd == "size") {
        int b;
        std::cin >> b;
        std::cout << "size " << core->table_size(b) << "\n";
      } else if (cmd == "counts") {
        std::cout << "counts " << core->swaps() << " " << core->unswaps()
                  << " " << core->reswaps() << "\n";
      } else if (cmd == "ping") {
        std::cout << "pong\n";
      }
    } catch (const std::exception& e) {
      std::cout << "error " << e.what() << "\n";
    }
    std::cout.flush();
  }
  return 0;
}
