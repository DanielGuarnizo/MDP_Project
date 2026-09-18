#define DTYPE float

/* AXI pragmas: inputs and outputs share bundles (time-multiplexed) */
#pragma HLS interface port = dram_input_p0 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_input_p1 mode = m_axi offset = direct bundle = gmem_1
#pragma HLS interface port = dram_weight_p0 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_weight_p1 mode = m_axi offset = direct bundle = gmem_1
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
#pragma HLS interface port = dram_output_p10 mode = m_axi offset = direct bundle = gmem_2
#pragma HLS interface port = dram_output_p11 mode = m_axi offset = direct bundle = gmem_3
#pragma HLS interface port = dram_output_p12 mode = m_axi offset = direct bundle = gmem_4
#pragma HLS interface port = dram_output_p13 mode = m_axi offset = direct bundle = gmem_5
#pragma HLS interface port = dram_output_p14 mode = m_axi offset = direct bundle = gmem_6
#pragma HLS interface port = dram_output_p15 mode = m_axi offset = direct bundle = gmem_7
#pragma HLS interface port = dram_output_p16 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_output_p17 mode = m_axi offset = direct bundle = gmem_1
#pragma HLS interface port = dram_output_p18 mode = m_axi offset = direct bundle = gmem_2
#pragma HLS interface port = dram_output_p19 mode = m_axi offset = direct bundle = gmem_3
#pragma HLS interface port = dram_output_p20 mode = m_axi offset = direct bundle = gmem_4
#pragma HLS interface port = dram_output_p21 mode = m_axi offset = direct bundle = gmem_5
#pragma HLS interface port = dram_output_p22 mode = m_axi offset = direct bundle = gmem_6
#pragma HLS interface port = dram_output_p23 mode = m_axi offset = direct bundle = gmem_7
#pragma HLS interface port = dram_output_p24 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_output_p25 mode = m_axi offset = direct bundle = gmem_1
#pragma HLS interface port = dram_output_p26 mode = m_axi offset = direct bundle = gmem_2
#pragma HLS interface port = dram_output_p27 mode = m_axi offset = direct bundle = gmem_3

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
static DTYPE globalbuffer_weight[64][64][3][3];
static DTYPE globalbuffer_input[16][58][30];
// Partial sums across the outermost reduction loop -- 100352 elems
// (401408 B). Required by FF's loop order; see _emit_buf_output_decl.
static DTYPE globalbuffer_output[4][56][16][2][7][2];
void top_level(DTYPE *dram_input_p0, DTYPE *dram_input_p1, DTYPE *dram_weight_p0, DTYPE *dram_weight_p1, DTYPE *dram_output_p0, DTYPE *dram_output_p1, DTYPE *dram_output_p2, DTYPE *dram_output_p3, DTYPE *dram_output_p4, DTYPE *dram_output_p5, DTYPE *dram_output_p6, DTYPE *dram_output_p7, DTYPE *dram_output_p8, DTYPE *dram_output_p9, DTYPE *dram_output_p10, DTYPE *dram_output_p11, DTYPE *dram_output_p12, DTYPE *dram_output_p13, DTYPE *dram_output_p14, DTYPE *dram_output_p15, DTYPE *dram_output_p16, DTYPE *dram_output_p17, DTYPE *dram_output_p18, DTYPE *dram_output_p19, DTYPE *dram_output_p20, DTYPE *dram_output_p21, DTYPE *dram_output_p22, DTYPE *dram_output_p23, DTYPE *dram_output_p24, DTYPE *dram_output_p25, DTYPE *dram_output_p26, DTYPE *dram_output_p27)
{
    // SA (weight-preload) Eyeriss CONV — loop structure mirrors FF mapping hierarchy
    const int M=64, P=56, Q=56, C=64, R=3, S=3;
    const int H=58, W=58;
    const int Ptiles=56, Qtiles=8;
    const int input_ports=2;

    // sarows_0 → SARows_0 = S:3
    // sarows_1 → SARows_1 = C:2
    // sarows_2 → SARows_2 = M:2
    // sacols_0 → SACols_0 = Q:7
    // sacols_1 → SACols_1 = M:2
    // 168 PE accumulators: accumulator[16][3][2][2][7][2]
    DTYPE accumulator[16][3][2][2][7][2];

    // ---- GlobalBuffer weight preload: wt_ideal = 64*64*3*3 AXI reads ----
    for (int _gm = 0; _gm < 64; ++_gm) {
      for (int _gc = 0; _gc < 64; ++_gc) {
        for (int _gr = 0; _gr < 3; ++_gr) {
          for (int _gs = 0; _gs < 3; ++_gs) {
            int weight_port_index = _gc % 2;
            int _cb = _gc / 2;
            int _wa = (_gm * ((64 + 2 - 1) / 2) + _cb) * (3 * 3) + _gr * 3 + _gs;
            switch(weight_port_index) {
              case 0: globalbuffer_weight[_gm][_gc][_gr][_gs] = dram_weight_p0[_wa]; break;
              case 1: globalbuffer_weight[_gm][_gc][_gr][_gs] = dram_weight_p1[_wa]; break;
              default: globalbuffer_weight[_gm][_gc][_gr][_gs] = 0.0f; break;
            }
          }
        }
      }
    }

    // DRAM_0 = Q:2
    #pragma GCC nounroll
    for (int dram_0 = 0; dram_0 < 2; ++dram_0) {
      // zero partial sums for this output tile
      #pragma GCC nounroll
      for (int z_globalbuffer_0 = 0; z_globalbuffer_0 < 4; ++z_globalbuffer_0) {
        #pragma GCC nounroll
        for (int z_globalbuffer_1 = 0; z_globalbuffer_1 < 56; ++z_globalbuffer_1) {
          #pragma GCC nounroll
          for (int z_outregister_0 = 0; z_outregister_0 < 16; ++z_outregister_0) {
            #pragma GCC unroll 2
            for (int z_sarows_2 = 0; z_sarows_2 < 2; ++z_sarows_2) {
              #pragma GCC unroll 7
              for (int z_sacols_0 = 0; z_sacols_0 < 7; ++z_sacols_0) {
                #pragma GCC unroll 2
                for (int z_sacols_1 = 0; z_sacols_1 < 2; ++z_sacols_1) {
                  globalbuffer_output[z_globalbuffer_0][z_globalbuffer_1][z_outregister_0][z_sarows_2][z_sacols_0][z_sacols_1] = 0.0f;
                }
              }
            }
          }
        }
      }

      // DRAM_1 = C:4
      #pragma GCC nounroll
      for (int dram_1 = 0; dram_1 < 4; ++dram_1) {
        // ---- input tile preload: [16][58][30] = 27840 elems (full tensor would be 215296) ----
        for (int _gc = 0; _gc < 16; ++_gc) {
          for (int _gr = 0; _gr < 58; ++_gr) {
            for (int _gw = 0; _gw < 30; ++_gw) {
              int _sr = _gr;   // global input row
              int _sw = (dram_0) * 28 + _gw;   // global input col
              if (_sr < 58 && _sw < 58) {
                int _sc = (dram_1) * 16 + _gc;   // global channel
                int input_port_index = _sc % 2;
                int _cb = _sc / 2;
                int _ia = _cb * (58 * 58) + _sr * 58 + _sw;
                switch(input_port_index) {
                  case 0: globalbuffer_input[_gc][_gr][_gw] = dram_input_p0[_ia]; break;
                  case 1: globalbuffer_input[_gc][_gr][_gw] = dram_input_p1[_ia]; break;
                  default: globalbuffer_input[_gc][_gr][_gw] = 0.0f; break;
                }
              } else {
                globalbuffer_input[_gc][_gr][_gw] = 0.0f;  // halo past the edge
              }
            }
          }
        }

        // GlobalBuffer_0 = Q:4
        #pragma GCC nounroll
        for (int globalbuffer_0 = 0; globalbuffer_0 < 4; ++globalbuffer_0) {
          // GlobalBuffer_1 = P:56
          #pragma GCC nounroll
          for (int globalbuffer_1 = 0; globalbuffer_1 < 56; ++globalbuffer_1) {
            // Zero 168 PE accumulators (fully unrolled so SRA keeps them in registers)
            #pragma GCC unroll 16
            for (int outregister_0 = 0; outregister_0 < 16; ++outregister_0) {
              #pragma GCC unroll 3
              for (int sarows_0 = 0; sarows_0 < 3; ++sarows_0) {
                #pragma GCC unroll 2
                for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {
                  #pragma GCC unroll 2
                  for (int sarows_2 = 0; sarows_2 < 2; ++sarows_2) {
                    #pragma GCC unroll 7
                    for (int sacols_0 = 0; sacols_0 < 7; ++sacols_0) {
                      #pragma GCC unroll 2
                      for (int sacols_1 = 0; sacols_1 < 2; ++sacols_1) {
                        accumulator[outregister_0][sarows_0][sarows_1][sarows_2][sacols_0][sacols_1] = 0.0f;
                      }
                    }
                  }
                }
              }
            }

            // WRegister → C:8
            #pragma GCC nounroll
            for (int wregister_0 = 0; wregister_0 < 8; ++wregister_0) {
              // WRegister → R:3
              #pragma GCC nounroll
              for (int wregister_1 = 0; wregister_1 < 3; ++wregister_1) {
                // OutRegister_0 = M:16
                #pragma GCC nounroll
                for (int outregister_0 = 0; outregister_0 < 16; ++outregister_0) {
                  // ---- Phase 1: preload weights — 24 elems, no Q loop ----
                  // weight_tile[3][2][2][2]: level-indexed, Q absent (weight is Q-independent)
                  DTYPE weight_tile[3][2][2][2];
                  #pragma GCC unroll 3
                  for (int sarows_0 = 0; sarows_0 < 3; ++sarows_0) {
                    #pragma GCC unroll 2
                    for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {
                      #pragma GCC unroll 2
                      for (int sarows_2 = 0; sarows_2 < 2; ++sarows_2) {
                        #pragma GCC unroll 2
                        for (int sacols_1 = 0; sacols_1 < 2; ++sacols_1) {
                          int global_channel_index = (dram_1 * 16 + wregister_0 * 2 + (sarows_1));
                          weight_tile[sarows_0][sarows_1][sarows_2][sacols_1] = globalbuffer_weight[(outregister_0 * 4 + (sarows_2*2 + sacols_1))][global_channel_index][wregister_1][sarows_0];
                        }  // sacols_1 (preload)
                      }  // sarows_2 (preload)
                    }  // sarows_1 (preload)
                  }  // sarows_0 (preload)

                  int output_col_base = globalbuffer_0 * 7;
                  // ---- Phase 1b: preload inputs — 42 elems, no M loop ----
                  // input_tile[3][2][7]: M absent (input is M-independent)
                  DTYPE input_tile[3][2][7];
                  #pragma GCC unroll 3
                  for (int sarows_0 = 0; sarows_0 < 3; ++sarows_0) {
                    #pragma GCC unroll 2
                    for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {
                      #pragma GCC unroll 7
                      for (int sacols_0 = 0; sacols_0 < 7; ++sacols_0) {
                        int local_channel_index = (wregister_0 * 2 + (sarows_1));
                        int input_col = output_col_base + sacols_0 + sarows_0;
                        input_tile[sarows_0][sarows_1][sacols_0] = globalbuffer_input[local_channel_index][(globalbuffer_1 + wregister_1)][input_col];
                      }  // sacols_0 (input preload)
                    }  // sarows_1 (input preload)
                  }  // sarows_0 (input preload)

                  // ---- Phase 2a: multiply — 168 independent products ----
                  // product[3][2][2][7][2]: GCC SROA → 168 scalar float regs
                  DTYPE product[3][2][2][7][2];
                  #pragma GCC unroll 3
                  for (int sarows_0 = 0; sarows_0 < 3; ++sarows_0) {  // S:3
                    #pragma GCC unroll 2
                    for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {  // C:2
                      #pragma GCC unroll 2
                      for (int sarows_2 = 0; sarows_2 < 2; ++sarows_2) {  // M:2
                        #pragma GCC unroll 7
                        for (int sacols_0 = 0; sacols_0 < 7; ++sacols_0) {  // Q:7
                          #pragma GCC unroll 2
                          for (int sacols_1 = 0; sacols_1 < 2; ++sacols_1) {  // M:2
                            DTYPE weight_value = weight_tile[sarows_0][sarows_1][sarows_2][sacols_1];
                            DTYPE input_value = input_tile[sarows_0][sarows_1][sacols_0];
                            product[sarows_0][sarows_1][sarows_2][sacols_0][sacols_1] = weight_value * input_value;
                          }  // sacols_1 (M:2)
                        }  // sacols_0 (Q:7)
                      }  // sarows_2 (M:2)
                    }  // sarows_1 (C:2)
                  }  // sarows_0 (S:3)

                  // ---- Phase 2b: accumulate — 168 independent, no RAW chain ----
                  #pragma GCC unroll 3
                  for (int sarows_0 = 0; sarows_0 < 3; ++sarows_0) {
                    #pragma GCC unroll 2
                    for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {
                      #pragma GCC unroll 2
                      for (int sarows_2 = 0; sarows_2 < 2; ++sarows_2) {
                        #pragma GCC unroll 7
                        for (int sacols_0 = 0; sacols_0 < 7; ++sacols_0) {
                          #pragma GCC unroll 2
                          for (int sacols_1 = 0; sacols_1 < 2; ++sacols_1) {
                            accumulator[outregister_0][sarows_0][sarows_1][sarows_2][sacols_0][sacols_1] += product[sarows_0][sarows_1][sarows_2][sacols_0][sacols_1];
                          }  // sacols_1
                        }  // sacols_0
                      }  // sarows_2
                    }  // sarows_1
                  }  // sarows_0

                }  // outregister_0
              }  // wregister_1
            }  // wregister_0

            // OutRegister_0 = M:16
            #pragma GCC nounroll
            for (int outregister_0 = 0; outregister_0 < 16; ++outregister_0) {
              // ---- reduction: 168 acc → 28 outputs (6 inputs each) ----
              DTYPE reduced_output[2][7][2];
              #pragma GCC unroll 2
              for (int sarows_2 = 0; sarows_2 < 2; ++sarows_2) {
                #pragma GCC unroll 7
                for (int sacols_0 = 0; sacols_0 < 7; ++sacols_0) {
                  #pragma GCC unroll 2
                  for (int sacols_1 = 0; sacols_1 < 2; ++sacols_1) {
                    DTYPE partial_sum_0_0 = accumulator[outregister_0][0][0][sarows_2][sacols_0][sacols_1] + accumulator[outregister_0][0][1][sarows_2][sacols_0][sacols_1];
                    DTYPE partial_sum_0_1 = accumulator[outregister_0][1][0][sarows_2][sacols_0][sacols_1] + accumulator[outregister_0][1][1][sarows_2][sacols_0][sacols_1];
                    DTYPE partial_sum_0_2 = accumulator[outregister_0][2][0][sarows_2][sacols_0][sacols_1] + accumulator[outregister_0][2][1][sarows_2][sacols_0][sacols_1];
                    DTYPE partial_sum_1_0 = partial_sum_0_0 + partial_sum_0_1;
                    DTYPE partial_sum_2_0 = partial_sum_1_0 + partial_sum_0_2;
                    reduced_output[sarows_2][sacols_0][sacols_1] = partial_sum_2_0;
                  }  // sacols_1 (reduction)
                }  // sacols_0 (reduction)
              }  // sarows_2 (reduction)

              // accumulate this pass into the partial-sum buffer
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][0][0] += reduced_output[0][0][0];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][0][1] += reduced_output[0][0][1];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][1][0] += reduced_output[0][1][0];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][1][1] += reduced_output[0][1][1];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][2][0] += reduced_output[0][2][0];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][2][1] += reduced_output[0][2][1];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][3][0] += reduced_output[0][3][0];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][3][1] += reduced_output[0][3][1];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][4][0] += reduced_output[0][4][0];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][4][1] += reduced_output[0][4][1];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][5][0] += reduced_output[0][5][0];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][5][1] += reduced_output[0][5][1];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][6][0] += reduced_output[0][6][0];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][6][1] += reduced_output[0][6][1];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][0][0] += reduced_output[1][0][0];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][0][1] += reduced_output[1][0][1];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][1][0] += reduced_output[1][1][0];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][1][1] += reduced_output[1][1][1];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][2][0] += reduced_output[1][2][0];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][2][1] += reduced_output[1][2][1];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][3][0] += reduced_output[1][3][0];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][3][1] += reduced_output[1][3][1];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][4][0] += reduced_output[1][4][0];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][4][1] += reduced_output[1][4][1];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][5][0] += reduced_output[1][5][0];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][5][1] += reduced_output[1][5][1];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][6][0] += reduced_output[1][6][0];
              globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][6][1] += reduced_output[1][6][1];

            }  // outregister_0
          }  // globalbuffer_1
        }  // globalbuffer_0
      }  // dram_1
      // drain partial-sum buffer -> DRAM (100352 elems)
      #pragma GCC nounroll
      for (int globalbuffer_0 = 0; globalbuffer_0 < 4; ++globalbuffer_0) {
        #pragma GCC nounroll
        for (int globalbuffer_1 = 0; globalbuffer_1 < 56; ++globalbuffer_1) {
          #pragma GCC nounroll
          for (int outregister_0 = 0; outregister_0 < 16; ++outregister_0) {
            int output_filter_tile = outregister_0;
            int output_row_tile = globalbuffer_1;
            int output_col_tile = (dram_0 * 4 + globalbuffer_0);
            int output_dram_offset = (output_filter_tile * Ptiles + output_row_tile) * Qtiles + output_col_tile;
            dram_output_p0[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][0][0];
            dram_output_p1[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][0][1];
            dram_output_p2[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][1][0];
            dram_output_p3[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][1][1];
            dram_output_p4[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][2][0];
            dram_output_p5[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][2][1];
            dram_output_p6[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][3][0];
            dram_output_p7[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][3][1];
            dram_output_p8[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][4][0];
            dram_output_p9[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][4][1];
            dram_output_p10[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][5][0];
            dram_output_p11[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][5][1];
            dram_output_p12[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][6][0];
            dram_output_p13[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][0][6][1];
            dram_output_p14[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][0][0];
            dram_output_p15[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][0][1];
            dram_output_p16[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][1][0];
            dram_output_p17[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][1][1];
            dram_output_p18[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][2][0];
            dram_output_p19[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][2][1];
            dram_output_p20[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][3][0];
            dram_output_p21[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][3][1];
            dram_output_p22[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][4][0];
            dram_output_p23[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][4][1];
            dram_output_p24[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][5][0];
            dram_output_p25[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][5][1];
            dram_output_p26[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][6][0];
            dram_output_p27[output_dram_offset] = globalbuffer_output[globalbuffer_0][globalbuffer_1][outregister_0][1][6][1];
          }
        }
      }

    }  // dram_0
}
