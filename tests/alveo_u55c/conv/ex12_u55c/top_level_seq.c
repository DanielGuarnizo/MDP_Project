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
#pragma HLS interface port = dram_input_p8 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_input_p9 mode = m_axi offset = direct bundle = gmem_1
#pragma HLS interface port = dram_input_p10 mode = m_axi offset = direct bundle = gmem_2
#pragma HLS interface port = dram_input_p11 mode = m_axi offset = direct bundle = gmem_3
#pragma HLS interface port = dram_input_p12 mode = m_axi offset = direct bundle = gmem_4
#pragma HLS interface port = dram_input_p13 mode = m_axi offset = direct bundle = gmem_5
#pragma HLS interface port = dram_input_p14 mode = m_axi offset = direct bundle = gmem_6
#pragma HLS interface port = dram_input_p15 mode = m_axi offset = direct bundle = gmem_7
#pragma HLS interface port = dram_weight_p0 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_weight_p1 mode = m_axi offset = direct bundle = gmem_1
#pragma HLS interface port = dram_weight_p2 mode = m_axi offset = direct bundle = gmem_2
#pragma HLS interface port = dram_weight_p3 mode = m_axi offset = direct bundle = gmem_3
#pragma HLS interface port = dram_weight_p4 mode = m_axi offset = direct bundle = gmem_4
#pragma HLS interface port = dram_weight_p5 mode = m_axi offset = direct bundle = gmem_5
#pragma HLS interface port = dram_weight_p6 mode = m_axi offset = direct bundle = gmem_6
#pragma HLS interface port = dram_weight_p7 mode = m_axi offset = direct bundle = gmem_7
#pragma HLS interface port = dram_weight_p8 mode = m_axi offset = direct bundle = gmem_0
#pragma HLS interface port = dram_weight_p9 mode = m_axi offset = direct bundle = gmem_1
#pragma HLS interface port = dram_weight_p10 mode = m_axi offset = direct bundle = gmem_2
#pragma HLS interface port = dram_weight_p11 mode = m_axi offset = direct bundle = gmem_3
#pragma HLS interface port = dram_weight_p12 mode = m_axi offset = direct bundle = gmem_4
#pragma HLS interface port = dram_weight_p13 mode = m_axi offset = direct bundle = gmem_5
#pragma HLS interface port = dram_weight_p14 mode = m_axi offset = direct bundle = gmem_6
#pragma HLS interface port = dram_weight_p15 mode = m_axi offset = direct bundle = gmem_7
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
static DTYPE gb_weight[64][64][3][3];
static DTYPE gb_input[64][58][58];
void top_level(DTYPE *dram_input_p0, DTYPE *dram_input_p1, DTYPE *dram_input_p2, DTYPE *dram_input_p3, DTYPE *dram_input_p4, DTYPE *dram_input_p5, DTYPE *dram_input_p6, DTYPE *dram_input_p7, DTYPE *dram_input_p8, DTYPE *dram_input_p9, DTYPE *dram_input_p10, DTYPE *dram_input_p11, DTYPE *dram_input_p12, DTYPE *dram_input_p13, DTYPE *dram_input_p14, DTYPE *dram_input_p15, DTYPE *dram_weight_p0, DTYPE *dram_weight_p1, DTYPE *dram_weight_p2, DTYPE *dram_weight_p3, DTYPE *dram_weight_p4, DTYPE *dram_weight_p5, DTYPE *dram_weight_p6, DTYPE *dram_weight_p7, DTYPE *dram_weight_p8, DTYPE *dram_weight_p9, DTYPE *dram_weight_p10, DTYPE *dram_weight_p11, DTYPE *dram_weight_p12, DTYPE *dram_weight_p13, DTYPE *dram_weight_p14, DTYPE *dram_weight_p15, DTYPE *dram_output_p0, DTYPE *dram_output_p1, DTYPE *dram_output_p2, DTYPE *dram_output_p3, DTYPE *dram_output_p4, DTYPE *dram_output_p5, DTYPE *dram_output_p6, DTYPE *dram_output_p7, DTYPE *dram_output_p8, DTYPE *dram_output_p9, DTYPE *dram_output_p10, DTYPE *dram_output_p11, DTYPE *dram_output_p12, DTYPE *dram_output_p13, DTYPE *dram_output_p14, DTYPE *dram_output_p15, DTYPE *dram_output_p16, DTYPE *dram_output_p17, DTYPE *dram_output_p18, DTYPE *dram_output_p19, DTYPE *dram_output_p20, DTYPE *dram_output_p21, DTYPE *dram_output_p22, DTYPE *dram_output_p23, DTYPE *dram_output_p24, DTYPE *dram_output_p25, DTYPE *dram_output_p26, DTYPE *dram_output_p27, DTYPE *dram_output_p28, DTYPE *dram_output_p29, DTYPE *dram_output_p30, DTYPE *dram_output_p31)
{
    // seq (all-nounroll) Eyeriss CONV — loop structure mirrors FF mapping hierarchy
    const int M=64, P=56, Q=56, C=64, R=3, S=3;
    const int H=58, W=58;
    const int Ptiles=56, Qtiles=7;
    const int input_ports=16;

    // Accumulator: flat 1D at function scope → GCC SROA → 256 scalar regs
    DTYPE accumulator[256];

    // ---- GlobalBuffer weight preload: wt_ideal = 64*64*3*3 AXI reads ----
    for (int _gm = 0; _gm < 64; ++_gm) {
      for (int _gc = 0; _gc < 64; ++_gc) {
        for (int _gr = 0; _gr < 3; ++_gr) {
          for (int _gs = 0; _gs < 3; ++_gs) {
            int weight_port_index = _gc % 16;
            int _cb = _gc / 16;
            int _wa = (_gm * ((64 + 16 - 1) / 16) + _cb) * (3 * 3) + _gr * 3 + _gs;
            switch(weight_port_index) {
              case 0: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p0[_wa]; break;
              case 1: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p1[_wa]; break;
              case 2: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p2[_wa]; break;
              case 3: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p3[_wa]; break;
              case 4: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p4[_wa]; break;
              case 5: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p5[_wa]; break;
              case 6: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p6[_wa]; break;
              case 7: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p7[_wa]; break;
              case 8: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p8[_wa]; break;
              case 9: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p9[_wa]; break;
              case 10: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p10[_wa]; break;
              case 11: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p11[_wa]; break;
              case 12: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p12[_wa]; break;
              case 13: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p13[_wa]; break;
              case 14: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p14[_wa]; break;
              case 15: gb_weight[_gm][_gc][_gr][_gs] = dram_weight_p15[_wa]; break;
              default: gb_weight[_gm][_gc][_gr][_gs] = 0.0f; break;
            }
          }
        }
      }
    }

    // ---- GlobalBuffer input preload: in_ideal = 64*58*58 AXI reads ----
    for (int _gc = 0; _gc < 64; ++_gc) {
      for (int _gr = 0; _gr < 58; ++_gr) {
        for (int _gw = 0; _gw < 58; ++_gw) {
          int input_port_index = _gc % 16;
          int _cb = _gc / 16;
          int _ia = _cb * (58 * 58) + _gr * 58 + _gw;
          switch(input_port_index) {
            case 0: gb_input[_gc][_gr][_gw] = dram_input_p0[_ia]; break;
            case 1: gb_input[_gc][_gr][_gw] = dram_input_p1[_ia]; break;
            case 2: gb_input[_gc][_gr][_gw] = dram_input_p2[_ia]; break;
            case 3: gb_input[_gc][_gr][_gw] = dram_input_p3[_ia]; break;
            case 4: gb_input[_gc][_gr][_gw] = dram_input_p4[_ia]; break;
            case 5: gb_input[_gc][_gr][_gw] = dram_input_p5[_ia]; break;
            case 6: gb_input[_gc][_gr][_gw] = dram_input_p6[_ia]; break;
            case 7: gb_input[_gc][_gr][_gw] = dram_input_p7[_ia]; break;
            case 8: gb_input[_gc][_gr][_gw] = dram_input_p8[_ia]; break;
            case 9: gb_input[_gc][_gr][_gw] = dram_input_p9[_ia]; break;
            case 10: gb_input[_gc][_gr][_gw] = dram_input_p10[_ia]; break;
            case 11: gb_input[_gc][_gr][_gw] = dram_input_p11[_ia]; break;
            case 12: gb_input[_gc][_gr][_gw] = dram_input_p12[_ia]; break;
            case 13: gb_input[_gc][_gr][_gw] = dram_input_p13[_ia]; break;
            case 14: gb_input[_gc][_gr][_gw] = dram_input_p14[_ia]; break;
            case 15: gb_input[_gc][_gr][_gw] = dram_input_p15[_ia]; break;
            default: gb_input[_gc][_gr][_gw] = 0.0f; break;
          }
        }
      }
    }

    // OutRegister_0 = M:2
    #pragma GCC nounroll
    for (int outregister_0 = 0; outregister_0 < 2; ++outregister_0) {
      // DRAM_0 = P:4
      #pragma GCC nounroll
      for (int dram_0 = 0; dram_0 < 4; ++dram_0) {
        // DRAM_1 = Q:7
        #pragma GCC nounroll
        for (int dram_1 = 0; dram_1 < 7; ++dram_1) {
          // BRAM_1 = P:14
          #pragma GCC nounroll
          for (int bram_1 = 0; bram_1 < 14; ++bram_1) {
            // Zero accumulator (nounroll — non-spatial init)
            #pragma GCC nounroll
            for (int accumulator_dim_index = 0; accumulator_dim_index < 256; ++accumulator_dim_index) accumulator[accumulator_dim_index] = 0.0f;

            // BRAM_0 = S:3
            #pragma GCC nounroll
            for (int bram_0 = 0; bram_0 < 3; ++bram_0) {
              // WRegister → C:4 (sequential)
              #pragma GCC nounroll
              for (int wregister_0 = 0; wregister_0 < 4; ++wregister_0) {
                // WRegister → R:3 (sequential)
                #pragma GCC nounroll
                for (int wregister_1 = 0; wregister_1 < 3; ++wregister_1) {
                  // SARows C:16 -- sequential (reduction)
                  #pragma GCC nounroll
                  for (int c = 0; c < 16; ++c) {
                    int global_channel_index = wregister_0 * 16 + c;
                    int output_col_base = dram_1 * 8;

                    // SARows S:1
                    #pragma GCC nounroll
                    for (int s = 0; s < 1; ++s) {
                      #pragma GCC nounroll
                      for (int sarows_1 = 0; sarows_1 < 4; ++sarows_1) {  // M:4
                        #pragma GCC nounroll
                        for (int sacols_0 = 0; sacols_0 < 8; ++sacols_0) {  // Q:8
                          #pragma GCC nounroll
                          for (int sacols_1 = 0; sacols_1 < 8; ++sacols_1) {  // M:8
                            DTYPE weight_value = gb_weight[(outregister_0 * 32 + (sarows_1*8 + sacols_1))][global_channel_index][wregister_1][(bram_0 * 1 + s)];
                            DTYPE input_value = gb_input[global_channel_index][((dram_0 * 14 + bram_1) + wregister_1)][output_col_base + sacols_0 + (bram_0 * 1 + s)];
                            accumulator[sarows_1*64 + sacols_0*8 + sacols_1] += weight_value * input_value;
                          }  // sacols_1 (M:8)
                        }  // sacols_0 (Q:8)
                      }  // sarows_1 (M:4)
                    }  // s
                  }  // c

                }  // wregister_1
              }  // wregister_0

            }  // bram_0

            // OutRegister: write 256 outputs to 32 port(s), folding=8
            int output_filter_tile = outregister_0;
            int output_row_tile = (dram_0 * 14 + bram_1);
            int output_col_tile = dram_1;
            int output_dram_offset = (output_filter_tile * Ptiles + output_row_tile) * Qtiles + output_col_tile;
            dram_output_p0[output_dram_offset * 8 + 0] = accumulator[0];
            dram_output_p1[output_dram_offset * 8 + 0] = accumulator[1];
            dram_output_p2[output_dram_offset * 8 + 0] = accumulator[2];
            dram_output_p3[output_dram_offset * 8 + 0] = accumulator[3];
            dram_output_p4[output_dram_offset * 8 + 0] = accumulator[4];
            dram_output_p5[output_dram_offset * 8 + 0] = accumulator[5];
            dram_output_p6[output_dram_offset * 8 + 0] = accumulator[6];
            dram_output_p7[output_dram_offset * 8 + 0] = accumulator[7];
            dram_output_p8[output_dram_offset * 8 + 0] = accumulator[8];
            dram_output_p9[output_dram_offset * 8 + 0] = accumulator[9];
            dram_output_p10[output_dram_offset * 8 + 0] = accumulator[10];
            dram_output_p11[output_dram_offset * 8 + 0] = accumulator[11];
            dram_output_p12[output_dram_offset * 8 + 0] = accumulator[12];
            dram_output_p13[output_dram_offset * 8 + 0] = accumulator[13];
            dram_output_p14[output_dram_offset * 8 + 0] = accumulator[14];
            dram_output_p15[output_dram_offset * 8 + 0] = accumulator[15];
            dram_output_p16[output_dram_offset * 8 + 0] = accumulator[16];
            dram_output_p17[output_dram_offset * 8 + 0] = accumulator[17];
            dram_output_p18[output_dram_offset * 8 + 0] = accumulator[18];
            dram_output_p19[output_dram_offset * 8 + 0] = accumulator[19];
            dram_output_p20[output_dram_offset * 8 + 0] = accumulator[20];
            dram_output_p21[output_dram_offset * 8 + 0] = accumulator[21];
            dram_output_p22[output_dram_offset * 8 + 0] = accumulator[22];
            dram_output_p23[output_dram_offset * 8 + 0] = accumulator[23];
            dram_output_p24[output_dram_offset * 8 + 0] = accumulator[24];
            dram_output_p25[output_dram_offset * 8 + 0] = accumulator[25];
            dram_output_p26[output_dram_offset * 8 + 0] = accumulator[26];
            dram_output_p27[output_dram_offset * 8 + 0] = accumulator[27];
            dram_output_p28[output_dram_offset * 8 + 0] = accumulator[28];
            dram_output_p29[output_dram_offset * 8 + 0] = accumulator[29];
            dram_output_p30[output_dram_offset * 8 + 0] = accumulator[30];
            dram_output_p31[output_dram_offset * 8 + 0] = accumulator[31];
            dram_output_p0[output_dram_offset * 8 + 1] = accumulator[32];
            dram_output_p1[output_dram_offset * 8 + 1] = accumulator[33];
            dram_output_p2[output_dram_offset * 8 + 1] = accumulator[34];
            dram_output_p3[output_dram_offset * 8 + 1] = accumulator[35];
            dram_output_p4[output_dram_offset * 8 + 1] = accumulator[36];
            dram_output_p5[output_dram_offset * 8 + 1] = accumulator[37];
            dram_output_p6[output_dram_offset * 8 + 1] = accumulator[38];
            dram_output_p7[output_dram_offset * 8 + 1] = accumulator[39];
            dram_output_p8[output_dram_offset * 8 + 1] = accumulator[40];
            dram_output_p9[output_dram_offset * 8 + 1] = accumulator[41];
            dram_output_p10[output_dram_offset * 8 + 1] = accumulator[42];
            dram_output_p11[output_dram_offset * 8 + 1] = accumulator[43];
            dram_output_p12[output_dram_offset * 8 + 1] = accumulator[44];
            dram_output_p13[output_dram_offset * 8 + 1] = accumulator[45];
            dram_output_p14[output_dram_offset * 8 + 1] = accumulator[46];
            dram_output_p15[output_dram_offset * 8 + 1] = accumulator[47];
            dram_output_p16[output_dram_offset * 8 + 1] = accumulator[48];
            dram_output_p17[output_dram_offset * 8 + 1] = accumulator[49];
            dram_output_p18[output_dram_offset * 8 + 1] = accumulator[50];
            dram_output_p19[output_dram_offset * 8 + 1] = accumulator[51];
            dram_output_p20[output_dram_offset * 8 + 1] = accumulator[52];
            dram_output_p21[output_dram_offset * 8 + 1] = accumulator[53];
            dram_output_p22[output_dram_offset * 8 + 1] = accumulator[54];
            dram_output_p23[output_dram_offset * 8 + 1] = accumulator[55];
            dram_output_p24[output_dram_offset * 8 + 1] = accumulator[56];
            dram_output_p25[output_dram_offset * 8 + 1] = accumulator[57];
            dram_output_p26[output_dram_offset * 8 + 1] = accumulator[58];
            dram_output_p27[output_dram_offset * 8 + 1] = accumulator[59];
            dram_output_p28[output_dram_offset * 8 + 1] = accumulator[60];
            dram_output_p29[output_dram_offset * 8 + 1] = accumulator[61];
            dram_output_p30[output_dram_offset * 8 + 1] = accumulator[62];
            dram_output_p31[output_dram_offset * 8 + 1] = accumulator[63];
            dram_output_p0[output_dram_offset * 8 + 2] = accumulator[64];
            dram_output_p1[output_dram_offset * 8 + 2] = accumulator[65];
            dram_output_p2[output_dram_offset * 8 + 2] = accumulator[66];
            dram_output_p3[output_dram_offset * 8 + 2] = accumulator[67];
            dram_output_p4[output_dram_offset * 8 + 2] = accumulator[68];
            dram_output_p5[output_dram_offset * 8 + 2] = accumulator[69];
            dram_output_p6[output_dram_offset * 8 + 2] = accumulator[70];
            dram_output_p7[output_dram_offset * 8 + 2] = accumulator[71];
            dram_output_p8[output_dram_offset * 8 + 2] = accumulator[72];
            dram_output_p9[output_dram_offset * 8 + 2] = accumulator[73];
            dram_output_p10[output_dram_offset * 8 + 2] = accumulator[74];
            dram_output_p11[output_dram_offset * 8 + 2] = accumulator[75];
            dram_output_p12[output_dram_offset * 8 + 2] = accumulator[76];
            dram_output_p13[output_dram_offset * 8 + 2] = accumulator[77];
            dram_output_p14[output_dram_offset * 8 + 2] = accumulator[78];
            dram_output_p15[output_dram_offset * 8 + 2] = accumulator[79];
            dram_output_p16[output_dram_offset * 8 + 2] = accumulator[80];
            dram_output_p17[output_dram_offset * 8 + 2] = accumulator[81];
            dram_output_p18[output_dram_offset * 8 + 2] = accumulator[82];
            dram_output_p19[output_dram_offset * 8 + 2] = accumulator[83];
            dram_output_p20[output_dram_offset * 8 + 2] = accumulator[84];
            dram_output_p21[output_dram_offset * 8 + 2] = accumulator[85];
            dram_output_p22[output_dram_offset * 8 + 2] = accumulator[86];
            dram_output_p23[output_dram_offset * 8 + 2] = accumulator[87];
            dram_output_p24[output_dram_offset * 8 + 2] = accumulator[88];
            dram_output_p25[output_dram_offset * 8 + 2] = accumulator[89];
            dram_output_p26[output_dram_offset * 8 + 2] = accumulator[90];
            dram_output_p27[output_dram_offset * 8 + 2] = accumulator[91];
            dram_output_p28[output_dram_offset * 8 + 2] = accumulator[92];
            dram_output_p29[output_dram_offset * 8 + 2] = accumulator[93];
            dram_output_p30[output_dram_offset * 8 + 2] = accumulator[94];
            dram_output_p31[output_dram_offset * 8 + 2] = accumulator[95];
            dram_output_p0[output_dram_offset * 8 + 3] = accumulator[96];
            dram_output_p1[output_dram_offset * 8 + 3] = accumulator[97];
            dram_output_p2[output_dram_offset * 8 + 3] = accumulator[98];
            dram_output_p3[output_dram_offset * 8 + 3] = accumulator[99];
            dram_output_p4[output_dram_offset * 8 + 3] = accumulator[100];
            dram_output_p5[output_dram_offset * 8 + 3] = accumulator[101];
            dram_output_p6[output_dram_offset * 8 + 3] = accumulator[102];
            dram_output_p7[output_dram_offset * 8 + 3] = accumulator[103];
            dram_output_p8[output_dram_offset * 8 + 3] = accumulator[104];
            dram_output_p9[output_dram_offset * 8 + 3] = accumulator[105];
            dram_output_p10[output_dram_offset * 8 + 3] = accumulator[106];
            dram_output_p11[output_dram_offset * 8 + 3] = accumulator[107];
            dram_output_p12[output_dram_offset * 8 + 3] = accumulator[108];
            dram_output_p13[output_dram_offset * 8 + 3] = accumulator[109];
            dram_output_p14[output_dram_offset * 8 + 3] = accumulator[110];
            dram_output_p15[output_dram_offset * 8 + 3] = accumulator[111];
            dram_output_p16[output_dram_offset * 8 + 3] = accumulator[112];
            dram_output_p17[output_dram_offset * 8 + 3] = accumulator[113];
            dram_output_p18[output_dram_offset * 8 + 3] = accumulator[114];
            dram_output_p19[output_dram_offset * 8 + 3] = accumulator[115];
            dram_output_p20[output_dram_offset * 8 + 3] = accumulator[116];
            dram_output_p21[output_dram_offset * 8 + 3] = accumulator[117];
            dram_output_p22[output_dram_offset * 8 + 3] = accumulator[118];
            dram_output_p23[output_dram_offset * 8 + 3] = accumulator[119];
            dram_output_p24[output_dram_offset * 8 + 3] = accumulator[120];
            dram_output_p25[output_dram_offset * 8 + 3] = accumulator[121];
            dram_output_p26[output_dram_offset * 8 + 3] = accumulator[122];
            dram_output_p27[output_dram_offset * 8 + 3] = accumulator[123];
            dram_output_p28[output_dram_offset * 8 + 3] = accumulator[124];
            dram_output_p29[output_dram_offset * 8 + 3] = accumulator[125];
            dram_output_p30[output_dram_offset * 8 + 3] = accumulator[126];
            dram_output_p31[output_dram_offset * 8 + 3] = accumulator[127];
            dram_output_p0[output_dram_offset * 8 + 4] = accumulator[128];
            dram_output_p1[output_dram_offset * 8 + 4] = accumulator[129];
            dram_output_p2[output_dram_offset * 8 + 4] = accumulator[130];
            dram_output_p3[output_dram_offset * 8 + 4] = accumulator[131];
            dram_output_p4[output_dram_offset * 8 + 4] = accumulator[132];
            dram_output_p5[output_dram_offset * 8 + 4] = accumulator[133];
            dram_output_p6[output_dram_offset * 8 + 4] = accumulator[134];
            dram_output_p7[output_dram_offset * 8 + 4] = accumulator[135];
            dram_output_p8[output_dram_offset * 8 + 4] = accumulator[136];
            dram_output_p9[output_dram_offset * 8 + 4] = accumulator[137];
            dram_output_p10[output_dram_offset * 8 + 4] = accumulator[138];
            dram_output_p11[output_dram_offset * 8 + 4] = accumulator[139];
            dram_output_p12[output_dram_offset * 8 + 4] = accumulator[140];
            dram_output_p13[output_dram_offset * 8 + 4] = accumulator[141];
            dram_output_p14[output_dram_offset * 8 + 4] = accumulator[142];
            dram_output_p15[output_dram_offset * 8 + 4] = accumulator[143];
            dram_output_p16[output_dram_offset * 8 + 4] = accumulator[144];
            dram_output_p17[output_dram_offset * 8 + 4] = accumulator[145];
            dram_output_p18[output_dram_offset * 8 + 4] = accumulator[146];
            dram_output_p19[output_dram_offset * 8 + 4] = accumulator[147];
            dram_output_p20[output_dram_offset * 8 + 4] = accumulator[148];
            dram_output_p21[output_dram_offset * 8 + 4] = accumulator[149];
            dram_output_p22[output_dram_offset * 8 + 4] = accumulator[150];
            dram_output_p23[output_dram_offset * 8 + 4] = accumulator[151];
            dram_output_p24[output_dram_offset * 8 + 4] = accumulator[152];
            dram_output_p25[output_dram_offset * 8 + 4] = accumulator[153];
            dram_output_p26[output_dram_offset * 8 + 4] = accumulator[154];
            dram_output_p27[output_dram_offset * 8 + 4] = accumulator[155];
            dram_output_p28[output_dram_offset * 8 + 4] = accumulator[156];
            dram_output_p29[output_dram_offset * 8 + 4] = accumulator[157];
            dram_output_p30[output_dram_offset * 8 + 4] = accumulator[158];
            dram_output_p31[output_dram_offset * 8 + 4] = accumulator[159];
            dram_output_p0[output_dram_offset * 8 + 5] = accumulator[160];
            dram_output_p1[output_dram_offset * 8 + 5] = accumulator[161];
            dram_output_p2[output_dram_offset * 8 + 5] = accumulator[162];
            dram_output_p3[output_dram_offset * 8 + 5] = accumulator[163];
            dram_output_p4[output_dram_offset * 8 + 5] = accumulator[164];
            dram_output_p5[output_dram_offset * 8 + 5] = accumulator[165];
            dram_output_p6[output_dram_offset * 8 + 5] = accumulator[166];
            dram_output_p7[output_dram_offset * 8 + 5] = accumulator[167];
            dram_output_p8[output_dram_offset * 8 + 5] = accumulator[168];
            dram_output_p9[output_dram_offset * 8 + 5] = accumulator[169];
            dram_output_p10[output_dram_offset * 8 + 5] = accumulator[170];
            dram_output_p11[output_dram_offset * 8 + 5] = accumulator[171];
            dram_output_p12[output_dram_offset * 8 + 5] = accumulator[172];
            dram_output_p13[output_dram_offset * 8 + 5] = accumulator[173];
            dram_output_p14[output_dram_offset * 8 + 5] = accumulator[174];
            dram_output_p15[output_dram_offset * 8 + 5] = accumulator[175];
            dram_output_p16[output_dram_offset * 8 + 5] = accumulator[176];
            dram_output_p17[output_dram_offset * 8 + 5] = accumulator[177];
            dram_output_p18[output_dram_offset * 8 + 5] = accumulator[178];
            dram_output_p19[output_dram_offset * 8 + 5] = accumulator[179];
            dram_output_p20[output_dram_offset * 8 + 5] = accumulator[180];
            dram_output_p21[output_dram_offset * 8 + 5] = accumulator[181];
            dram_output_p22[output_dram_offset * 8 + 5] = accumulator[182];
            dram_output_p23[output_dram_offset * 8 + 5] = accumulator[183];
            dram_output_p24[output_dram_offset * 8 + 5] = accumulator[184];
            dram_output_p25[output_dram_offset * 8 + 5] = accumulator[185];
            dram_output_p26[output_dram_offset * 8 + 5] = accumulator[186];
            dram_output_p27[output_dram_offset * 8 + 5] = accumulator[187];
            dram_output_p28[output_dram_offset * 8 + 5] = accumulator[188];
            dram_output_p29[output_dram_offset * 8 + 5] = accumulator[189];
            dram_output_p30[output_dram_offset * 8 + 5] = accumulator[190];
            dram_output_p31[output_dram_offset * 8 + 5] = accumulator[191];
            dram_output_p0[output_dram_offset * 8 + 6] = accumulator[192];
            dram_output_p1[output_dram_offset * 8 + 6] = accumulator[193];
            dram_output_p2[output_dram_offset * 8 + 6] = accumulator[194];
            dram_output_p3[output_dram_offset * 8 + 6] = accumulator[195];
            dram_output_p4[output_dram_offset * 8 + 6] = accumulator[196];
            dram_output_p5[output_dram_offset * 8 + 6] = accumulator[197];
            dram_output_p6[output_dram_offset * 8 + 6] = accumulator[198];
            dram_output_p7[output_dram_offset * 8 + 6] = accumulator[199];
            dram_output_p8[output_dram_offset * 8 + 6] = accumulator[200];
            dram_output_p9[output_dram_offset * 8 + 6] = accumulator[201];
            dram_output_p10[output_dram_offset * 8 + 6] = accumulator[202];
            dram_output_p11[output_dram_offset * 8 + 6] = accumulator[203];
            dram_output_p12[output_dram_offset * 8 + 6] = accumulator[204];
            dram_output_p13[output_dram_offset * 8 + 6] = accumulator[205];
            dram_output_p14[output_dram_offset * 8 + 6] = accumulator[206];
            dram_output_p15[output_dram_offset * 8 + 6] = accumulator[207];
            dram_output_p16[output_dram_offset * 8 + 6] = accumulator[208];
            dram_output_p17[output_dram_offset * 8 + 6] = accumulator[209];
            dram_output_p18[output_dram_offset * 8 + 6] = accumulator[210];
            dram_output_p19[output_dram_offset * 8 + 6] = accumulator[211];
            dram_output_p20[output_dram_offset * 8 + 6] = accumulator[212];
            dram_output_p21[output_dram_offset * 8 + 6] = accumulator[213];
            dram_output_p22[output_dram_offset * 8 + 6] = accumulator[214];
            dram_output_p23[output_dram_offset * 8 + 6] = accumulator[215];
            dram_output_p24[output_dram_offset * 8 + 6] = accumulator[216];
            dram_output_p25[output_dram_offset * 8 + 6] = accumulator[217];
            dram_output_p26[output_dram_offset * 8 + 6] = accumulator[218];
            dram_output_p27[output_dram_offset * 8 + 6] = accumulator[219];
            dram_output_p28[output_dram_offset * 8 + 6] = accumulator[220];
            dram_output_p29[output_dram_offset * 8 + 6] = accumulator[221];
            dram_output_p30[output_dram_offset * 8 + 6] = accumulator[222];
            dram_output_p31[output_dram_offset * 8 + 6] = accumulator[223];
            dram_output_p0[output_dram_offset * 8 + 7] = accumulator[224];
            dram_output_p1[output_dram_offset * 8 + 7] = accumulator[225];
            dram_output_p2[output_dram_offset * 8 + 7] = accumulator[226];
            dram_output_p3[output_dram_offset * 8 + 7] = accumulator[227];
            dram_output_p4[output_dram_offset * 8 + 7] = accumulator[228];
            dram_output_p5[output_dram_offset * 8 + 7] = accumulator[229];
            dram_output_p6[output_dram_offset * 8 + 7] = accumulator[230];
            dram_output_p7[output_dram_offset * 8 + 7] = accumulator[231];
            dram_output_p8[output_dram_offset * 8 + 7] = accumulator[232];
            dram_output_p9[output_dram_offset * 8 + 7] = accumulator[233];
            dram_output_p10[output_dram_offset * 8 + 7] = accumulator[234];
            dram_output_p11[output_dram_offset * 8 + 7] = accumulator[235];
            dram_output_p12[output_dram_offset * 8 + 7] = accumulator[236];
            dram_output_p13[output_dram_offset * 8 + 7] = accumulator[237];
            dram_output_p14[output_dram_offset * 8 + 7] = accumulator[238];
            dram_output_p15[output_dram_offset * 8 + 7] = accumulator[239];
            dram_output_p16[output_dram_offset * 8 + 7] = accumulator[240];
            dram_output_p17[output_dram_offset * 8 + 7] = accumulator[241];
            dram_output_p18[output_dram_offset * 8 + 7] = accumulator[242];
            dram_output_p19[output_dram_offset * 8 + 7] = accumulator[243];
            dram_output_p20[output_dram_offset * 8 + 7] = accumulator[244];
            dram_output_p21[output_dram_offset * 8 + 7] = accumulator[245];
            dram_output_p22[output_dram_offset * 8 + 7] = accumulator[246];
            dram_output_p23[output_dram_offset * 8 + 7] = accumulator[247];
            dram_output_p24[output_dram_offset * 8 + 7] = accumulator[248];
            dram_output_p25[output_dram_offset * 8 + 7] = accumulator[249];
            dram_output_p26[output_dram_offset * 8 + 7] = accumulator[250];
            dram_output_p27[output_dram_offset * 8 + 7] = accumulator[251];
            dram_output_p28[output_dram_offset * 8 + 7] = accumulator[252];
            dram_output_p29[output_dram_offset * 8 + 7] = accumulator[253];
            dram_output_p30[output_dram_offset * 8 + 7] = accumulator[254];
            dram_output_p31[output_dram_offset * 8 + 7] = accumulator[255];
          }  // bram_1
        }  // dram_1
      }  // dram_0
    }  // outregister_0
}
