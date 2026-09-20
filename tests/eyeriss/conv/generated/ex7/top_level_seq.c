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
void top_level(DTYPE *dram_input_p0, DTYPE *dram_input_p1, DTYPE *dram_input_p2, DTYPE *dram_input_p3, DTYPE *dram_input_p4, DTYPE *dram_weight_p0, DTYPE *dram_weight_p1, DTYPE *dram_weight_p2, DTYPE *dram_weight_p3, DTYPE *dram_weight_p4, DTYPE *dram_output_p0, DTYPE *dram_output_p1, DTYPE *dram_output_p2, DTYPE *dram_output_p3, DTYPE *dram_output_p4, DTYPE *dram_output_p5, DTYPE *dram_output_p6, DTYPE *dram_output_p7, DTYPE *dram_output_p8, DTYPE *dram_output_p9)
{
    // seq (all-nounroll) Eyeriss CONV — loop structure mirrors FF mapping hierarchy
    const int M=100, P=100, Q=100, C=100, R=16, S=16;
    const int H=115, W=115;
    const int Ptiles=100, Qtiles=50;
    const int input_ports=5;

    // Accumulator: flat 1D at function scope → GCC SROA → 10 scalar regs
    DTYPE accumulator[10][10];

    // ---- GlobalBuffer weight preload: wt_ideal = 100*100*16*16 AXI reads ----
    for (int _gm = 0; _gm < 100; ++_gm) {
      for (int _gc = 0; _gc < 100; ++_gc) {
        for (int _gr = 0; _gr < 16; ++_gr) {
          for (int _gs = 0; _gs < 16; ++_gs) {
            int weight_port_index = _gc % 5;
            int _cb = _gc / 5;
            int _wa = (_gm * ((100 + 5 - 1) / 5) + _cb) * (16 * 16) + _gr * 16 + _gs;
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
                // Zero accumulator (nounroll — non-spatial init)
                #pragma GCC nounroll
                for (int outregister_0 = 0; outregister_0 < 10; ++outregister_0) {
                  #pragma GCC nounroll
                  for (int accumulator_dim_index = 0; accumulator_dim_index < 10; ++accumulator_dim_index) accumulator[outregister_0][accumulator_dim_index] = 0.0f;
                }

                // WRegister → R:16
                #pragma GCC nounroll
                for (int wregister_0 = 0; wregister_0 < 16; ++wregister_0) {
                  // OutRegister_0 = M:10
                  #pragma GCC unroll 10
                  for (int outregister_0 = 0; outregister_0 < 10; ++outregister_0) {
                    // SARows C:5 -- sequential (reduction)
                    #pragma GCC nounroll
                    for (int c = 0; c < 5; ++c) {
                      int global_channel_index = dram_2 * 5 + c;
                      int local_channel_index = c;
                      int output_col_base = globalbuffer_1 * 2;

                      // SARows S:2
                      #pragma GCC nounroll
                      for (int s = 0; s < 2; ++s) {
                        #pragma GCC nounroll
                        for (int sacols_0 = 0; sacols_0 < 2; ++sacols_0) {  // Q:2
                          #pragma GCC nounroll
                          for (int sacols_1 = 0; sacols_1 < 5; ++sacols_1) {  // M:5
                            DTYPE weight_value = globalbuffer_weight[((dram_1 * 10 + outregister_0) * 5 + (sacols_1))][global_channel_index][wregister_0][(globalbuffer_0 * 2 + s)];
                            DTYPE input_value = globalbuffer_input[local_channel_index][(globalbuffer_2 + wregister_0)][output_col_base + sacols_0 + (globalbuffer_0 * 2 + s)];
                            accumulator[outregister_0][sacols_0*5 + sacols_1] += weight_value * input_value;
                          }  // sacols_1 (M:5)
                        }  // sacols_0 (Q:2)
                      }  // s
                    }  // c

                  }  // outregister_0
                }  // wregister_0

                // OutRegister_0 = M:10
                #pragma GCC unroll 10
                for (int outregister_0 = 0; outregister_0 < 10; ++outregister_0) {
                  // accumulate this pass into the partial-sum buffer
                  #pragma GCC unroll 2
                  for (int a_sacols_0 = 0; a_sacols_0 < 2; ++a_sacols_0) {
                    #pragma GCC unroll 5
                    for (int a_sacols_1 = 0; a_sacols_1 < 5; ++a_sacols_1) {
                      globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][a_sacols_0][a_sacols_1] += accumulator[outregister_0][a_sacols_0*5 + a_sacols_1];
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
              #pragma GCC unroll 2
              for (int d_sacols_0 = 0; d_sacols_0 < 2; ++d_sacols_0) {
                #pragma GCC unroll 5
                for (int d_sacols_1 = 0; d_sacols_1 < 5; ++d_sacols_1) {
                  int output_bank = d_sacols_0*5 + d_sacols_1;
                  int output_port_index = output_bank % 10;
                  switch(output_port_index) {
                    case 0: dram_output_p0[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][d_sacols_0][d_sacols_1]; break;
                    case 1: dram_output_p1[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][d_sacols_0][d_sacols_1]; break;
                    case 2: dram_output_p2[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][d_sacols_0][d_sacols_1]; break;
                    case 3: dram_output_p3[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][d_sacols_0][d_sacols_1]; break;
                    case 4: dram_output_p4[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][d_sacols_0][d_sacols_1]; break;
                    case 5: dram_output_p5[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][d_sacols_0][d_sacols_1]; break;
                    case 6: dram_output_p6[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][d_sacols_0][d_sacols_1]; break;
                    case 7: dram_output_p7[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][d_sacols_0][d_sacols_1]; break;
                    case 8: dram_output_p8[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][d_sacols_0][d_sacols_1]; break;
                    case 9: dram_output_p9[output_dram_offset] = globalbuffer_output[globalbuffer_1][globalbuffer_2][outregister_0][d_sacols_0][d_sacols_1]; break;
                  }
                }
              }
            }
          }
        }

      }  // dram_1
    }  // dram_0
}
