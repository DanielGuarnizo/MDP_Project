#include <stdio.h>
#define DTYPE float

/* AXI pragmas: inputs and outputs share bundles (time-multiplexed) */
#pragma HLS interface port = dram_input_p0 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_input_p1 mode = m_axi offset = direct bundle = gmem_1
#pragma HLS interface port = dram_input_p2 mode = m_axi offset = direct bundle = gmem_2
#pragma HLS interface port = dram_input_p3 mode = m_axi offset = direct bundle = gmem_3
#pragma HLS interface port = dram_input_p4 mode = m_axi offset = direct bundle = gmem_4
#pragma HLS interface port = dram_weight_p0 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_weight_p1 mode = m_axi offset = direct bundle = gmem_1
#pragma HLS interface port = dram_weight_p2 mode = m_axi offset = direct bundle = gmem_2
#pragma HLS interface port = dram_weight_p3 mode = m_axi offset = direct bundle = gmem_3
#pragma HLS interface port = dram_weight_p4 mode = m_axi offset = direct bundle = gmem_4
#pragma HLS interface port = dram_output_p0 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_output_p1 mode = m_axi offset = direct bundle = gmem_1
#pragma HLS interface port = dram_output_p2 mode = m_axi offset = direct bundle = gmem_2
#pragma HLS interface port = dram_output_p3 mode = m_axi offset = direct bundle = gmem_3
#pragma HLS interface port = dram_output_p4 mode = m_axi offset = direct bundle = gmem_4
#pragma HLS interface port = dram_output_p5 mode = m_axi offset = direct bundle = gmem_5
#pragma HLS interface port = dram_output_p6 mode = m_axi offset = direct bundle = gmem_6
#pragma HLS interface port = dram_output_p7 mode = m_axi offset = direct bundle = gmem_7
#pragma HLS interface port = dram_output_p8 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_output_p9 mode = m_axi offset = direct bundle = gmem_1

/* AXI cache: widens the m_axi back-end to bus_size bits and
   caches repeated reads. Kernel-side accesses stay 32-bit. */
#pragma HLS cache bundle = gmem_0 line_count = 32 line_size = 16 bus_size = 512 ways = 1 num_write_outstanding = 2 rep_policy = lru write_policy = wt
#pragma HLS cache bundle = gmem_1 line_count = 32 line_size = 16 bus_size = 512 ways = 1 num_write_outstanding = 2 rep_policy = lru write_policy = wt
#pragma HLS cache bundle = gmem_2 line_count = 32 line_size = 16 bus_size = 512 ways = 1 num_write_outstanding = 2 rep_policy = lru write_policy = wt
#pragma HLS cache bundle = gmem_3 line_count = 32 line_size = 16 bus_size = 512 ways = 1 num_write_outstanding = 2 rep_policy = lru write_policy = wt
#pragma HLS cache bundle = gmem_4 line_count = 32 line_size = 16 bus_size = 512 ways = 1 num_write_outstanding = 2 rep_policy = lru write_policy = wt
#pragma HLS cache bundle = gmem_5 line_count = 32 line_size = 16 bus_size = 512 ways = 1 num_write_outstanding = 2 rep_policy = lru write_policy = wt
#pragma HLS cache bundle = gmem_6 line_count = 32 line_size = 16 bus_size = 512 ways = 1 num_write_outstanding = 2 rep_policy = lru write_policy = wt
#pragma HLS cache bundle = gmem_7 line_count = 32 line_size = 16 bus_size = 512 ways = 1 num_write_outstanding = 2 rep_policy = lru write_policy = wt

