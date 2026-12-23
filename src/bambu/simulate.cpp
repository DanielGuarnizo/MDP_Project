// Runs the testbench in Verilator: drives its clock until it finishes.
#include "Vtestbench.h"
#include "verilated.h"

static vluint64_t half_cycles = 0;
double sc_time_stamp() { return (double)half_cycles; }

int main(int argc, char** argv) {
  Verilated::commandArgs(argc, argv);
  Vtestbench* t = new Vtestbench;
  t->clock = 0;
  t->eval();
  while (!Verilated::gotFinish()) {
    t->clock = 1; t->eval(); half_cycles++;
    t->clock = 0; t->eval(); half_cycles++;
  }
  t->final();
  delete t;
  return 0;
}
