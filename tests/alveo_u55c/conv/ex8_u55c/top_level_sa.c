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
static DTYPE bram_weight[4][8][3][3];
static DTYPE bram_input[8][6][6];
// Partial sums across the outermost reduction loop -- 64 elems
// (256 B). Required by FF's loop order; see _emit_buf_output_decl.
static DTYPE bram_output[4][4][4];
void top_level(DTYPE *dram_input_p0, DTYPE *dram_input_p1, DTYPE *dram_input_p2, DTYPE *dram_input_p3, DTYPE *dram_input_p4, DTYPE *dram_input_p5, DTYPE *dram_input_p6, DTYPE *dram_input_p7, DTYPE *dram_weight_p0, DTYPE *dram_weight_p1, DTYPE *dram_weight_p2, DTYPE *dram_weight_p3, DTYPE *dram_weight_p4, DTYPE *dram_weight_p5, DTYPE *dram_weight_p6, DTYPE *dram_weight_p7, DTYPE *dram_output_p0, DTYPE *dram_output_p1, DTYPE *dram_output_p2, DTYPE *dram_output_p3, DTYPE *dram_output_p4, DTYPE *dram_output_p5, DTYPE *dram_output_p6, DTYPE *dram_output_p7, DTYPE *dram_output_p8, DTYPE *dram_output_p9, DTYPE *dram_output_p10, DTYPE *dram_output_p11, DTYPE *dram_output_p12, DTYPE *dram_output_p13, DTYPE *dram_output_p14, DTYPE *dram_output_p15)
{
    // SA (weight-preload) Eyeriss CONV — loop structure mirrors FF mapping hierarchy
    const int M=4, P=4, Q=4, C=8, R=3, S=3;
    const int H=6, W=6;
    const int Ptiles=4, Qtiles=1;
    const int input_ports=8;

    // sarows_0 → SARows_0 = S:3
    // sarows_1 → SARows_1 = C:8
    // sacols_0 → SACols_0 = Q:4
    // sacols_1 → SACols_1 = M:4
    // 384 PE accumulators: accumulator[4][3][8][4][4]
    DTYPE accumulator[4][3][8][4][4];

    // ---- GlobalBuffer weight preload: wt_ideal = 4*8*3*3 AXI reads ----
    for (int _gm = 0; _gm < 4; ++_gm) {
      for (int _gc = 0; _gc < 8; ++_gc) {
        for (int _gr = 0; _gr < 3; ++_gr) {
          for (int _gs = 0; _gs < 3; ++_gs) {
            int weight_port_index = _gc % 8;
            int _cb = _gc / 8;
            int _wa = (_gm * ((8 + 8 - 1) / 8) + _cb) * (3 * 3) + _gr * 3 + _gs;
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

    // zero partial sums for this output tile
    #pragma GCC nounroll
    for (int z_bram_1 = 0; z_bram_1 < 4; ++z_bram_1) {
      #pragma GCC unroll 4
      for (int z_sacols_0 = 0; z_sacols_0 < 4; ++z_sacols_0) {
        #pragma GCC unroll 4
        for (int z_sacols_1 = 0; z_sacols_1 < 4; ++z_sacols_1) {
          bram_output[z_bram_1][z_sacols_0][z_sacols_1] = 0.0f;
        }
      }
    }

    // Zero 384 PE accumulators (fully unrolled so SRA keeps them in registers)
    #pragma GCC unroll 4
    for (int bram_1 = 0; bram_1 < 4; ++bram_1) {
      #pragma GCC unroll 3
      for (int sarows_0 = 0; sarows_0 < 3; ++sarows_0) {
        #pragma GCC unroll 8
        for (int sarows_1 = 0; sarows_1 < 8; ++sarows_1) {
          #pragma GCC unroll 4
          for (int sacols_0 = 0; sacols_0 < 4; ++sacols_0) {
            #pragma GCC unroll 4
            for (int sacols_1 = 0; sacols_1 < 4; ++sacols_1) {
              accumulator[bram_1][sarows_0][sarows_1][sacols_0][sacols_1] = 0.0f;
            }
          }
        }
      }
    }

    // ---- input tile preload: [8][6][6] = 288 elems (full tensor would be 288) ----
    for (int _gc = 0; _gc < 8; ++_gc) {
      for (int _gr = 0; _gr < 6; ++_gr) {
        for (int _gw = 0; _gw < 6; ++_gw) {
          int _sr = _gr;   // global input row
          int _sw = _gw;   // global input col
          if (_sr < 6 && _sw < 6) {
            int _sc = _gc;   // global channel
            int input_port_index = _sc % 8;
            int _cb = _sc / 8;
            int _ia = _cb * (6 * 6) + _sr * 6 + _sw;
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

    // BRAM_0 = R:3
    #pragma GCC nounroll
    for (int bram_0 = 0; bram_0 < 3; ++bram_0) {
      // BRAM_1 = P:4
      #pragma GCC nounroll
      for (int bram_1 = 0; bram_1 < 4; ++bram_1) {
        // ---- Phase 1: preload weights — 96 elems, no Q loop ----
        // weight_tile[3][8][4]: level-indexed, Q absent (weight is Q-independent)
        DTYPE weight_tile[3][8][4];
        #pragma GCC unroll 3
        for (int sarows_0 = 0; sarows_0 < 3; ++sarows_0) {
          #pragma GCC unroll 8
          for (int sarows_1 = 0; sarows_1 < 8; ++sarows_1) {
            #pragma GCC unroll 4
            for (int sacols_1 = 0; sacols_1 < 4; ++sacols_1) {
              int global_channel_index = (sarows_1);
              weight_tile[sarows_0][sarows_1][sacols_1] = bram_weight[(sacols_1)][global_channel_index][bram_0 * 1][sarows_0];
            }  // sacols_1 (preload)
          }  // sarows_1 (preload)
        }  // sarows_0 (preload)

        int output_col_base = 0;
        // ---- Phase 1b: preload inputs — 96 elems, no M loop ----
        // input_tile[3][8][4]: M absent (input is M-independent)
        DTYPE input_tile[3][8][4];
        #pragma GCC unroll 3
        for (int sarows_0 = 0; sarows_0 < 3; ++sarows_0) {
          #pragma GCC unroll 8
          for (int sarows_1 = 0; sarows_1 < 8; ++sarows_1) {
            #pragma GCC unroll 4
            for (int sacols_0 = 0; sacols_0 < 4; ++sacols_0) {
              int local_channel_index = (sarows_1);
              int input_col = output_col_base + sacols_0 + sarows_0;
              input_tile[sarows_0][sarows_1][sacols_0] = bram_input[local_channel_index][(bram_1 + bram_0)][input_col];
            }  // sacols_0 (input preload)
          }  // sarows_1 (input preload)
        }  // sarows_0 (input preload)

        // ---- Phase 2a: multiply — 384 independent products ----
        // product[3][8][4][4]: GCC SROA → 384 scalar float regs
        DTYPE product[3][8][4][4];
        #pragma GCC unroll 3
        for (int sarows_0 = 0; sarows_0 < 3; ++sarows_0) {  // S:3
          #pragma GCC unroll 8
          for (int sarows_1 = 0; sarows_1 < 8; ++sarows_1) {  // C:8
            #pragma GCC unroll 4
            for (int sacols_0 = 0; sacols_0 < 4; ++sacols_0) {  // Q:4
              #pragma GCC unroll 4
              for (int sacols_1 = 0; sacols_1 < 4; ++sacols_1) {  // M:4
                DTYPE weight_value = weight_tile[sarows_0][sarows_1][sacols_1];
                DTYPE input_value = input_tile[sarows_0][sarows_1][sacols_0];
                product[sarows_0][sarows_1][sacols_0][sacols_1] = weight_value * input_value;
              }  // sacols_1 (M:4)
            }  // sacols_0 (Q:4)
          }  // sarows_1 (C:8)
        }  // sarows_0 (S:3)

        // ---- Phase 2b: accumulate — 384 independent, no RAW chain ----
        #pragma GCC unroll 3
        for (int sarows_0 = 0; sarows_0 < 3; ++sarows_0) {
          #pragma GCC unroll 8
          for (int sarows_1 = 0; sarows_1 < 8; ++sarows_1) {
            #pragma GCC unroll 4
            for (int sacols_0 = 0; sacols_0 < 4; ++sacols_0) {
              #pragma GCC unroll 4
              for (int sacols_1 = 0; sacols_1 < 4; ++sacols_1) {
                accumulator[bram_1][sarows_0][sarows_1][sacols_0][sacols_1] += product[sarows_0][sarows_1][sacols_0][sacols_1];
              }  // sacols_1
            }  // sacols_0
          }  // sarows_1
        }  // sarows_0

      }  // bram_1
    }  // bram_0

    // BRAM_1 = P:4
    #pragma GCC nounroll
    for (int bram_1 = 0; bram_1 < 4; ++bram_1) {
      // ---- reduction: 384 acc → 16 outputs (24 inputs each) ----
      DTYPE reduced_output[4][4];
      #pragma GCC unroll 4
      for (int sacols_0 = 0; sacols_0 < 4; ++sacols_0) {
        #pragma GCC unroll 4
        for (int sacols_1 = 0; sacols_1 < 4; ++sacols_1) {
          DTYPE partial_sum_0_0 = accumulator[bram_1][0][0][sacols_0][sacols_1] + accumulator[bram_1][0][1][sacols_0][sacols_1];
          DTYPE partial_sum_0_1 = accumulator[bram_1][0][2][sacols_0][sacols_1] + accumulator[bram_1][0][3][sacols_0][sacols_1];
          DTYPE partial_sum_0_2 = accumulator[bram_1][0][4][sacols_0][sacols_1] + accumulator[bram_1][0][5][sacols_0][sacols_1];
          DTYPE partial_sum_0_3 = accumulator[bram_1][0][6][sacols_0][sacols_1] + accumulator[bram_1][0][7][sacols_0][sacols_1];
          DTYPE partial_sum_0_4 = accumulator[bram_1][1][0][sacols_0][sacols_1] + accumulator[bram_1][1][1][sacols_0][sacols_1];
          DTYPE partial_sum_0_5 = accumulator[bram_1][1][2][sacols_0][sacols_1] + accumulator[bram_1][1][3][sacols_0][sacols_1];
          DTYPE partial_sum_0_6 = accumulator[bram_1][1][4][sacols_0][sacols_1] + accumulator[bram_1][1][5][sacols_0][sacols_1];
          DTYPE partial_sum_0_7 = accumulator[bram_1][1][6][sacols_0][sacols_1] + accumulator[bram_1][1][7][sacols_0][sacols_1];
          DTYPE partial_sum_0_8 = accumulator[bram_1][2][0][sacols_0][sacols_1] + accumulator[bram_1][2][1][sacols_0][sacols_1];
          DTYPE partial_sum_0_9 = accumulator[bram_1][2][2][sacols_0][sacols_1] + accumulator[bram_1][2][3][sacols_0][sacols_1];
          DTYPE partial_sum_0_10 = accumulator[bram_1][2][4][sacols_0][sacols_1] + accumulator[bram_1][2][5][sacols_0][sacols_1];
          DTYPE partial_sum_0_11 = accumulator[bram_1][2][6][sacols_0][sacols_1] + accumulator[bram_1][2][7][sacols_0][sacols_1];
          DTYPE partial_sum_1_0 = partial_sum_0_0 + partial_sum_0_1;
          DTYPE partial_sum_1_1 = partial_sum_0_2 + partial_sum_0_3;
          DTYPE partial_sum_1_2 = partial_sum_0_4 + partial_sum_0_5;
          DTYPE partial_sum_1_3 = partial_sum_0_6 + partial_sum_0_7;
          DTYPE partial_sum_1_4 = partial_sum_0_8 + partial_sum_0_9;
          DTYPE partial_sum_1_5 = partial_sum_0_10 + partial_sum_0_11;
          DTYPE partial_sum_2_0 = partial_sum_1_0 + partial_sum_1_1;
          DTYPE partial_sum_2_1 = partial_sum_1_2 + partial_sum_1_3;
          DTYPE partial_sum_2_2 = partial_sum_1_4 + partial_sum_1_5;
          DTYPE partial_sum_3_0 = partial_sum_2_0 + partial_sum_2_1;
          DTYPE partial_sum_4_0 = partial_sum_3_0 + partial_sum_2_2;
          reduced_output[sacols_0][sacols_1] = partial_sum_4_0;
        }  // sacols_1 (reduction)
      }  // sacols_0 (reduction)

      // accumulate this pass into the partial-sum buffer
      #pragma GCC unroll 4
      for (int a_sacols_0 = 0; a_sacols_0 < 4; ++a_sacols_0) {
        #pragma GCC unroll 4
        for (int a_sacols_1 = 0; a_sacols_1 < 4; ++a_sacols_1) {
          bram_output[bram_1][a_sacols_0][a_sacols_1] += reduced_output[a_sacols_0][a_sacols_1];
        }
      }

    }  // bram_1
    // drain partial-sum buffer -> DRAM (64 elems)
    #pragma GCC nounroll
    for (int bram_1 = 0; bram_1 < 4; ++bram_1) {
      int output_filter_tile = 0;
      int output_row_tile = bram_1;
      int output_col_tile = 0;
      int output_dram_offset = (output_filter_tile * Ptiles + output_row_tile) * Qtiles + output_col_tile;
      #pragma GCC unroll 4
      for (int d_sacols_0 = 0; d_sacols_0 < 4; ++d_sacols_0) {
        #pragma GCC unroll 4
        for (int d_sacols_1 = 0; d_sacols_1 < 4; ++d_sacols_1) {
          int output_bank = d_sacols_0*4 + d_sacols_1;
          int output_port_index = output_bank % 16;
          switch(output_port_index) {
            case 0: dram_output_p0[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 1: dram_output_p1[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 2: dram_output_p2[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 3: dram_output_p3[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 4: dram_output_p4[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 5: dram_output_p5[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 6: dram_output_p6[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 7: dram_output_p7[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 8: dram_output_p8[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 9: dram_output_p9[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 10: dram_output_p10[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 11: dram_output_p11[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 12: dram_output_p12[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 13: dram_output_p13[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 14: dram_output_p14[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
            case 15: dram_output_p15[output_dram_offset] = bram_output[bram_1][d_sacols_0][d_sacols_1]; break;
          }
        }
      }
    }

}
