// Drives SrsCore from a script on stdin, for tests/test_srs_core.py.
//
// Commands, one per line:
//   init <banks> <rows> <hrt> <rit> <threshold> <seed>
//   act <bank> <row>   prints "act <count> <spill> <triggered>", then one
//                      "swap <bank> <a> <b> <placeback>" and one
//                      "change <bank> <logical> <physical> <lock>" per effect,
//                      and "eager <n>" when n place-backs made room first
//   lazy               the same effects of the periodic place-back
//   epoch              ends the epoch
//   phys <bank> <logical> | logi <bank> <physical> | lock <bank> <logical>
//   disp <bank>        prints the real table's size
//   ping               prints "pong" (a session reads up to it)

#include <iostream>
#include <memory>
#include <string>

#include "dram_controller/impl/plugin/srs_core.h"

using Ramulator::SrsCore;

static void print(const SrsCore::Result& r) {
  if (r.eager) std::cout << "eager " << r.eager << "\n";
  for (const auto& s : r.swaps) {
    std::cout << "swap " << s.bank << " " << s.a << " " << s.b << " "
              << s.placeback << "\n";
  }
  for (const auto& c : r.changes) {
    std::cout << "change " << c.bank << " " << c.logical << " " << c.physical
              << " " << c.lock << "\n";
  }
}

int main() {
  std::unique_ptr<SrsCore> core;
  std::string cmd;
  while (std::cin >> cmd) {
    try {
      if (cmd == "init") {
        SrsCore::Config c;
        unsigned long seed;
        std::cin >> c.banks >> c.rows >> c.hrt_entries >> c.rit_entries
                 >> c.threshold >> seed;
        c.seed = seed;
        core = std::make_unique<SrsCore>(c);
      } else if (cmd == "act") {
        int b, row;
        std::cin >> b >> row;
        auto r = core->activate(b, row);
        std::cout << "act " << r.count << " " << r.spill << " " << r.triggered
                  << "\n";
        print(r);
      } else if (cmd == "lazy") {
        print(core->lazy());
      } else if (cmd == "epoch") {
        core->new_epoch();
      } else if (cmd == "phys") {
        int b, l;
        std::cin >> b >> l;
        std::cout << "phys " << core->physical_of(b, l) << "\n";
      } else if (cmd == "logi") {
        int b, p;
        std::cin >> b >> p;
        std::cout << "logi " << core->logical_of(b, p) << "\n";
      } else if (cmd == "lock") {
        int b, l;
        std::cin >> b >> l;
        std::cout << "lock " << core->locked(b, l) << "\n";
      } else if (cmd == "disp") {
        int b;
        std::cin >> b;
        std::cout << "disp " << core->displaced(b) << "\n";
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
