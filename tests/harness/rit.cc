// Asks the row-indirection table about a row it does not hold, and prints what
// the question did to the table: whether the row is "locked" and how many
// entries the table has afterwards.
#include <iostream>

#include "addr_mapper/impl/rit.h"

using namespace Ramulator;

namespace {

// The mapper's table needs no DRAM model to be queried, only its banks.
struct Mapper : LinearMapperBase_with_rit {
  void apply(Request&) override {}
};

}  // namespace

int main() {
  Mapper mapper;
  mapper.m_row_indirection_table.resize(2);
  bool locked = mapper.is_rit_locked(0, 5);
  std::cout << locked << " " << mapper.m_row_indirection_table[0].size() << std::endl;
  return 0;
}
