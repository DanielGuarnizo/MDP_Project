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
static DTYPE bram_weight[4][8][3][6];
static DTYPE bram_input[8][6][9];
void top_level(DTYPE *dram_input_p0, DTYPE *dram_input_p1, DTYPE *dram_input_p2, DTYPE *dram_input_p3, DTYPE *dram_input_p4, DTYPE *dram_input_p5, DTYPE *dram_input_p6, DTYPE *dram_input_p7, DTYPE *dram_weight_p0, DTYPE *dram_weight_p1, DTYPE *dram_weight_p2, DTYPE *dram_weight_p3, DTYPE *dram_weight_p4, DTYPE *dram_weight_p5, DTYPE *dram_weight_p6, DTYPE *dram_weight_p7, DTYPE *dram_output_p0, DTYPE *dram_output_p1, DTYPE *dram_output_p2, DTYPE *dram_output_p3, DTYPE *dram_output_p4, DTYPE *dram_output_p5, DTYPE *dram_output_p6, DTYPE *dram_output_p7, DTYPE *dram_output_p8, DTYPE *dram_output_p9, DTYPE *dram_output_p10, DTYPE *dram_output_p11, DTYPE *dram_output_p12, DTYPE *dram_output_p13, DTYPE *dram_output_p14, DTYPE *dram_output_p15)
{
    // SA (weight-preload) Eyeriss CONV — loop structure mirrors FF mapping hierarchy
    const int M=4, P=4, Q=4, C=8, R=3, S=6;
    const int H=6, W=9;
    const int Ptiles=4, Qtiles=1;
    const int input_ports=8;

    // sarows_0 → SARows_0 = S:6
    // sarows_1 → SARows_1 = C:8
    // sacols_0 → SACols_0 = Q:4
    // sacols_1 → SACols_1 = M:4
    // 768 PE accumulators: accumulator[6][8][4][4]
    DTYPE accumulator[6][8][4][4];

    // ---- GlobalBuffer weight preload: wt_ideal = 4*8*3*6 AXI reads ----
    for (int _gm = 0; _gm < 4; ++_gm) {
      for (int _gc = 0; _gc < 8; ++_gc) {
        for (int _gr = 0; _gr < 3; ++_gr) {
          for (int _gs = 0; _gs < 6; ++_gs) {
            int weight_port_index = _gc % 8;
            int _cb = _gc / 8;
            int _wa = (_gm * ((8 + 8 - 1) / 8) + _cb) * (3 * 6) + _gr * 6 + _gs;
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

    // ---- Phase 1 (hoisted): preload ALL weights this M-tile needs ----
    // hoisted above nest[0] (bram_0): tile 192 x 3 = 576 elems (2304 B) <= budget 8192
    // Invariant in the P/Q loops below, so filled once here instead
    // of once per P/Q iteration.
    DTYPE weight_tile[3][6][8][4];
    // WRegister → R:3
    #pragma GCC nounroll
    for (int wregister_0 = 0; wregister_0 < 3; ++wregister_0) {
      #pragma GCC unroll 6
      for (int sarows_0 = 0; sarows_0 < 6; ++sarows_0) {
        #pragma GCC unroll 8
        for (int sarows_1 = 0; sarows_1 < 8; ++sarows_1) {
          #pragma GCC unroll 4
          for (int sacols_1 = 0; sacols_1 < 4; ++sacols_1) {
            int global_channel_index = (sarows_1);
            weight_tile[wregister_0][sarows_0][sarows_1][sacols_1] = bram_weight[(sacols_1)][global_channel_index][wregister_0][sarows_0];
          }  // sacols_1 (hoisted preload)
        }  // sarows_1 (hoisted preload)
      }  // sarows_0 (hoisted preload)
    }  // wregister_0 (hoisted preload)

    // ---- input tile preload: [8][6][9] = 432 elems (full tensor would be 432) ----
    for (int _gc = 0; _gc < 8; ++_gc) {
      for (int _gr = 0; _gr < 6; ++_gr) {
        for (int _gw = 0; _gw < 9; ++_gw) {
          int _sr = _gr;   // global input row
          int _sw = _gw;   // global input col
          if (_sr < 6 && _sw < 9) {
            int _sc = _gc;   // global channel
            int input_port_index = _sc % 8;
            int _cb = _sc / 8;
            int _ia = _cb * (6 * 9) + _sr * 9 + _sw;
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

    // BRAM_0 = P:4
    #pragma GCC nounroll
    for (int bram_0 = 0; bram_0 < 4; ++bram_0) {
      // Zero 768 PE accumulators (fully unrolled so SRA keeps them in registers)
      #pragma GCC unroll 6
      for (int sarows_0 = 0; sarows_0 < 6; ++sarows_0) {
        #pragma GCC unroll 8
        for (int sarows_1 = 0; sarows_1 < 8; ++sarows_1) {
          #pragma GCC unroll 4
          for (int sacols_0 = 0; sacols_0 < 4; ++sacols_0) {
            #pragma GCC unroll 4
            for (int sacols_1 = 0; sacols_1 < 4; ++sacols_1) {
              accumulator[sarows_0][sarows_1][sacols_0][sacols_1] = 0.0f;
            }
          }
        }
      }

      // WRegister → R:3
      #pragma GCC nounroll
      for (int wregister_0 = 0; wregister_0 < 3; ++wregister_0) {
        // ---- Phase 1 hoisted above the P/Q loops (weights are P/Q-invariant); weight_tile[3][6][8][4] declared there ----

        int output_col_base = 0;
        // ---- Phase 1b: preload inputs — 192 elems, no M loop ----
        // input_tile[6][8][4]: M absent (input is M-independent)
        DTYPE input_tile[6][8][4];
        #pragma GCC unroll 6
        for (int sarows_0 = 0; sarows_0 < 6; ++sarows_0) {
          #pragma GCC unroll 8
          for (int sarows_1 = 0; sarows_1 < 8; ++sarows_1) {
            #pragma GCC unroll 4
            for (int sacols_0 = 0; sacols_0 < 4; ++sacols_0) {
              int local_channel_index = (sarows_1);
              int input_col = output_col_base + sacols_0 + sarows_0;
              input_tile[sarows_0][sarows_1][sacols_0] = bram_input[local_channel_index][(bram_0 + wregister_0)][input_col];
            }  // sacols_0 (input preload)
          }  // sarows_1 (input preload)
        }  // sarows_0 (input preload)

        // ---- Phase 2a: multiply — 768 independent products ----
        // product[6][8][4][4]: GCC SROA → 768 scalar float regs
        DTYPE product[6][8][4][4];
        #pragma GCC unroll 6
        for (int sarows_0 = 0; sarows_0 < 6; ++sarows_0) {  // S:6
          #pragma GCC unroll 8
          for (int sarows_1 = 0; sarows_1 < 8; ++sarows_1) {  // C:8
            #pragma GCC unroll 4
            for (int sacols_0 = 0; sacols_0 < 4; ++sacols_0) {  // Q:4
              #pragma GCC unroll 4
              for (int sacols_1 = 0; sacols_1 < 4; ++sacols_1) {  // M:4
                DTYPE weight_value = weight_tile[wregister_0][sarows_0][sarows_1][sacols_1];
                DTYPE input_value = input_tile[sarows_0][sarows_1][sacols_0];
                product[sarows_0][sarows_1][sacols_0][sacols_1] = weight_value * input_value;
              }  // sacols_1 (M:4)
            }  // sacols_0 (Q:4)
          }  // sarows_1 (C:8)
        }  // sarows_0 (S:6)

        // ---- Phase 2b: accumulate — 768 independent, no RAW chain ----
        #pragma GCC unroll 6
        for (int sarows_0 = 0; sarows_0 < 6; ++sarows_0) {
          #pragma GCC unroll 8
          for (int sarows_1 = 0; sarows_1 < 8; ++sarows_1) {
            #pragma GCC unroll 4
            for (int sacols_0 = 0; sacols_0 < 4; ++sacols_0) {
              #pragma GCC unroll 4
              for (int sacols_1 = 0; sacols_1 < 4; ++sacols_1) {
                accumulator[sarows_0][sarows_1][sacols_0][sacols_1] += product[sarows_0][sarows_1][sacols_0][sacols_1];
              }  // sacols_1
            }  // sacols_0
          }  // sarows_1
        }  // sarows_0

      }  // wregister_0

      // ---- reduction: 768 acc → 16 outputs (48 inputs each) ----
      DTYPE reduced_output[4][4];
      #pragma GCC unroll 4
      for (int sacols_0 = 0; sacols_0 < 4; ++sacols_0) {
        #pragma GCC unroll 4
        for (int sacols_1 = 0; sacols_1 < 4; ++sacols_1) {
          DTYPE partial_sum_0_0 = accumulator[0][0][sacols_0][sacols_1] + accumulator[0][1][sacols_0][sacols_1];
          DTYPE partial_sum_0_1 = accumulator[0][2][sacols_0][sacols_1] + accumulator[0][3][sacols_0][sacols_1];
          DTYPE partial_sum_0_2 = accumulator[0][4][sacols_0][sacols_1] + accumulator[0][5][sacols_0][sacols_1];
          DTYPE partial_sum_0_3 = accumulator[0][6][sacols_0][sacols_1] + accumulator[0][7][sacols_0][sacols_1];
          DTYPE partial_sum_0_4 = accumulator[1][0][sacols_0][sacols_1] + accumulator[1][1][sacols_0][sacols_1];
          DTYPE partial_sum_0_5 = accumulator[1][2][sacols_0][sacols_1] + accumulator[1][3][sacols_0][sacols_1];
          DTYPE partial_sum_0_6 = accumulator[1][4][sacols_0][sacols_1] + accumulator[1][5][sacols_0][sacols_1];
          DTYPE partial_sum_0_7 = accumulator[1][6][sacols_0][sacols_1] + accumulator[1][7][sacols_0][sacols_1];
          DTYPE partial_sum_0_8 = accumulator[2][0][sacols_0][sacols_1] + accumulator[2][1][sacols_0][sacols_1];
          DTYPE partial_sum_0_9 = accumulator[2][2][sacols_0][sacols_1] + accumulator[2][3][sacols_0][sacols_1];
          DTYPE partial_sum_0_10 = accumulator[2][4][sacols_0][sacols_1] + accumulator[2][5][sacols_0][sacols_1];
          DTYPE partial_sum_0_11 = accumulator[2][6][sacols_0][sacols_1] + accumulator[2][7][sacols_0][sacols_1];
          DTYPE partial_sum_0_12 = accumulator[3][0][sacols_0][sacols_1] + accumulator[3][1][sacols_0][sacols_1];
          DTYPE partial_sum_0_13 = accumulator[3][2][sacols_0][sacols_1] + accumulator[3][3][sacols_0][sacols_1];
          DTYPE partial_sum_0_14 = accumulator[3][4][sacols_0][sacols_1] + accumulator[3][5][sacols_0][sacols_1];
          DTYPE partial_sum_0_15 = accumulator[3][6][sacols_0][sacols_1] + accumulator[3][7][sacols_0][sacols_1];
          DTYPE partial_sum_0_16 = accumulator[4][0][sacols_0][sacols_1] + accumulator[4][1][sacols_0][sacols_1];
          DTYPE partial_sum_0_17 = accumulator[4][2][sacols_0][sacols_1] + accumulator[4][3][sacols_0][sacols_1];
          DTYPE partial_sum_0_18 = accumulator[4][4][sacols_0][sacols_1] + accumulator[4][5][sacols_0][sacols_1];
          DTYPE partial_sum_0_19 = accumulator[4][6][sacols_0][sacols_1] + accumulator[4][7][sacols_0][sacols_1];
          DTYPE partial_sum_0_20 = accumulator[5][0][sacols_0][sacols_1] + accumulator[5][1][sacols_0][sacols_1];
          DTYPE partial_sum_0_21 = accumulator[5][2][sacols_0][sacols_1] + accumulator[5][3][sacols_0][sacols_1];
          DTYPE partial_sum_0_22 = accumulator[5][4][sacols_0][sacols_1] + accumulator[5][5][sacols_0][sacols_1];
          DTYPE partial_sum_0_23 = accumulator[5][6][sacols_0][sacols_1] + accumulator[5][7][sacols_0][sacols_1];
          DTYPE partial_sum_1_0 = partial_sum_0_0 + partial_sum_0_1;
          DTYPE partial_sum_1_1 = partial_sum_0_2 + partial_sum_0_3;
          DTYPE partial_sum_1_2 = partial_sum_0_4 + partial_sum_0_5;
          DTYPE partial_sum_1_3 = partial_sum_0_6 + partial_sum_0_7;
          DTYPE partial_sum_1_4 = partial_sum_0_8 + partial_sum_0_9;
          DTYPE partial_sum_1_5 = partial_sum_0_10 + partial_sum_0_11;
          DTYPE partial_sum_1_6 = partial_sum_0_12 + partial_sum_0_13;
          DTYPE partial_sum_1_7 = partial_sum_0_14 + partial_sum_0_15;
          DTYPE partial_sum_1_8 = partial_sum_0_16 + partial_sum_0_17;
          DTYPE partial_sum_1_9 = partial_sum_0_18 + partial_sum_0_19;
          DTYPE partial_sum_1_10 = partial_sum_0_20 + partial_sum_0_21;
          DTYPE partial_sum_1_11 = partial_sum_0_22 + partial_sum_0_23;
          DTYPE partial_sum_2_0 = partial_sum_1_0 + partial_sum_1_1;
          DTYPE partial_sum_2_1 = partial_sum_1_2 + partial_sum_1_3;
          DTYPE partial_sum_2_2 = partial_sum_1_4 + partial_sum_1_5;
          DTYPE partial_sum_2_3 = partial_sum_1_6 + partial_sum_1_7;
          DTYPE partial_sum_2_4 = partial_sum_1_8 + partial_sum_1_9;
          DTYPE partial_sum_2_5 = partial_sum_1_10 + partial_sum_1_11;
          DTYPE partial_sum_3_0 = partial_sum_2_0 + partial_sum_2_1;
          DTYPE partial_sum_3_1 = partial_sum_2_2 + partial_sum_2_3;
          DTYPE partial_sum_3_2 = partial_sum_2_4 + partial_sum_2_5;
          DTYPE partial_sum_4_0 = partial_sum_3_0 + partial_sum_3_1;
          DTYPE partial_sum_5_0 = partial_sum_4_0 + partial_sum_3_2;
          reduced_output[sacols_0][sacols_1] = partial_sum_5_0;
        }  // sacols_1 (reduction)
      }  // sacols_0 (reduction)

      // OutRegister: write 16 outputs to 16 port(s), folding=1
      int output_filter_tile = 0;
      int output_row_tile = bram_0;
      int output_col_tile = 0;
      int output_dram_offset = (output_filter_tile * Ptiles + output_row_tile) * Qtiles + output_col_tile;
      dram_output_p0[output_dram_offset] = reduced_output[0][0];
      dram_output_p1[output_dram_offset] = reduced_output[0][1];
      dram_output_p2[output_dram_offset] = reduced_output[0][2];
      dram_output_p3[output_dram_offset] = reduced_output[0][3];
      dram_output_p4[output_dram_offset] = reduced_output[1][0];
      dram_output_p5[output_dram_offset] = reduced_output[1][1];
      dram_output_p6[output_dram_offset] = reduced_output[1][2];
      dram_output_p7[output_dram_offset] = reduced_output[1][3];
      dram_output_p8[output_dram_offset] = reduced_output[2][0];
      dram_output_p9[output_dram_offset] = reduced_output[2][1];
      dram_output_p10[output_dram_offset] = reduced_output[2][2];
      dram_output_p11[output_dram_offset] = reduced_output[2][3];
      dram_output_p12[output_dram_offset] = reduced_output[3][0];
      dram_output_p13[output_dram_offset] = reduced_output[3][1];
      dram_output_p14[output_dram_offset] = reduced_output[3][2];
      dram_output_p15[output_dram_offset] = reduced_output[3][3];
    }  // bram_0
}
