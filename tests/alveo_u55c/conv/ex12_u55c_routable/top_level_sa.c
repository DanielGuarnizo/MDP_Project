#define DTYPE float

/* AXI pragmas: inputs and outputs share bundles (time-multiplexed) */
#pragma HLS interface port = dram_input_p0 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_input_p1 mode = m_axi offset = direct bundle = gmem_1
#pragma HLS interface port = dram_input_p2 mode = m_axi offset = direct bundle = gmem_2
#pragma HLS interface port = dram_input_p3 mode = m_axi offset = direct bundle = gmem_3
#pragma HLS interface port = dram_input_p4 mode = m_axi offset = direct bundle = gmem_4
#pragma HLS interface port = dram_input_p5 mode = m_axi offset = direct bundle = gmem_5
#pragma HLS interface port = dram_input_p6 mode = m_axi offset = direct bundle = gmem_6
#pragma HLS interface port = dram_input_p7 mode = m_axi offset = direct bundle = gmem_7
#pragma HLS interface port = dram_weight_p0 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_weight_p1 mode = m_axi offset = direct bundle = gmem_1
#pragma HLS interface port = dram_weight_p2 mode = m_axi offset = direct bundle = gmem_2
#pragma HLS interface port = dram_weight_p3 mode = m_axi offset = direct bundle = gmem_3
#pragma HLS interface port = dram_weight_p4 mode = m_axi offset = direct bundle = gmem_4
#pragma HLS interface port = dram_weight_p5 mode = m_axi offset = direct bundle = gmem_5
#pragma HLS interface port = dram_weight_p6 mode = m_axi offset = direct bundle = gmem_6
#pragma HLS interface port = dram_weight_p7 mode = m_axi offset = direct bundle = gmem_7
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
#pragma HLS interface port = dram_output_p28 mode = m_axi offset = direct bundle = gmem_4
#pragma HLS interface port = dram_output_p29 mode = m_axi offset = direct bundle = gmem_5
#pragma HLS interface port = dram_output_p30 mode = m_axi offset = direct bundle = gmem_6
#pragma HLS interface port = dram_output_p31 mode = m_axi offset = direct bundle = gmem_7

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
static DTYPE bram_weight[64][64][3][3];
static DTYPE bram_input[64][16][10];
// Partial sums across the outermost reduction loop -- 7168 elems
// (28672 B). Required by FF's loop order; see _emit_buf_output_decl.
static DTYPE bram_output[4][14][4][2][2][8];
void top_level(DTYPE *dram_input_p0, DTYPE *dram_input_p1, DTYPE *dram_input_p2, DTYPE *dram_input_p3, DTYPE *dram_input_p4, DTYPE *dram_input_p5, DTYPE *dram_input_p6, DTYPE *dram_input_p7, DTYPE *dram_weight_p0, DTYPE *dram_weight_p1, DTYPE *dram_weight_p2, DTYPE *dram_weight_p3, DTYPE *dram_weight_p4, DTYPE *dram_weight_p5, DTYPE *dram_weight_p6, DTYPE *dram_weight_p7, DTYPE *dram_output_p0, DTYPE *dram_output_p1, DTYPE *dram_output_p2, DTYPE *dram_output_p3, DTYPE *dram_output_p4, DTYPE *dram_output_p5, DTYPE *dram_output_p6, DTYPE *dram_output_p7, DTYPE *dram_output_p8, DTYPE *dram_output_p9, DTYPE *dram_output_p10, DTYPE *dram_output_p11, DTYPE *dram_output_p12, DTYPE *dram_output_p13, DTYPE *dram_output_p14, DTYPE *dram_output_p15, DTYPE *dram_output_p16, DTYPE *dram_output_p17, DTYPE *dram_output_p18, DTYPE *dram_output_p19, DTYPE *dram_output_p20, DTYPE *dram_output_p21, DTYPE *dram_output_p22, DTYPE *dram_output_p23, DTYPE *dram_output_p24, DTYPE *dram_output_p25, DTYPE *dram_output_p26, DTYPE *dram_output_p27, DTYPE *dram_output_p28, DTYPE *dram_output_p29, DTYPE *dram_output_p30, DTYPE *dram_output_p31)
{
    // SA (weight-preload) Eyeriss CONV — loop structure mirrors FF mapping hierarchy
    const int M=64, P=56, Q=56, C=64, R=3, S=3;
    const int H=58, W=58;
    const int Ptiles=56, Qtiles=28;
    const int input_ports=8;

    // sarows_0 → SARows_0 = C:8
    // sarows_1 → SARows_1 = M:2
    // sacols_0 → SACols_0 = Q:2
    // sacols_1 → SACols_1 = M:8
    // 256 PE accumulators: accumulator[4][8][2][2][8]
    DTYPE accumulator[4][8][2][2][8];

    // ---- GlobalBuffer weight preload: wt_ideal = 64*64*3*3 AXI reads ----
    for (int _gm = 0; _gm < 64; ++_gm) {
      for (int _gc = 0; _gc < 64; ++_gc) {
        for (int _gr = 0; _gr < 3; ++_gr) {
          for (int _gs = 0; _gs < 3; ++_gs) {
            int weight_port_index = _gc % 8;
            int _cb = _gc / 8;
            int _wa = (_gm * ((64 + 8 - 1) / 8) + _cb) * (3 * 3) + _gr * 3 + _gs;
            switch(weight_port_index) {
              case 0: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p0[_wa]; break;
              case 1: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p1[_wa]; break;
              case 2: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p2[_wa]; break;
              case 3: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p3[_wa]; break;
              case 4: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p4[_wa]; break;
              case 5: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p5[_wa]; break;
              case 6: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p6[_wa]; break;
              case 7: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p7[_wa]; break;
              default: bram_weight[_gm][_gc][_gr][_gs] = 0.0f; break;
            }
          }
        }
      }
    }

    // DRAM_0 = P:4
    #pragma GCC nounroll
    for (int dram_0 = 0; dram_0 < 4; ++dram_0) {
      // DRAM_1 = Q:7
      #pragma GCC nounroll
      for (int dram_1 = 0; dram_1 < 7; ++dram_1) {
        // zero partial sums for this output tile
        #pragma GCC nounroll
        for (int z_bram_1 = 0; z_bram_1 < 4; ++z_bram_1) {
          #pragma GCC nounroll
          for (int z_bram_2 = 0; z_bram_2 < 14; ++z_bram_2) {
            #pragma GCC nounroll
            for (int z_outregister_0 = 0; z_outregister_0 < 4; ++z_outregister_0) {
              #pragma GCC unroll 2
              for (int z_sarows_1 = 0; z_sarows_1 < 2; ++z_sarows_1) {
                #pragma GCC unroll 2
                for (int z_sacols_0 = 0; z_sacols_0 < 2; ++z_sacols_0) {
                  #pragma GCC unroll 8
                  for (int z_sacols_1 = 0; z_sacols_1 < 8; ++z_sacols_1) {
                    bram_output[z_bram_1][z_bram_2][z_outregister_0][z_sarows_1][z_sacols_0][z_sacols_1] = 0.0f;
                  }
                }
              }
            }
          }
        }

        // ---- input tile preload: [64][16][10] = 10240 elems (full tensor would be 215296) ----
        for (int _gc = 0; _gc < 64; ++_gc) {
          for (int _gr = 0; _gr < 16; ++_gr) {
            for (int _gw = 0; _gw < 10; ++_gw) {
              int _sr = (dram_0) * 14 + _gr;   // global input row
              int _sw = (dram_1) * 8 + _gw;   // global input col
              if (_sr < 58 && _sw < 58) {
                int _sc = _gc;   // global channel
                int input_port_index = _sc % 8;
                int _cb = _sc / 8;
                int _ia = _cb * (58 * 58) + _sr * 58 + _sw;
                switch(input_port_index) {
                  case 0: bram_input[_gc][_gr][_gw] = dram_input_p0[_ia]; break;
                  case 1: bram_input[_gc][_gr][_gw] = dram_input_p1[_ia]; break;
                  case 2: bram_input[_gc][_gr][_gw] = dram_input_p2[_ia]; break;
                  case 3: bram_input[_gc][_gr][_gw] = dram_input_p3[_ia]; break;
                  case 4: bram_input[_gc][_gr][_gw] = dram_input_p4[_ia]; break;
                  case 5: bram_input[_gc][_gr][_gw] = dram_input_p5[_ia]; break;
                  case 6: bram_input[_gc][_gr][_gw] = dram_input_p6[_ia]; break;
                  case 7: bram_input[_gc][_gr][_gw] = dram_input_p7[_ia]; break;
                  default: bram_input[_gc][_gr][_gw] = 0.0f; break;
                }
              } else {
                bram_input[_gc][_gr][_gw] = 0.0f;  // halo past the edge
              }
            }
          }
        }

        // BRAM_0 = S:3
        #pragma GCC nounroll
        for (int bram_0 = 0; bram_0 < 3; ++bram_0) {
          // BRAM_1 = Q:4
          #pragma GCC nounroll
          for (int bram_1 = 0; bram_1 < 4; ++bram_1) {
            // BRAM_2 = P:14
            #pragma GCC nounroll
            for (int bram_2 = 0; bram_2 < 14; ++bram_2) {
              // Zero 256 PE accumulators (fully unrolled so SRA keeps them in registers)
              #pragma GCC unroll 4
              for (int outregister_0 = 0; outregister_0 < 4; ++outregister_0) {
                #pragma GCC unroll 8
                for (int sarows_0 = 0; sarows_0 < 8; ++sarows_0) {
                  #pragma GCC unroll 2
                  for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {
                    #pragma GCC unroll 2
                    for (int sacols_0 = 0; sacols_0 < 2; ++sacols_0) {
                      #pragma GCC unroll 8
                      for (int sacols_1 = 0; sacols_1 < 8; ++sacols_1) {
                        accumulator[outregister_0][sarows_0][sarows_1][sacols_0][sacols_1] = 0.0f;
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
                  // OutRegister_0 = M:4
                  #pragma GCC unroll 4
                  for (int outregister_0 = 0; outregister_0 < 4; ++outregister_0) {
                    // ---- Phase 1: preload weights — 128 elems, no Q loop ----
                    // weight_tile[8][2][8]: level-indexed, Q absent (weight is Q-independent)
                    DTYPE weight_tile[8][2][8];
                    #pragma GCC unroll 8
                    for (int sarows_0 = 0; sarows_0 < 8; ++sarows_0) {
                      #pragma GCC unroll 2
                      for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {
                        #pragma GCC unroll 8
                        for (int sacols_1 = 0; sacols_1 < 8; ++sacols_1) {
                          int global_channel_index = (wregister_0 * 8 + (sarows_0));
                          weight_tile[sarows_0][sarows_1][sacols_1] = bram_weight[(outregister_0 * 16 + (sarows_1*8 + sacols_1))][global_channel_index][wregister_1][(bram_0 * 1 + (0))];
                        }  // sacols_1 (preload)
                      }  // sarows_1 (preload)
                    }  // sarows_0 (preload)

                    int output_col_base = bram_1 * 2;
                    // ---- Phase 1b: preload inputs — 16 elems, no M loop ----
                    // input_tile[8][2]: M absent (input is M-independent)
                    DTYPE input_tile[8][2];
                    #pragma GCC unroll 8
                    for (int sarows_0 = 0; sarows_0 < 8; ++sarows_0) {
                      #pragma GCC unroll 2
                      for (int sacols_0 = 0; sacols_0 < 2; ++sacols_0) {
                        int local_channel_index = (wregister_0 * 8 + (sarows_0));
                        int input_col = output_col_base + sacols_0 + (bram_0 * 1 + (0));
                        input_tile[sarows_0][sacols_0] = bram_input[local_channel_index][(bram_2 + wregister_1)][input_col];
                      }  // sacols_0 (input preload)
                    }  // sarows_0 (input preload)

                    // ---- Phase 2a: multiply — 256 independent products ----
                    // product[8][2][2][8]: GCC SROA → 256 scalar float regs
                    DTYPE product[8][2][2][8];
                    #pragma GCC unroll 8
                    for (int sarows_0 = 0; sarows_0 < 8; ++sarows_0) {  // C:8
                      #pragma GCC unroll 2
                      for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {  // M:2
                        #pragma GCC unroll 2
                        for (int sacols_0 = 0; sacols_0 < 2; ++sacols_0) {  // Q:2
                          #pragma GCC unroll 8
                          for (int sacols_1 = 0; sacols_1 < 8; ++sacols_1) {  // M:8
                            DTYPE weight_value = weight_tile[sarows_0][sarows_1][sacols_1];
                            DTYPE input_value = input_tile[sarows_0][sacols_0];
                            product[sarows_0][sarows_1][sacols_0][sacols_1] = weight_value * input_value;
                          }  // sacols_1 (M:8)
                        }  // sacols_0 (Q:2)
                      }  // sarows_1 (M:2)
                    }  // sarows_0 (C:8)

                    // ---- Phase 2b: accumulate — 256 independent, no RAW chain ----
                    #pragma GCC unroll 8
                    for (int sarows_0 = 0; sarows_0 < 8; ++sarows_0) {
                      #pragma GCC unroll 2
                      for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {
                        #pragma GCC unroll 2
                        for (int sacols_0 = 0; sacols_0 < 2; ++sacols_0) {
                          #pragma GCC unroll 8
                          for (int sacols_1 = 0; sacols_1 < 8; ++sacols_1) {
                            accumulator[outregister_0][sarows_0][sarows_1][sacols_0][sacols_1] += product[sarows_0][sarows_1][sacols_0][sacols_1];
                          }  // sacols_1
                        }  // sacols_0
                      }  // sarows_1
                    }  // sarows_0

                  }  // outregister_0
                }  // wregister_1
              }  // wregister_0

              // OutRegister_0 = M:4
              #pragma GCC unroll 4
              for (int outregister_0 = 0; outregister_0 < 4; ++outregister_0) {
                // ---- reduction: 256 acc → 32 outputs (8 inputs each) ----
                DTYPE reduced_output[2][2][8];
                #pragma GCC unroll 2
                for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {
                  #pragma GCC unroll 2
                  for (int sacols_0 = 0; sacols_0 < 2; ++sacols_0) {
                    #pragma GCC unroll 8
                    for (int sacols_1 = 0; sacols_1 < 8; ++sacols_1) {
                      DTYPE partial_sum_0_0 = accumulator[outregister_0][0][sarows_1][sacols_0][sacols_1] + accumulator[outregister_0][1][sarows_1][sacols_0][sacols_1];
                      DTYPE partial_sum_0_1 = accumulator[outregister_0][2][sarows_1][sacols_0][sacols_1] + accumulator[outregister_0][3][sarows_1][sacols_0][sacols_1];
                      DTYPE partial_sum_0_2 = accumulator[outregister_0][4][sarows_1][sacols_0][sacols_1] + accumulator[outregister_0][5][sarows_1][sacols_0][sacols_1];
                      DTYPE partial_sum_0_3 = accumulator[outregister_0][6][sarows_1][sacols_0][sacols_1] + accumulator[outregister_0][7][sarows_1][sacols_0][sacols_1];
                      DTYPE partial_sum_1_0 = partial_sum_0_0 + partial_sum_0_1;
                      DTYPE partial_sum_1_1 = partial_sum_0_2 + partial_sum_0_3;
                      DTYPE partial_sum_2_0 = partial_sum_1_0 + partial_sum_1_1;
                      reduced_output[sarows_1][sacols_0][sacols_1] = partial_sum_2_0;
                    }  // sacols_1 (reduction)
                  }  // sacols_0 (reduction)
                }  // sarows_1 (reduction)

                // accumulate this pass into the partial-sum buffer
                #pragma GCC unroll 2
                for (int a_sarows_1 = 0; a_sarows_1 < 2; ++a_sarows_1) {
                  #pragma GCC unroll 2
                  for (int a_sacols_0 = 0; a_sacols_0 < 2; ++a_sacols_0) {
                    #pragma GCC unroll 8
                    for (int a_sacols_1 = 0; a_sacols_1 < 8; ++a_sacols_1) {
                      bram_output[bram_1][bram_2][outregister_0][a_sarows_1][a_sacols_0][a_sacols_1] += reduced_output[a_sarows_1][a_sacols_0][a_sacols_1];
                    }
                  }
                }

              }  // outregister_0
            }  // bram_2
          }  // bram_1
        }  // bram_0
        // drain partial-sum buffer -> DRAM (7168 elems)
        #pragma GCC nounroll
        for (int bram_1 = 0; bram_1 < 4; ++bram_1) {
          #pragma GCC nounroll
          for (int bram_2 = 0; bram_2 < 14; ++bram_2) {
            #pragma GCC nounroll
            for (int outregister_0 = 0; outregister_0 < 4; ++outregister_0) {
              int output_filter_tile = outregister_0;
              int output_row_tile = (dram_0 * 14 + bram_2);
              int output_col_tile = (dram_1 * 4 + bram_1);
              int output_dram_offset = (output_filter_tile * Ptiles + output_row_tile) * Qtiles + output_col_tile;
              dram_output_p0[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][0][0];
              dram_output_p1[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][0][1];
              dram_output_p2[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][0][2];
              dram_output_p3[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][0][3];
              dram_output_p4[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][0][4];
              dram_output_p5[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][0][5];
              dram_output_p6[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][0][6];
              dram_output_p7[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][0][7];
              dram_output_p8[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][1][0];
              dram_output_p9[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][1][1];
              dram_output_p10[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][1][2];
              dram_output_p11[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][1][3];
              dram_output_p12[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][1][4];
              dram_output_p13[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][1][5];
              dram_output_p14[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][1][6];
              dram_output_p15[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][0][1][7];
              dram_output_p16[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][0][0];
              dram_output_p17[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][0][1];
              dram_output_p18[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][0][2];
              dram_output_p19[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][0][3];
              dram_output_p20[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][0][4];
              dram_output_p21[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][0][5];
              dram_output_p22[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][0][6];
              dram_output_p23[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][0][7];
              dram_output_p24[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][1][0];
              dram_output_p25[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][1][1];
              dram_output_p26[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][1][2];
              dram_output_p27[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][1][3];
              dram_output_p28[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][1][4];
              dram_output_p29[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][1][5];
              dram_output_p30[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][1][6];
              dram_output_p31[output_dram_offset] = bram_output[bram_1][bram_2][outregister_0][1][1][7];
            }
          }
        }

      }  // dram_1
    }  // dram_0
}
