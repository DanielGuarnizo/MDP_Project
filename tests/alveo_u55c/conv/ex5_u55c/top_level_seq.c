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
static DTYPE bram_weight[8][8][5][5];
static DTYPE bram_input[8][12][12];
void top_level(DTYPE *dram_input_p0, DTYPE *dram_input_p1, DTYPE *dram_input_p2, DTYPE *dram_input_p3, DTYPE *dram_input_p4, DTYPE *dram_input_p5, DTYPE *dram_input_p6, DTYPE *dram_input_p7, DTYPE *dram_weight_p0, DTYPE *dram_weight_p1, DTYPE *dram_weight_p2, DTYPE *dram_weight_p3, DTYPE *dram_weight_p4, DTYPE *dram_weight_p5, DTYPE *dram_weight_p6, DTYPE *dram_weight_p7, DTYPE *dram_output_p0, DTYPE *dram_output_p1, DTYPE *dram_output_p2, DTYPE *dram_output_p3, DTYPE *dram_output_p4, DTYPE *dram_output_p5, DTYPE *dram_output_p6, DTYPE *dram_output_p7, DTYPE *dram_output_p8, DTYPE *dram_output_p9, DTYPE *dram_output_p10, DTYPE *dram_output_p11, DTYPE *dram_output_p12, DTYPE *dram_output_p13, DTYPE *dram_output_p14, DTYPE *dram_output_p15, DTYPE *dram_output_p16, DTYPE *dram_output_p17, DTYPE *dram_output_p18, DTYPE *dram_output_p19, DTYPE *dram_output_p20, DTYPE *dram_output_p21, DTYPE *dram_output_p22, DTYPE *dram_output_p23, DTYPE *dram_output_p24, DTYPE *dram_output_p25, DTYPE *dram_output_p26, DTYPE *dram_output_p27, DTYPE *dram_output_p28, DTYPE *dram_output_p29, DTYPE *dram_output_p30, DTYPE *dram_output_p31)
{
    // seq (all-nounroll) Eyeriss CONV — loop structure mirrors FF mapping hierarchy
    const int M=8, P=8, Q=8, C=8, R=5, S=5;
    const int H=12, W=12;
    const int Ptiles=8, Qtiles=1;
    const int input_ports=8;

    // Accumulator: flat 1D at function scope → GCC SROA → 64 scalar regs
    DTYPE accumulator[64];

    // ---- GlobalBuffer weight preload: wt_ideal = 8*8*5*5 AXI reads ----
    for (int _gm = 0; _gm < 8; ++_gm) {
      for (int _gc = 0; _gc < 8; ++_gc) {
        for (int _gr = 0; _gr < 5; ++_gr) {
          for (int _gs = 0; _gs < 5; ++_gs) {
            int weight_port_index = _gc % 8;
            int _cb = _gc / 8;
            int _wa = (_gm * ((8 + 8 - 1) / 8) + _cb) * (5 * 5) + _gr * 5 + _gs;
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

    // ---- input tile preload: [8][12][12] = 1152 elems (full tensor would be 1152) ----
    for (int _gc = 0; _gc < 8; ++_gc) {
      for (int _gr = 0; _gr < 12; ++_gr) {
        for (int _gw = 0; _gw < 12; ++_gw) {
          int _sr = _gr;   // global input row
          int _sw = _gw;   // global input col
          if (_sr < 12 && _sw < 12) {
            int _sc = _gc;   // global channel
            int input_port_index = _sc % 8;
            int _cb = _sc / 8;
            int _ia = _cb * (12 * 12) + _sr * 12 + _sw;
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

    // BRAM_0 = P:8
    #pragma GCC nounroll
    for (int bram_0 = 0; bram_0 < 8; ++bram_0) {
      // Zero accumulator (nounroll — non-spatial init)
      #pragma GCC nounroll
      for (int accumulator_dim_index = 0; accumulator_dim_index < 64; ++accumulator_dim_index) accumulator[accumulator_dim_index] = 0.0f;

      // WRegister → R:5
      #pragma GCC nounroll
      for (int wregister_0 = 0; wregister_0 < 5; ++wregister_0) {
        // SARows C:8 -- sequential (reduction)
        #pragma GCC nounroll
        for (int c = 0; c < 8; ++c) {
          int global_channel_index = c;
          int local_channel_index = c;
          int output_col_base = 0;

          // SARows S:5
          #pragma GCC nounroll
          for (int s = 0; s < 5; ++s) {
            #pragma GCC nounroll
            for (int sacols_0 = 0; sacols_0 < 8; ++sacols_0) {  // Q:8
              #pragma GCC nounroll
              for (int sacols_1 = 0; sacols_1 < 8; ++sacols_1) {  // M:8
                DTYPE weight_value = bram_weight[sacols_1][global_channel_index][wregister_0][s];
                DTYPE input_value = bram_input[local_channel_index][(bram_0 + wregister_0)][output_col_base + sacols_0 + s];
                accumulator[sacols_0*8 + sacols_1] += weight_value * input_value;
              }  // sacols_1 (M:8)
            }  // sacols_0 (Q:8)
          }  // s
        }  // c

      }  // wregister_0

      // OutRegister: write 64 outputs to 32 port(s), folding=2
      int output_filter_tile = 0;
      int output_row_tile = bram_0;
      int output_col_tile = 0;
      int output_dram_offset = (output_filter_tile * Ptiles + output_row_tile) * Qtiles + output_col_tile;
      dram_output_p0[output_dram_offset * 2 + 0] = accumulator[0];
      dram_output_p1[output_dram_offset * 2 + 0] = accumulator[1];
      dram_output_p2[output_dram_offset * 2 + 0] = accumulator[2];
      dram_output_p3[output_dram_offset * 2 + 0] = accumulator[3];
      dram_output_p4[output_dram_offset * 2 + 0] = accumulator[4];
      dram_output_p5[output_dram_offset * 2 + 0] = accumulator[5];
      dram_output_p6[output_dram_offset * 2 + 0] = accumulator[6];
      dram_output_p7[output_dram_offset * 2 + 0] = accumulator[7];
      dram_output_p8[output_dram_offset * 2 + 0] = accumulator[8];
      dram_output_p9[output_dram_offset * 2 + 0] = accumulator[9];
      dram_output_p10[output_dram_offset * 2 + 0] = accumulator[10];
      dram_output_p11[output_dram_offset * 2 + 0] = accumulator[11];
      dram_output_p12[output_dram_offset * 2 + 0] = accumulator[12];
      dram_output_p13[output_dram_offset * 2 + 0] = accumulator[13];
      dram_output_p14[output_dram_offset * 2 + 0] = accumulator[14];
      dram_output_p15[output_dram_offset * 2 + 0] = accumulator[15];
      dram_output_p16[output_dram_offset * 2 + 0] = accumulator[16];
      dram_output_p17[output_dram_offset * 2 + 0] = accumulator[17];
      dram_output_p18[output_dram_offset * 2 + 0] = accumulator[18];
      dram_output_p19[output_dram_offset * 2 + 0] = accumulator[19];
      dram_output_p20[output_dram_offset * 2 + 0] = accumulator[20];
      dram_output_p21[output_dram_offset * 2 + 0] = accumulator[21];
      dram_output_p22[output_dram_offset * 2 + 0] = accumulator[22];
      dram_output_p23[output_dram_offset * 2 + 0] = accumulator[23];
      dram_output_p24[output_dram_offset * 2 + 0] = accumulator[24];
      dram_output_p25[output_dram_offset * 2 + 0] = accumulator[25];
      dram_output_p26[output_dram_offset * 2 + 0] = accumulator[26];
      dram_output_p27[output_dram_offset * 2 + 0] = accumulator[27];
      dram_output_p28[output_dram_offset * 2 + 0] = accumulator[28];
      dram_output_p29[output_dram_offset * 2 + 0] = accumulator[29];
      dram_output_p30[output_dram_offset * 2 + 0] = accumulator[30];
      dram_output_p31[output_dram_offset * 2 + 0] = accumulator[31];
      dram_output_p0[output_dram_offset * 2 + 1] = accumulator[32];
      dram_output_p1[output_dram_offset * 2 + 1] = accumulator[33];
      dram_output_p2[output_dram_offset * 2 + 1] = accumulator[34];
      dram_output_p3[output_dram_offset * 2 + 1] = accumulator[35];
      dram_output_p4[output_dram_offset * 2 + 1] = accumulator[36];
      dram_output_p5[output_dram_offset * 2 + 1] = accumulator[37];
      dram_output_p6[output_dram_offset * 2 + 1] = accumulator[38];
      dram_output_p7[output_dram_offset * 2 + 1] = accumulator[39];
      dram_output_p8[output_dram_offset * 2 + 1] = accumulator[40];
      dram_output_p9[output_dram_offset * 2 + 1] = accumulator[41];
      dram_output_p10[output_dram_offset * 2 + 1] = accumulator[42];
      dram_output_p11[output_dram_offset * 2 + 1] = accumulator[43];
      dram_output_p12[output_dram_offset * 2 + 1] = accumulator[44];
      dram_output_p13[output_dram_offset * 2 + 1] = accumulator[45];
      dram_output_p14[output_dram_offset * 2 + 1] = accumulator[46];
      dram_output_p15[output_dram_offset * 2 + 1] = accumulator[47];
      dram_output_p16[output_dram_offset * 2 + 1] = accumulator[48];
      dram_output_p17[output_dram_offset * 2 + 1] = accumulator[49];
      dram_output_p18[output_dram_offset * 2 + 1] = accumulator[50];
      dram_output_p19[output_dram_offset * 2 + 1] = accumulator[51];
      dram_output_p20[output_dram_offset * 2 + 1] = accumulator[52];
      dram_output_p21[output_dram_offset * 2 + 1] = accumulator[53];
      dram_output_p22[output_dram_offset * 2 + 1] = accumulator[54];
      dram_output_p23[output_dram_offset * 2 + 1] = accumulator[55];
      dram_output_p24[output_dram_offset * 2 + 1] = accumulator[56];
      dram_output_p25[output_dram_offset * 2 + 1] = accumulator[57];
      dram_output_p26[output_dram_offset * 2 + 1] = accumulator[58];
      dram_output_p27[output_dram_offset * 2 + 1] = accumulator[59];
      dram_output_p28[output_dram_offset * 2 + 1] = accumulator[60];
      dram_output_p29[output_dram_offset * 2 + 1] = accumulator[61];
      dram_output_p30[output_dram_offset * 2 + 1] = accumulator[62];
      dram_output_p31[output_dram_offset * 2 + 1] = accumulator[63];
    }  // bram_0
}
