#define DTYPE float

/* AXI pragmas: inputs and outputs share bundles (time-multiplexed) */
#pragma HLS interface port = dram_input_p0 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_input_p1 mode = m_axi offset = direct bundle = gmem_1
#pragma HLS interface port = dram_input_p2 mode = m_axi offset = direct bundle = gmem_2
#pragma HLS interface port = dram_input_p3 mode = m_axi offset = direct bundle = gmem_3
#pragma HLS interface port = dram_weight_p0 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_weight_p1 mode = m_axi offset = direct bundle = gmem_1
#pragma HLS interface port = dram_weight_p2 mode = m_axi offset = direct bundle = gmem_2
#pragma HLS interface port = dram_weight_p3 mode = m_axi offset = direct bundle = gmem_3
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
static DTYPE bram_weight[4][4][3][1];
static DTYPE bram_input[4][8][6];
void top_level(DTYPE *dram_input_p0, DTYPE *dram_input_p1, DTYPE *dram_input_p2, DTYPE *dram_input_p3, DTYPE *dram_weight_p0, DTYPE *dram_weight_p1, DTYPE *dram_weight_p2, DTYPE *dram_weight_p3, DTYPE *dram_output_p0, DTYPE *dram_output_p1, DTYPE *dram_output_p2, DTYPE *dram_output_p3, DTYPE *dram_output_p4, DTYPE *dram_output_p5, DTYPE *dram_output_p6, DTYPE *dram_output_p7, DTYPE *dram_output_p8, DTYPE *dram_output_p9, DTYPE *dram_output_p10, DTYPE *dram_output_p11, DTYPE *dram_output_p12, DTYPE *dram_output_p13, DTYPE *dram_output_p14, DTYPE *dram_output_p15, DTYPE *dram_output_p16, DTYPE *dram_output_p17, DTYPE *dram_output_p18, DTYPE *dram_output_p19, DTYPE *dram_output_p20, DTYPE *dram_output_p21, DTYPE *dram_output_p22, DTYPE *dram_output_p23)
{
    // SA (weight-preload) Eyeriss CONV — loop structure mirrors FF mapping hierarchy
    const int M=4, P=6, Q=6, C=4, R=3, S=1;
    const int H=8, W=6;
    const int Ptiles=6, Qtiles=1;
    const int input_ports=4;

    // sarows_0 → SARows_0 = C:4
    // sarows_1 → SARows_1 = M:2
    // sacols_0 → SACols_0 = Q:6
    // sacols_1 → SACols_1 = M:2
    // 96 PE accumulators: accumulator[4][2][6][2]
    DTYPE accumulator[4][2][6][2];

    // ---- GlobalBuffer weight preload: wt_ideal = 4*4*3*1 AXI reads ----
    for (int _gm = 0; _gm < 4; ++_gm) {
      for (int _gc = 0; _gc < 4; ++_gc) {
        for (int _gr = 0; _gr < 3; ++_gr) {
          for (int _gs = 0; _gs < 1; ++_gs) {
            int weight_port_index = _gc % 4;
            int _cb = _gc / 4;
            int _wa = (_gm * ((4 + 4 - 1) / 4) + _cb) * (3 * 1) + _gr * 1 + _gs;
            switch(weight_port_index) {
              case 0: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p0[_wa]; break;
              case 1: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p1[_wa]; break;
              case 2: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p2[_wa]; break;
              case 3: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p3[_wa]; break;
              default: bram_weight[_gm][_gc][_gr][_gs] = 0.0f; break;
            }
          }
        }
      }
    }

    // ---- Phase 1 (hoisted): preload ALL weights this M-tile needs ----
    // hoisted above nest[0] (bram_0): tile 16 x 3 = 48 elems (192 B) <= budget 8192
    // Invariant in the P/Q loops below, so filled once here instead
    // of once per P/Q iteration.
    DTYPE weight_tile[3][4][2][2];
    // WRegister → R:3
    #pragma GCC nounroll
    for (int wregister_0 = 0; wregister_0 < 3; ++wregister_0) {
      #pragma GCC unroll 4
      for (int sarows_0 = 0; sarows_0 < 4; ++sarows_0) {
        #pragma GCC unroll 2
        for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {
          #pragma GCC unroll 2
          for (int sacols_1 = 0; sacols_1 < 2; ++sacols_1) {
            int global_channel_index = (sarows_0);
            weight_tile[wregister_0][sarows_0][sarows_1][sacols_1] = bram_weight[(sarows_1*2 + sacols_1)][global_channel_index][wregister_0][0];
          }  // sacols_1 (hoisted preload)
        }  // sarows_1 (hoisted preload)
      }  // sarows_0 (hoisted preload)
    }  // wregister_0 (hoisted preload)

    // ---- input tile preload: [4][8][6] = 192 elems (full tensor would be 192) ----
    for (int _gc = 0; _gc < 4; ++_gc) {
      for (int _gr = 0; _gr < 8; ++_gr) {
        for (int _gw = 0; _gw < 6; ++_gw) {
          int _sr = _gr;   // global input row
          int _sw = _gw;   // global input col
          if (_sr < 8 && _sw < 6) {
            int _sc = _gc;   // global channel
            int input_port_index = _sc % 4;
            int _cb = _sc / 4;
            int _ia = _cb * (8 * 6) + _sr * 6 + _sw;
            switch(input_port_index) {
              case 0: bram_input[_gc][_gr][_gw] = dram_input_p0[_ia]; break;
              case 1: bram_input[_gc][_gr][_gw] = dram_input_p1[_ia]; break;
              case 2: bram_input[_gc][_gr][_gw] = dram_input_p2[_ia]; break;
              case 3: bram_input[_gc][_gr][_gw] = dram_input_p3[_ia]; break;
              default: bram_input[_gc][_gr][_gw] = 0.0f; break;
            }
          } else {
            bram_input[_gc][_gr][_gw] = 0.0f;  // halo past the edge
          }
        }
      }
    }

    // BRAM_0 = P:6
    #pragma GCC nounroll
    for (int bram_0 = 0; bram_0 < 6; ++bram_0) {
      // Zero 96 PE accumulators (fully unrolled so SRA keeps them in registers)
      #pragma GCC unroll 4
      for (int sarows_0 = 0; sarows_0 < 4; ++sarows_0) {
        #pragma GCC unroll 2
        for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {
          #pragma GCC unroll 6
          for (int sacols_0 = 0; sacols_0 < 6; ++sacols_0) {
            #pragma GCC unroll 2
            for (int sacols_1 = 0; sacols_1 < 2; ++sacols_1) {
              accumulator[sarows_0][sarows_1][sacols_0][sacols_1] = 0.0f;
            }
          }
        }
      }

      // WRegister → R:3
      #pragma GCC nounroll
      for (int wregister_0 = 0; wregister_0 < 3; ++wregister_0) {
        // ---- Phase 1 hoisted above the P/Q loops (weights are P/Q-invariant); weight_tile[3][4][2][2] declared there ----

        int output_col_base = 0;
        // ---- Phase 1b: preload inputs — 24 elems, no M loop ----
        // input_tile[4][6]: M absent (input is M-independent)
        DTYPE input_tile[4][6];
        #pragma GCC unroll 4
        for (int sarows_0 = 0; sarows_0 < 4; ++sarows_0) {
          #pragma GCC unroll 6
          for (int sacols_0 = 0; sacols_0 < 6; ++sacols_0) {
            int local_channel_index = (sarows_0);
            int input_col = output_col_base + sacols_0 + 0;
            input_tile[sarows_0][sacols_0] = bram_input[local_channel_index][(bram_0 + wregister_0)][input_col];
          }  // sacols_0 (input preload)
        }  // sarows_0 (input preload)

        // ---- Phase 2a: multiply — 96 independent products ----
        // product[4][2][6][2]: GCC SROA → 96 scalar float regs
        DTYPE product[4][2][6][2];
        #pragma GCC unroll 4
        for (int sarows_0 = 0; sarows_0 < 4; ++sarows_0) {  // C:4
          #pragma GCC unroll 2
          for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {  // M:2
            #pragma GCC unroll 6
            for (int sacols_0 = 0; sacols_0 < 6; ++sacols_0) {  // Q:6
              #pragma GCC unroll 2
              for (int sacols_1 = 0; sacols_1 < 2; ++sacols_1) {  // M:2
                DTYPE weight_value = weight_tile[wregister_0][sarows_0][sarows_1][sacols_1];
                DTYPE input_value = input_tile[sarows_0][sacols_0];
                product[sarows_0][sarows_1][sacols_0][sacols_1] = weight_value * input_value;
              }  // sacols_1 (M:2)
            }  // sacols_0 (Q:6)
          }  // sarows_1 (M:2)
        }  // sarows_0 (C:4)

        // ---- Phase 2b: accumulate — 96 independent, no RAW chain ----
        #pragma GCC unroll 4
        for (int sarows_0 = 0; sarows_0 < 4; ++sarows_0) {
          #pragma GCC unroll 2
          for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {
            #pragma GCC unroll 6
            for (int sacols_0 = 0; sacols_0 < 6; ++sacols_0) {
              #pragma GCC unroll 2
              for (int sacols_1 = 0; sacols_1 < 2; ++sacols_1) {
                accumulator[sarows_0][sarows_1][sacols_0][sacols_1] += product[sarows_0][sarows_1][sacols_0][sacols_1];
              }  // sacols_1
            }  // sacols_0
          }  // sarows_1
        }  // sarows_0

      }  // wregister_0

      // ---- reduction: 96 acc → 24 outputs (4 inputs each) ----
      DTYPE reduced_output[2][6][2];
      #pragma GCC unroll 2
      for (int sarows_1 = 0; sarows_1 < 2; ++sarows_1) {
        #pragma GCC unroll 6
        for (int sacols_0 = 0; sacols_0 < 6; ++sacols_0) {
          #pragma GCC unroll 2
          for (int sacols_1 = 0; sacols_1 < 2; ++sacols_1) {
            DTYPE partial_sum_0_0 = accumulator[0][sarows_1][sacols_0][sacols_1] + accumulator[1][sarows_1][sacols_0][sacols_1];
            DTYPE partial_sum_0_1 = accumulator[2][sarows_1][sacols_0][sacols_1] + accumulator[3][sarows_1][sacols_0][sacols_1];
            DTYPE partial_sum_1_0 = partial_sum_0_0 + partial_sum_0_1;
            reduced_output[sarows_1][sacols_0][sacols_1] = partial_sum_1_0;
          }  // sacols_1 (reduction)
        }  // sacols_0 (reduction)
      }  // sarows_1 (reduction)

      // OutRegister: write 24 outputs to 24 port(s), folding=1
      int output_filter_tile = 0;
      int output_row_tile = bram_0;
      int output_col_tile = 0;
      int output_dram_offset = (output_filter_tile * Ptiles + output_row_tile) * Qtiles + output_col_tile;
      dram_output_p0[output_dram_offset] = reduced_output[0][0][0];
      dram_output_p1[output_dram_offset] = reduced_output[0][0][1];
      dram_output_p2[output_dram_offset] = reduced_output[0][1][0];
      dram_output_p3[output_dram_offset] = reduced_output[0][1][1];
      dram_output_p4[output_dram_offset] = reduced_output[0][2][0];
      dram_output_p5[output_dram_offset] = reduced_output[0][2][1];
      dram_output_p6[output_dram_offset] = reduced_output[0][3][0];
      dram_output_p7[output_dram_offset] = reduced_output[0][3][1];
      dram_output_p8[output_dram_offset] = reduced_output[0][4][0];
      dram_output_p9[output_dram_offset] = reduced_output[0][4][1];
      dram_output_p10[output_dram_offset] = reduced_output[0][5][0];
      dram_output_p11[output_dram_offset] = reduced_output[0][5][1];
      dram_output_p12[output_dram_offset] = reduced_output[1][0][0];
      dram_output_p13[output_dram_offset] = reduced_output[1][0][1];
      dram_output_p14[output_dram_offset] = reduced_output[1][1][0];
      dram_output_p15[output_dram_offset] = reduced_output[1][1][1];
      dram_output_p16[output_dram_offset] = reduced_output[1][2][0];
      dram_output_p17[output_dram_offset] = reduced_output[1][2][1];
      dram_output_p18[output_dram_offset] = reduced_output[1][3][0];
      dram_output_p19[output_dram_offset] = reduced_output[1][3][1];
      dram_output_p20[output_dram_offset] = reduced_output[1][4][0];
      dram_output_p21[output_dram_offset] = reduced_output[1][4][1];
      dram_output_p22[output_dram_offset] = reduced_output[1][5][0];
      dram_output_p23[output_dram_offset] = reduced_output[1][5][1];
    }  // bram_0
}
