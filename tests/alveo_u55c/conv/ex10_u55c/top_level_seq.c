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
    // seq (all-nounroll) Eyeriss CONV — loop structure mirrors FF mapping hierarchy
    const int M=4, P=4, Q=4, C=8, R=3, S=6;
    const int H=6, W=9;
    const int Ptiles=4, Qtiles=1;
    const int input_ports=8;

    // Accumulator: flat 1D at function scope → GCC SROA → 16 scalar regs
    DTYPE accumulator[16];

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
      // Zero accumulator (nounroll — non-spatial init)
      #pragma GCC nounroll
      for (int accumulator_dim_index = 0; accumulator_dim_index < 16; ++accumulator_dim_index) accumulator[accumulator_dim_index] = 0.0f;

      // WRegister → R:3
      #pragma GCC nounroll
      for (int wregister_0 = 0; wregister_0 < 3; ++wregister_0) {
        // SARows C:8 -- sequential (reduction)
        #pragma GCC nounroll
        for (int c = 0; c < 8; ++c) {
          int global_channel_index = c;
          int local_channel_index = c;
          int output_col_base = 0;

          // SARows S:6
          #pragma GCC nounroll
          for (int s = 0; s < 6; ++s) {
            #pragma GCC nounroll
            for (int sacols_0 = 0; sacols_0 < 4; ++sacols_0) {  // Q:4
              #pragma GCC nounroll
              for (int sacols_1 = 0; sacols_1 < 4; ++sacols_1) {  // M:4
                DTYPE weight_value = bram_weight[sacols_1][global_channel_index][wregister_0][s];
                DTYPE input_value = bram_input[local_channel_index][(bram_0 + wregister_0)][output_col_base + sacols_0 + s];
                accumulator[sacols_0*4 + sacols_1] += weight_value * input_value;
              }  // sacols_1 (M:4)
            }  // sacols_0 (Q:4)
          }  // s
        }  // c

      }  // wregister_0

      // OutRegister: write 16 outputs to 16 port(s), folding=1
      int output_filter_tile = 0;
      int output_row_tile = bram_0;
      int output_col_tile = 0;
      int output_dram_offset = (output_filter_tile * Ptiles + output_row_tile) * Qtiles + output_col_tile;
      dram_output_p0[output_dram_offset] = accumulator[0];
      dram_output_p1[output_dram_offset] = accumulator[1];
      dram_output_p2[output_dram_offset] = accumulator[2];
      dram_output_p3[output_dram_offset] = accumulator[3];
      dram_output_p4[output_dram_offset] = accumulator[4];
      dram_output_p5[output_dram_offset] = accumulator[5];
      dram_output_p6[output_dram_offset] = accumulator[6];
      dram_output_p7[output_dram_offset] = accumulator[7];
      dram_output_p8[output_dram_offset] = accumulator[8];
      dram_output_p9[output_dram_offset] = accumulator[9];
      dram_output_p10[output_dram_offset] = accumulator[10];
      dram_output_p11[output_dram_offset] = accumulator[11];
      dram_output_p12[output_dram_offset] = accumulator[12];
      dram_output_p13[output_dram_offset] = accumulator[13];
      dram_output_p14[output_dram_offset] = accumulator[14];
      dram_output_p15[output_dram_offset] = accumulator[15];
    }  // bram_0
}
