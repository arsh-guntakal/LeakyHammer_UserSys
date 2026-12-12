// Drives RhAudit from a script on stdin, for tests/test_rh_audit.py.
//   init <banks> | act <bank> <row> | mit <bank> <row> | window
//   max   prints "max <row> <victim> <at_mitigation> <acts> <mitigations>"
//   cur   prints "cur <highest count right now>"
//   count <bank> <row> | exposure <bank> <victim>
#include <iostream>
#include <memory>
#include <string>

#include "dram_controller/impl/plugin/rh_audit.h"

using Ramulator::RhAudit;

int main() {
  std::unique_ptr<RhAudit> a;
  std::string cmd;
  while (std::cin >> cmd) {
    int b, r;
    if (cmd == "init") { std::cin >> b; a = std::make_unique<RhAudit>(b); }
    else if (cmd == "act") { std::cin >> b >> r; a->activate(b, r); }
    else if (cmd == "mit") { std::cin >> b >> r; a->mitigate(b, r); }
    else if (cmd == "window") { a->new_window(); }
    else if (cmd == "count") { std::cin >> b >> r; std::cout << "count " << a->count(b, r) << "\n"; }
    else if (cmd == "exposure") { std::cin >> b >> r; std::cout << "exposure " << a->exposure_of(b, r) << "\n"; }
    else if (cmd == "cur") { std::cout << "cur " << a->current_max() << "\n"; }
    else if (cmd == "max") {
      std::cout << "max " << a->max_row() << " " << a->max_victim() << " "
                << a->max_row_at_mitigation() << " " << a->acts() << " "
                << a->mitigations() << "\n";
    }
  }
  return 0;
}