// Internal scratchpads — filled once per top_level call from AXI ports
static DTYPE globalbuffer_weight[100][100][16][16];
static DTYPE globalbuffer_input[5][115][35];
// Partial sums across the outermost reduction loop -- 100000 elems
// (400000 B). Required by FF's loop order; see _emit_buf_output_decl.
static DTYPE globalbuffer_output[10][100][10][2][5];
static long long __mac_count = 0;
static long long __wt_read_count = 0;
static long long __out_write_count = 0;
static long long __in_read_count = 0;
static long long __onchip_wt_count = 0;
static long long __onchip_in_count = 0;
void top_level(DTYPE *dram_input_p0, DTYPE *dram_input_p1, DTYPE *dram_input_p2, DTYPE *dram_input_p3, DTYPE *dram_input_p4, DTYPE *dram_weight_p0, DTYPE *dram_weight_p1, DTYPE *dram_weight_p2, DTYPE *dram_weight_p3, DTYPE *dram_weight_p4, DTYPE *dram_output_p0, DTYPE *dram_output_p1, DTYPE *dram_output_p2, DTYPE *dram_output_p3, DTYPE *dram_output_p4, DTYPE *dram_output_p5, DTYPE *dram_output_p6, DTYPE *dram_output_p7, DTYPE *dram_output_p8, DTYPE *dram_output_p9)
{
    // SA (weight-preload) Eyeriss CONV — loop structure mirrors FF mapping hierarchy
    const int M=100, P=100, Q=100, C=100, R=16, S=16;
    const int H=115, W=115;
    const int Ptiles=100, Qtiles=50;
    const int input_ports=5;

    // sarows_0 → SARows_0 = S:2
    // sarows_1 → SARows_1 = C:5
    // sacols_0 → SACols_0 = Q:2
    // sacols_1 → SACols_1 = M:5
    // 100 PE accumulators: accumulator[10][2][5][2][5]
    DTYPE accumulator[10][2][5][2][5];

    // ---- GlobalBuffer weight preload: wt_ideal = 100*100*16*16 AXI reads ----
    for (int _gm = 0; _gm < 100; ++_gm) {
      for (int _gc = 0; _gc < 100; ++_gc) {
        for (int _gr = 0; _gr < 16; ++_gr) {
          for (int _gs = 0; _gs < 16; ++_gs) {
            int weight_port_index = _gc % 5;
            int _cb = _gc / 5;
            int _wa = (_gm * ((100 + 5 - 1) / 5) + _cb) * (16 * 16) + _gr * 16 + _gs;
            ++__wt_read_count;
            switch(weight_port_index) {
              case 0: globalbuffer_weight[_gm][_gc][_gr][_gs] = dram_weight_p0[_wa]; break;
              case 1: globalbuffer_weight[_gm][_gc][_gr][_gs] = dram_weight_p1[_wa]; break;
              case 2: globalbuffer_weight[_gm][_gc][_gr][_gs] = dram_weight_p2[_wa]; break;
              case 3: globalbuffer_weight[_gm][_gc][_gr][_gs] = dram_weight_p3[_wa]; break;
              case 4: globalbuffer_weight[_gm][_gc][_gr][_gs] = dram_weight_p4[_wa]; break;
              default: globalbuffer_weight[_gm][_gc][_gr][_gs] = 0.0f; break;
            }
          }
        }
      }
    }

    // DRAM_0 = Q:5
    #pragma GCC nounroll
    for (int dram_0 = 0; dram_0 < 5; ++dram_0) {
      // DRAM_1 = M:2
      #pragma GCC nounroll
      for (int dram_1 = 0; dram_1 < 2; ++dram_1) {
        // zero partial sums for this output tile
        #pragma GCC nounroll
        for (int z_globalbuffer_1 = 0; z_globalbuffer_1 < 10; ++z_globalbuffer_1) {
          #pragma GCC nounroll
          for (int z_globalbuffer_2 = 0; z_globalbuffer_2 < 100; ++z_globalbuffer_2) {
            #pragma GCC nounroll
            for (int z_outregister_0 = 0; z_outregister_0 < 10; ++z_outregister_0) {
              #pragma GCC unroll 2
              for (int z_sacols_0 = 0; z_sacols_0 < 2; ++z_sacols_0) {
                #pragma GCC unroll 5
                for (int z_sacols_1 = 0; z_sacols_1 < 5; ++z_sacols_1) {
                  globalbuffer_output[z_globalbuffer_1][z_globalbuffer_2][z_outregister_0][z_sacols_0][z_sacols_1] = 0.0f;
                }
              }
            }
          }
        }

        // DRAM_2 = C:20
        #pragma GCC nounroll
        for (int dram_2 = 0; dram_2 < 20; ++dram_2) {
          // ---- input tile preload: [5][115][35] = 20125 elems (full tensor would be 1322500) ----
          for (int _gc = 0; _gc < 5; ++_gc) {
            for (int _gr = 0; _gr < 115; ++_gr) {
              for (int _gw = 0; _gw < 35; ++_gw) {
                int _sr = _gr;   // global input row
                int _sw = (dram_0) * 20 + _gw;   // global input col
                if (_sr < 115 && _sw < 115) {
                  int _sc = (dram_2) * 5 + _gc;   // global channel
                  int input_port_index = _sc % 5;
                  int _cb = _sc / 5;
                  int _ia = _cb * (115 * 115) + _sr * 115 + _sw;
                  ++__in_read_count;
                  switch(input_port_index) {
                    case 0: globalbuffer_input[_gc][_gr][_gw] = dram_input_p0[_ia]; break;
                    case 1: globalbuffer_input[_gc][_gr][_gw] = dram_input_p1[_ia]; break;
                    case 2: globalbuffer_input[_gc][_gr][_gw] = dram_input_p2[_ia]; break;
                    case 3: globalbuffer_input[_gc][_gr][_gw] = dram_input_p3[_ia]; break;
                    case 4: globalbuffer_input[_gc][_gr][_gw] = dram_input_p4[_ia]; break;
                    default: globalbuffer_input[_gc][_gr][_gw] = 0.0f; break;
                  }
                } else {
                  globalbuffer_input[_gc][_gr][_gw] = 0.0f;  // halo past the edge
                }
              }
            }
          }

          // GlobalBuffer_0 = S:8
          #pragma GCC nounroll
          for (int globalbuffer_0 = 0; globalbuffer_0 < 8; ++globalbuffer_0) {
            // GlobalBuffer_1 = Q:10
            #pragma GCC nounroll
            for (int globalbuffer_1 = 0; globalbuffer_1 < 10; ++globalbuffer_1) {
              // GlobalBuffer_2 = P:100
              #pragma GCC nounroll
              for (int globalbuffer_2 = 0; globalbuffer_2 < 100; ++globalbuffer_2) {
                // Zero 100 PE accumulators (fully unrolled so SRA keeps them in registers)
                #pragma GCC unroll 10
                for (int outregister_0 = 0; outregister_0 < 10; ++outregister_0) {
                  #pragma GCC unroll 2
                  for (int sarows_0 = 0; sarows_0 < 2; ++sarows_0) {
                    #pragma GCC unroll 5
                    for (int sarows_1 = 0; sarows_1 < 5; ++sarows_1) {
                      #pragma GCC unroll 2
                      for (int sacols_0 = 0; sacols_0 < 2; ++sacols_0) {
                        #pragma GCC unroll 5
                        for (int sacols_1 = 0; sacols_1 < 5; ++sacols_1) {
                          accumulator[outregister_0][sarows_0][sarows_1][sacols_0][sacols_1] = 0.0f;
                        }
                      }
                    }
                  }
                }

                // WRegister → R:16
                #pragma GCC nounroll
                for (int wregister_0 = 0; wregister_0 < 16; ++wregister_0) {
                  // OutRegister_0 = M:10
                  #pragma GCC unroll 10
                  for (int outregister_0 = 0; outregister_0 < 10; ++outregister_0) {
                    // ---- Phase 1: preload weights — 50 elems, no Q loop ----
                    // weight_tile[2][5][5]: level-indexed, Q absent (weight is Q-independent)
                    DTYPE weight_tile[2][5][5];
                    #pragma GCC unroll 2
                    for (int sarows_0 = 0; sarows_0 < 2; ++sarows_0) {
                      #pragma GCC unroll 5
                      for (int sarows_1 = 0; sarows_1 < 5; ++sarows_1) {
                        #pragma GCC unroll 5
                        for (int sacols_1 = 0; sacols_1 < 5; ++sacols_1) {
                          int global_channel_index = (dram_2 * 5 + sarows_1);
                          ++__onchip_wt_count;
                          weight_tile[sarows_0][sarows_1][sacols_1] = globalbuffer_weight[((dram_1 * 10 + outregister_0) * 5 + (sacols_1))][global_channel_index][wregister_0][(globalbuffer_0 * 2 + (sarows_0))];
                        }  // sacols_1 (preload)
                      }  // sarows_1 (preload)
                    }  // sarows_0 (preload)

                    int output_col_base = globalbuffer_1 * 2;
                    // ---- Phase 1b: preload inputs — 20 elems, no M loop ----
                    // input_tile[2][5][2]: M absent (input is M-independent)
                    DTYPE input_tile[2][5][2];
                    #pragma GCC unroll 2
                    for (int sarows_0 = 0; sarows_0 < 2; ++sarows_0) {
                      #pragma GCC unroll 5
                      for (int sarows_1 = 0; sarows_1 < 5; ++sarows_1) {
                        #pragma GCC unroll 2
                        for (int sacols_0 = 0; sacols_0 < 2; ++sacols_0) {
                          int local_channel_index = (sarows_1);
                          int input_col = output_col_base + sacols_0 + (globalbuffer_0 * 2 + (sarows_0));
                          ++__onchip_in_count;
                          input_tile[sarows_0][sarows_1][sacols_0] = globalbuffer_input[local_channel_index][(globalbuffer_2 + wregister_0)][input_col];
                        }  // sacols_0 (input preload)
                      }  // sarows_1 (input preload)
                    }  // sarows_0 (input preload)

                    // ---- Phase 2a: multiply — 100 independent products ----
                    // product[2][5][2][5]: GCC SROA → 100 scalar float regs
                    DTYPE product[2][5][2][5];
                    #pragma GCC unroll 2
                    for (int sarows_0 = 0; sarows_0 < 2; ++sarows_0) {  // S:2
                      #pragma GCC unroll 5
                      for (int sarows_1 = 0; sarows_1 < 5; ++sarows_1) {  // C:5
                        #pragma GCC unroll 2
                        for (int sacols_0 = 0; sacols_0 < 2; ++sacols_0) {  // Q:2
                          #pragma GCC unroll 5
                          for (int sacols_1 = 0; sacols_1 < 5; ++sacols_1) {  // M:5
                            DTYPE weight_value = weight_tile[sarows_0][sarows_1][sacols_1];
                            DTYPE input_value = input_tile[sarows_0][sarows_1][sacols_0];
                            product[sarows_0][sarows_1][sacols_0][sacols_1] = weight_value * input_value;
                          }  // sacols_1 (M:5)
                        }  // sacols_0 (Q:2)
                      }  // sarows_1 (C:5)
                    }  // sarows_0 (S:2)

                    // ---- Phase 2b: accumulate — 100 independent, no RAW chain ----
                    #pragma GCC unroll 2
                    for (int sarows_0 = 0; sarows_0 < 2; ++sarows_0) {
                      #pragma GCC unroll 5
                      for (int sarows_1 = 0; sarows_1 < 5; ++sarows_1) {
                        #pragma GCC unroll 2
                        for (int sacols_0 = 0; sacols_0 < 2; ++sacols_0) {
                          #pragma GCC unroll 5
                          for (int sacols_1 = 0; sacols_1 < 5; ++sacols_1) {
                            accumulator[outregister_0][sarows_0][sarows_1][sacols_0][sacols_1] += product[sarows_0][sarows_1][sacols_0][sacols_1];
                            ++__mac_count;
                          }  // sacols_1
                        }  // sacols_0
                      }  // sarows_1
                    }  // sarows_0

                  }  // outregister_0
                }  // wregister_0

                // OutRegister_0 = M:10
                #pragma GCC unroll 10
                for (int outregister_0 = 0; outregister_0 < 10; ++outregister_0) {
                  // ---- reduction: 100 acc → 10 outputs (10 inputs each) ----
                  DTYPE reduced_output[2][5];
                  #pragma GCC unroll 2
                  for (int sacols_0 = 0; sacols_0 < 2; ++sacols_0) {
                    #pragma GCC unroll 5
                    for (int sacols_1 = 0; sacols_1 < 5; ++sacols_1) {
                      DTYPE partial_sum_0_0 = accumulator[outregister_0][0][0][sacols_0][sacols_1] + accumulator[outregister_0][0][1][sacols_0][sacols_1];
                      DTYPE partial_sum_0_1 = accumulator[outregister_0][0][2][sacols_0][sacols_1] + accumulator[outregister_0][0][3][sacols_0][sacols_1];
                      DTYPE partial_sum_0_2 = accumulator[outregister_0][0][4][sacols_0][sacols_1] + accumulator[outregister_0][1][0][sacols_0][sacols_1];
                      DTYPE partial_sum_0_3 = accumulator[outregister_0][1][1][sacols_0][sacols_1] + accumulator[outregister_0][1][2][sacols_0][sacols_1];
                      DTYPE partial_sum_0_4 = accumulator[outregister_0][1][3][sacols_0][sacols_1] + accumulator[outregister_0][1][4][sacols_0][sacols_1];
                      DTYPE partial_sum_1_0 = partial_sum_0_0 + partial_sum_0_1;
                      DTYPE partial_sum_1_1 = partial_sum_0_2 + partial_sum_0_3;
                      DTYPE partial_sum_2_0 = partial_sum_1_0 + partial_sum_1_1;
                      DTYPE partial_sum_3_0 = partial_sum_2_0 + partial_sum_0_4;
                      reduced_output[sacols_0][sacols_1] = partial_sum_3_0;
                    }  // sacols_1 (reduction)
                  }  // sacols_0 (reduction)

                  // accumulate this pass into the partial-sum buffer
                  #pragma GCC unroll 2
                  for (int a_sacols_0 = 0; a_sacols_0 < 2; ++a_sacols_0) {
                    #pragma GCC unroll 5
                    for (int a_sacols_1 = 0; a_sacols_1 < 5; ++a_sacols_1) {
                      globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][a_sacols_0][a_sacols_1] += reduced_output[a_sacols_0][a_sacols_1];
                    }
                  }

                }  // outregister_0
              }  // globalbuffer_2
            }  // globalbuffer_1
          }  // globalbuffer_0
        }  // dram_2
        // drain partial-sum buffer -> DRAM (100000 elems)
        #pragma GCC nounroll
        for (int globalbuffer_1 = 0; globalbuffer_1 < 10; ++globalbuffer_1) {
          #pragma GCC nounroll
          for (int globalbuffer_2 = 0; globalbuffer_2 < 100; ++globalbuffer_2) {
            #pragma GCC nounroll
            for (int outregister_0 = 0; outregister_0 < 10; ++outregister_0) {
              int output_filter_tile = (dram_1 * 10 + outregister_0);
              int output_row_tile = globalbuffer_2;
              int output_col_tile = (dram_0 * 10 + globalbuffer_1);
              int output_dram_offset = (output_filter_tile * Ptiles + output_row_tile) * Qtiles + output_col_tile;
              ++__out_write_count;
              dram_output_p0[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][0][0];
              ++__out_write_count;
              dram_output_p1[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][0][1];
              ++__out_write_count;
              dram_output_p2[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][0][2];
              ++__out_write_count;
              dram_output_p3[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][0][3];
              ++__out_write_count;
              dram_output_p4[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][0][4];
              ++__out_write_count;
              dram_output_p5[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][1][0];
              ++__out_write_count;
              dram_output_p6[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][1][1];
              ++__out_write_count;
              dram_output_p7[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][1][2];
              ++__out_write_count;
              dram_output_p8[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][1][3];
              ++__out_write_count;
              dram_output_p9[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][1][4];
            }
          }
        }

      }  // dram_1
    }  // dram_0
    printf("[mop_counters] mac=%lld out=%lld wt=%lld in=%lld onchip_wt=%lld onchip_in=%lld\n", __mac_count, __out_write_count, __wt_read_count, __in_read_count, __onchip_wt_count, __onchip_in_count);
}