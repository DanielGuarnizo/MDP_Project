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
static DTYPE bram_weight[64][64][3][3];
static DTYPE bram_input[64][16][10];
// Partial sums across the outermost reduction loop -- 7168 elems
// (28672 B). Required by FF's loop order; see _emit_buf_output_decl.
static DTYPE bram_output[14][2][4][8][8];
void top_level(DTYPE *dram_input_p0, DTYPE *dram_input_p1, DTYPE *dram_input_p2, DTYPE *dram_input_p3, DTYPE *dram_input_p4, DTYPE *dram_input_p5, DTYPE *dram_input_p6, DTYPE *dram_input_p7, DTYPE *dram_input_p8, DTYPE *dram_input_p9, DTYPE *dram_input_p10, DTYPE *dram_input_p11, DTYPE *dram_input_p12, DTYPE *dram_input_p13, DTYPE *dram_input_p14, DTYPE *dram_input_p15, DTYPE *dram_weight_p0, DTYPE *dram_weight_p1, DTYPE *dram_weight_p2, DTYPE *dram_weight_p3, DTYPE *dram_weight_p4, DTYPE *dram_weight_p5, DTYPE *dram_weight_p6, DTYPE *dram_weight_p7, DTYPE *dram_weight_p8, DTYPE *dram_weight_p9, DTYPE *dram_weight_p10, DTYPE *dram_weight_p11, DTYPE *dram_weight_p12, DTYPE *dram_weight_p13, DTYPE *dram_weight_p14, DTYPE *dram_weight_p15, DTYPE *dram_output_p0, DTYPE *dram_output_p1, DTYPE *dram_output_p2, DTYPE *dram_output_p3, DTYPE *dram_output_p4, DTYPE *dram_output_p5, DTYPE *dram_output_p6, DTYPE *dram_output_p7, DTYPE *dram_output_p8, DTYPE *dram_output_p9, DTYPE *dram_output_p10, DTYPE *dram_output_p11, DTYPE *dram_output_p12, DTYPE *dram_output_p13, DTYPE *dram_output_p14, DTYPE *dram_output_p15, DTYPE *dram_output_p16, DTYPE *dram_output_p17, DTYPE *dram_output_p18, DTYPE *dram_output_p19, DTYPE *dram_output_p20, DTYPE *dram_output_p21, DTYPE *dram_output_p22, DTYPE *dram_output_p23, DTYPE *dram_output_p24, DTYPE *dram_output_p25, DTYPE *dram_output_p26, DTYPE *dram_output_p27, DTYPE *dram_output_p28, DTYPE *dram_output_p29, DTYPE *dram_output_p30, DTYPE *dram_output_p31)
{
    // seq (all-nounroll) Eyeriss CONV — loop structure mirrors FF mapping hierarchy
    const int M=64, P=56, Q=56, C=64, R=3, S=3;
    const int H=58, W=58;
    const int Ptiles=56, Qtiles=7;
    const int input_ports=16;

    // Accumulator: flat 1D at function scope → GCC SROA → 256 scalar regs
    DTYPE accumulator[2][256];

    // ---- GlobalBuffer weight preload: wt_ideal = 64*64*3*3 AXI reads ----
    for (int _gm = 0; _gm < 64; ++_gm) {
      for (int _gc = 0; _gc < 64; ++_gc) {
        for (int _gr = 0; _gr < 3; ++_gr) {
          for (int _gs = 0; _gs < 3; ++_gs) {
            int weight_port_index = _gc % 16;
            int _cb = _gc / 16;
            int _wa = (_gm * ((64 + 16 - 1) / 16) + _cb) * (3 * 3) + _gr * 3 + _gs;
            switch(weight_port_index) {
              case 0: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p0[_wa]; break;
              case 1: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p1[_wa]; break;
              case 2: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p2[_wa]; break;
              case 3: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p3[_wa]; break;
              case 4: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p4[_wa]; break;
              case 5: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p5[_wa]; break;
              case 6: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p6[_wa]; break;
              case 7: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p7[_wa]; break;
              case 8: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p8[_wa]; break;
              case 9: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p9[_wa]; break;
              case 10: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p10[_wa]; break;
              case 11: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p11[_wa]; break;
              case 12: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p12[_wa]; break;
              case 13: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p13[_wa]; break;
              case 14: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p14[_wa]; break;
              case 15: bram_weight[_gm][_gc][_gr][_gs] = dram_weight_p15[_wa]; break;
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
        for (int z_bram_1 = 0; z_bram_1 < 14; ++z_bram_1) {
          #pragma GCC nounroll
          for (int z_outregister_0 = 0; z_outregister_0 < 2; ++z_outregister_0) {
            #pragma GCC unroll 4
            for (int z_sarows_1 = 0; z_sarows_1 < 4; ++z_sarows_1) {
              #pragma GCC unroll 8
              for (int z_sacols_0 = 0; z_sacols_0 < 8; ++z_sacols_0) {
                #pragma GCC unroll 8
                for (int z_sacols_1 = 0; z_sacols_1 < 8; ++z_sacols_1) {
                  bram_output[z_bram_1][z_outregister_0][z_sarows_1][z_sacols_0][z_sacols_1] = 0.0f;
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
                int input_port_index = _sc % 16;
                int _cb = _sc / 16;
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
                  case 8: bram_input[_gc][_gr][_gw] = dram_input_p8[_ia]; break;
                  case 9: bram_input[_gc][_gr][_gw] = dram_input_p9[_ia]; break;
                  case 10: bram_input[_gc][_gr][_gw] = dram_input_p10[_ia]; break;
                  case 11: bram_input[_gc][_gr][_gw] = dram_input_p11[_ia]; break;
                  case 12: bram_input[_gc][_gr][_gw] = dram_input_p12[_ia]; break;
                  case 13: bram_input[_gc][_gr][_gw] = dram_input_p13[_ia]; break;
                  case 14: bram_input[_gc][_gr][_gw] = dram_input_p14[_ia]; break;
                  case 15: bram_input[_gc][_gr][_gw] = dram_input_p15[_ia]; break;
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
          // BRAM_1 = P:14
          #pragma GCC nounroll
          for (int bram_1 = 0; bram_1 < 14; ++bram_1) {
            // Zero accumulator (nounroll — non-spatial init)
            #pragma GCC nounroll
            for (int outregister_0 = 0; outregister_0 < 2; ++outregister_0) {
              #pragma GCC nounroll
              for (int accumulator_dim_index = 0; accumulator_dim_index < 256; ++accumulator_dim_index) accumulator[outregister_0][accumulator_dim_index] = 0.0f;
            }

            // WRegister → C:4
            #pragma GCC nounroll
            for (int wregister_0 = 0; wregister_0 < 4; ++wregister_0) {
              // WRegister → R:3
              #pragma GCC nounroll
              for (int wregister_1 = 0; wregister_1 < 3; ++wregister_1) {
                // OutRegister_0 = M:2
                #pragma GCC nounroll
                for (int outregister_0 = 0; outregister_0 < 2; ++outregister_0) {
                  // SARows C:16 -- sequential (reduction)
                  #pragma GCC nounroll
                  for (int c = 0; c < 16; ++c) {
                    int global_channel_index = wregister_0 * 16 + c;
                    int local_channel_index = wregister_0 * 16 + c;
                    int output_col_base = 0;

                    // SARows S:1
                    #pragma GCC nounroll
                    for (int s = 0; s < 1; ++s) {
                      #pragma GCC nounroll
                      for (int sarows_1 = 0; sarows_1 < 4; ++sarows_1) {  // M:4
                        #pragma GCC nounroll
                        for (int sacols_0 = 0; sacols_0 < 8; ++sacols_0) {  // Q:8
                          #pragma GCC nounroll
                          for (int sacols_1 = 0; sacols_1 < 8; ++sacols_1) {  // M:8
                            DTYPE weight_value = bram_weight[(outregister_0 * 32 + (sarows_1*8 + sacols_1))][global_channel_index][wregister_1][(bram_0 * 1 + s)];
                            DTYPE input_value = bram_input[local_channel_index][(bram_1 + wregister_1)][output_col_base + sacols_0 + (bram_0 * 1 + s)];
                            accumulator[outregister_0][sarows_1*64 + sacols_0*8 + sacols_1] += weight_value * input_value;
                          }  // sacols_1 (M:8)
                        }  // sacols_0 (Q:8)
                      }  // sarows_1 (M:4)
                    }  // s
                  }  // c

                }  // outregister_0
              }  // wregister_1
            }  // wregister_0

            // OutRegister_0 = M:2
            #pragma GCC nounroll
            for (int outregister_0 = 0; outregister_0 < 2; ++outregister_0) {
              // accumulate this pass into the partial-sum buffer
              bram_output[bram_1][outregister_0][0][0][0] += accumulator[outregister_0][0];
              bram_output[bram_1][outregister_0][0][0][1] += accumulator[outregister_0][1];
              bram_output[bram_1][outregister_0][0][0][2] += accumulator[outregister_0][2];
              bram_output[bram_1][outregister_0][0][0][3] += accumulator[outregister_0][3];
              bram_output[bram_1][outregister_0][0][0][4] += accumulator[outregister_0][4];
              bram_output[bram_1][outregister_0][0][0][5] += accumulator[outregister_0][5];
              bram_output[bram_1][outregister_0][0][0][6] += accumulator[outregister_0][6];
              bram_output[bram_1][outregister_0][0][0][7] += accumulator[outregister_0][7];
              bram_output[bram_1][outregister_0][0][1][0] += accumulator[outregister_0][8];
              bram_output[bram_1][outregister_0][0][1][1] += accumulator[outregister_0][9];
              bram_output[bram_1][outregister_0][0][1][2] += accumulator[outregister_0][10];
              bram_output[bram_1][outregister_0][0][1][3] += accumulator[outregister_0][11];
              bram_output[bram_1][outregister_0][0][1][4] += accumulator[outregister_0][12];
              bram_output[bram_1][outregister_0][0][1][5] += accumulator[outregister_0][13];
              bram_output[bram_1][outregister_0][0][1][6] += accumulator[outregister_0][14];
              bram_output[bram_1][outregister_0][0][1][7] += accumulator[outregister_0][15];
              bram_output[bram_1][outregister_0][0][2][0] += accumulator[outregister_0][16];
              bram_output[bram_1][outregister_0][0][2][1] += accumulator[outregister_0][17];
              bram_output[bram_1][outregister_0][0][2][2] += accumulator[outregister_0][18];
              bram_output[bram_1][outregister_0][0][2][3] += accumulator[outregister_0][19];
              bram_output[bram_1][outregister_0][0][2][4] += accumulator[outregister_0][20];
              bram_output[bram_1][outregister_0][0][2][5] += accumulator[outregister_0][21];
              bram_output[bram_1][outregister_0][0][2][6] += accumulator[outregister_0][22];
              bram_output[bram_1][outregister_0][0][2][7] += accumulator[outregister_0][23];
              bram_output[bram_1][outregister_0][0][3][0] += accumulator[outregister_0][24];
              bram_output[bram_1][outregister_0][0][3][1] += accumulator[outregister_0][25];
              bram_output[bram_1][outregister_0][0][3][2] += accumulator[outregister_0][26];
              bram_output[bram_1][outregister_0][0][3][3] += accumulator[outregister_0][27];
              bram_output[bram_1][outregister_0][0][3][4] += accumulator[outregister_0][28];
              bram_output[bram_1][outregister_0][0][3][5] += accumulator[outregister_0][29];
              bram_output[bram_1][outregister_0][0][3][6] += accumulator[outregister_0][30];
              bram_output[bram_1][outregister_0][0][3][7] += accumulator[outregister_0][31];
              bram_output[bram_1][outregister_0][0][4][0] += accumulator[outregister_0][32];
              bram_output[bram_1][outregister_0][0][4][1] += accumulator[outregister_0][33];
              bram_output[bram_1][outregister_0][0][4][2] += accumulator[outregister_0][34];
              bram_output[bram_1][outregister_0][0][4][3] += accumulator[outregister_0][35];
              bram_output[bram_1][outregister_0][0][4][4] += accumulator[outregister_0][36];
              bram_output[bram_1][outregister_0][0][4][5] += accumulator[outregister_0][37];
              bram_output[bram_1][outregister_0][0][4][6] += accumulator[outregister_0][38];
              bram_output[bram_1][outregister_0][0][4][7] += accumulator[outregister_0][39];
              bram_output[bram_1][outregister_0][0][5][0] += accumulator[outregister_0][40];
              bram_output[bram_1][outregister_0][0][5][1] += accumulator[outregister_0][41];
              bram_output[bram_1][outregister_0][0][5][2] += accumulator[outregister_0][42];
              bram_output[bram_1][outregister_0][0][5][3] += accumulator[outregister_0][43];
              bram_output[bram_1][outregister_0][0][5][4] += accumulator[outregister_0][44];
              bram_output[bram_1][outregister_0][0][5][5] += accumulator[outregister_0][45];
              bram_output[bram_1][outregister_0][0][5][6] += accumulator[outregister_0][46];
              bram_output[bram_1][outregister_0][0][5][7] += accumulator[outregister_0][47];
              bram_output[bram_1][outregister_0][0][6][0] += accumulator[outregister_0][48];
              bram_output[bram_1][outregister_0][0][6][1] += accumulator[outregister_0][49];
              bram_output[bram_1][outregister_0][0][6][2] += accumulator[outregister_0][50];
              bram_output[bram_1][outregister_0][0][6][3] += accumulator[outregister_0][51];
              bram_output[bram_1][outregister_0][0][6][4] += accumulator[outregister_0][52];
              bram_output[bram_1][outregister_0][0][6][5] += accumulator[outregister_0][53];
              bram_output[bram_1][outregister_0][0][6][6] += accumulator[outregister_0][54];
              bram_output[bram_1][outregister_0][0][6][7] += accumulator[outregister_0][55];
              bram_output[bram_1][outregister_0][0][7][0] += accumulator[outregister_0][56];
              bram_output[bram_1][outregister_0][0][7][1] += accumulator[outregister_0][57];
              bram_output[bram_1][outregister_0][0][7][2] += accumulator[outregister_0][58];
              bram_output[bram_1][outregister_0][0][7][3] += accumulator[outregister_0][59];
              bram_output[bram_1][outregister_0][0][7][4] += accumulator[outregister_0][60];
              bram_output[bram_1][outregister_0][0][7][5] += accumulator[outregister_0][61];
              bram_output[bram_1][outregister_0][0][7][6] += accumulator[outregister_0][62];
              bram_output[bram_1][outregister_0][0][7][7] += accumulator[outregister_0][63];
              bram_output[bram_1][outregister_0][1][0][0] += accumulator[outregister_0][64];
              bram_output[bram_1][outregister_0][1][0][1] += accumulator[outregister_0][65];
              bram_output[bram_1][outregister_0][1][0][2] += accumulator[outregister_0][66];
              bram_output[bram_1][outregister_0][1][0][3] += accumulator[outregister_0][67];
              bram_output[bram_1][outregister_0][1][0][4] += accumulator[outregister_0][68];
              bram_output[bram_1][outregister_0][1][0][5] += accumulator[outregister_0][69];
              bram_output[bram_1][outregister_0][1][0][6] += accumulator[outregister_0][70];
              bram_output[bram_1][outregister_0][1][0][7] += accumulator[outregister_0][71];
              bram_output[bram_1][outregister_0][1][1][0] += accumulator[outregister_0][72];
              bram_output[bram_1][outregister_0][1][1][1] += accumulator[outregister_0][73];
              bram_output[bram_1][outregister_0][1][1][2] += accumulator[outregister_0][74];
              bram_output[bram_1][outregister_0][1][1][3] += accumulator[outregister_0][75];
              bram_output[bram_1][outregister_0][1][1][4] += accumulator[outregister_0][76];
              bram_output[bram_1][outregister_0][1][1][5] += accumulator[outregister_0][77];
              bram_output[bram_1][outregister_0][1][1][6] += accumulator[outregister_0][78];
              bram_output[bram_1][outregister_0][1][1][7] += accumulator[outregister_0][79];
              bram_output[bram_1][outregister_0][1][2][0] += accumulator[outregister_0][80];
              bram_output[bram_1][outregister_0][1][2][1] += accumulator[outregister_0][81];
              bram_output[bram_1][outregister_0][1][2][2] += accumulator[outregister_0][82];
              bram_output[bram_1][outregister_0][1][2][3] += accumulator[outregister_0][83];
              bram_output[bram_1][outregister_0][1][2][4] += accumulator[outregister_0][84];
              bram_output[bram_1][outregister_0][1][2][5] += accumulator[outregister_0][85];
              bram_output[bram_1][outregister_0][1][2][6] += accumulator[outregister_0][86];
              bram_output[bram_1][outregister_0][1][2][7] += accumulator[outregister_0][87];
              bram_output[bram_1][outregister_0][1][3][0] += accumulator[outregister_0][88];
              bram_output[bram_1][outregister_0][1][3][1] += accumulator[outregister_0][89];
              bram_output[bram_1][outregister_0][1][3][2] += accumulator[outregister_0][90];
              bram_output[bram_1][outregister_0][1][3][3] += accumulator[outregister_0][91];
              bram_output[bram_1][outregister_0][1][3][4] += accumulator[outregister_0][92];
              bram_output[bram_1][outregister_0][1][3][5] += accumulator[outregister_0][93];
              bram_output[bram_1][outregister_0][1][3][6] += accumulator[outregister_0][94];
              bram_output[bram_1][outregister_0][1][3][7] += accumulator[outregister_0][95];
              bram_output[bram_1][outregister_0][1][4][0] += accumulator[outregister_0][96];
              bram_output[bram_1][outregister_0][1][4][1] += accumulator[outregister_0][97];
              bram_output[bram_1][outregister_0][1][4][2] += accumulator[outregister_0][98];
              bram_output[bram_1][outregister_0][1][4][3] += accumulator[outregister_0][99];
              bram_output[bram_1][outregister_0][1][4][4] += accumulator[outregister_0][100];
              bram_output[bram_1][outregister_0][1][4][5] += accumulator[outregister_0][101];
              bram_output[bram_1][outregister_0][1][4][6] += accumulator[outregister_0][102];
              bram_output[bram_1][outregister_0][1][4][7] += accumulator[outregister_0][103];
              bram_output[bram_1][outregister_0][1][5][0] += accumulator[outregister_0][104];
              bram_output[bram_1][outregister_0][1][5][1] += accumulator[outregister_0][105];
              bram_output[bram_1][outregister_0][1][5][2] += accumulator[outregister_0][106];
              bram_output[bram_1][outregister_0][1][5][3] += accumulator[outregister_0][107];
              bram_output[bram_1][outregister_0][1][5][4] += accumulator[outregister_0][108];
              bram_output[bram_1][outregister_0][1][5][5] += accumulator[outregister_0][109];
              bram_output[bram_1][outregister_0][1][5][6] += accumulator[outregister_0][110];
              bram_output[bram_1][outregister_0][1][5][7] += accumulator[outregister_0][111];
              bram_output[bram_1][outregister_0][1][6][0] += accumulator[outregister_0][112];
              bram_output[bram_1][outregister_0][1][6][1] += accumulator[outregister_0][113];
              bram_output[bram_1][outregister_0][1][6][2] += accumulator[outregister_0][114];
              bram_output[bram_1][outregister_0][1][6][3] += accumulator[outregister_0][115];
              bram_output[bram_1][outregister_0][1][6][4] += accumulator[outregister_0][116];
              bram_output[bram_1][outregister_0][1][6][5] += accumulator[outregister_0][117];
              bram_output[bram_1][outregister_0][1][6][6] += accumulator[outregister_0][118];
              bram_output[bram_1][outregister_0][1][6][7] += accumulator[outregister_0][119];
              bram_output[bram_1][outregister_0][1][7][0] += accumulator[outregister_0][120];
              bram_output[bram_1][outregister_0][1][7][1] += accumulator[outregister_0][121];
              bram_output[bram_1][outregister_0][1][7][2] += accumulator[outregister_0][122];
              bram_output[bram_1][outregister_0][1][7][3] += accumulator[outregister_0][123];
              bram_output[bram_1][outregister_0][1][7][4] += accumulator[outregister_0][124];
              bram_output[bram_1][outregister_0][1][7][5] += accumulator[outregister_0][125];
              bram_output[bram_1][outregister_0][1][7][6] += accumulator[outregister_0][126];
              bram_output[bram_1][outregister_0][1][7][7] += accumulator[outregister_0][127];
              bram_output[bram_1][outregister_0][2][0][0] += accumulator[outregister_0][128];
              bram_output[bram_1][outregister_0][2][0][1] += accumulator[outregister_0][129];
              bram_output[bram_1][outregister_0][2][0][2] += accumulator[outregister_0][130];
              bram_output[bram_1][outregister_0][2][0][3] += accumulator[outregister_0][131];
              bram_output[bram_1][outregister_0][2][0][4] += accumulator[outregister_0][132];
              bram_output[bram_1][outregister_0][2][0][5] += accumulator[outregister_0][133];
              bram_output[bram_1][outregister_0][2][0][6] += accumulator[outregister_0][134];
              bram_output[bram_1][outregister_0][2][0][7] += accumulator[outregister_0][135];
              bram_output[bram_1][outregister_0][2][1][0] += accumulator[outregister_0][136];
              bram_output[bram_1][outregister_0][2][1][1] += accumulator[outregister_0][137];
              bram_output[bram_1][outregister_0][2][1][2] += accumulator[outregister_0][138];
              bram_output[bram_1][outregister_0][2][1][3] += accumulator[outregister_0][139];
              bram_output[bram_1][outregister_0][2][1][4] += accumulator[outregister_0][140];
              bram_output[bram_1][outregister_0][2][1][5] += accumulator[outregister_0][141];
              bram_output[bram_1][outregister_0][2][1][6] += accumulator[outregister_0][142];
              bram_output[bram_1][outregister_0][2][1][7] += accumulator[outregister_0][143];
              bram_output[bram_1][outregister_0][2][2][0] += accumulator[outregister_0][144];
              bram_output[bram_1][outregister_0][2][2][1] += accumulator[outregister_0][145];
              bram_output[bram_1][outregister_0][2][2][2] += accumulator[outregister_0][146];
              bram_output[bram_1][outregister_0][2][2][3] += accumulator[outregister_0][147];
              bram_output[bram_1][outregister_0][2][2][4] += accumulator[outregister_0][148];
              bram_output[bram_1][outregister_0][2][2][5] += accumulator[outregister_0][149];
              bram_output[bram_1][outregister_0][2][2][6] += accumulator[outregister_0][150];
              bram_output[bram_1][outregister_0][2][2][7] += accumulator[outregister_0][151];
              bram_output[bram_1][outregister_0][2][3][0] += accumulator[outregister_0][152];
              bram_output[bram_1][outregister_0][2][3][1] += accumulator[outregister_0][153];
              bram_output[bram_1][outregister_0][2][3][2] += accumulator[outregister_0][154];
              bram_output[bram_1][outregister_0][2][3][3] += accumulator[outregister_0][155];
              bram_output[bram_1][outregister_0][2][3][4] += accumulator[outregister_0][156];
              bram_output[bram_1][outregister_0][2][3][5] += accumulator[outregister_0][157];
              bram_output[bram_1][outregister_0][2][3][6] += accumulator[outregister_0][158];
              bram_output[bram_1][outregister_0][2][3][7] += accumulator[outregister_0][159];
              bram_output[bram_1][outregister_0][2][4][0] += accumulator[outregister_0][160];
              bram_output[bram_1][outregister_0][2][4][1] += accumulator[outregister_0][161];
              bram_output[bram_1][outregister_0][2][4][2] += accumulator[outregister_0][162];
              bram_output[bram_1][outregister_0][2][4][3] += accumulator[outregister_0][163];
              bram_output[bram_1][outregister_0][2][4][4] += accumulator[outregister_0][164];
              bram_output[bram_1][outregister_0][2][4][5] += accumulator[outregister_0][165];
              bram_output[bram_1][outregister_0][2][4][6] += accumulator[outregister_0][166];
              bram_output[bram_1][outregister_0][2][4][7] += accumulator[outregister_0][167];
              bram_output[bram_1][outregister_0][2][5][0] += accumulator[outregister_0][168];
              bram_output[bram_1][outregister_0][2][5][1] += accumulator[outregister_0][169];
              bram_output[bram_1][outregister_0][2][5][2] += accumulator[outregister_0][170];
              bram_output[bram_1][outregister_0][2][5][3] += accumulator[outregister_0][171];
              bram_output[bram_1][outregister_0][2][5][4] += accumulator[outregister_0][172];
              bram_output[bram_1][outregister_0][2][5][5] += accumulator[outregister_0][173];
              bram_output[bram_1][outregister_0][2][5][6] += accumulator[outregister_0][174];
              bram_output[bram_1][outregister_0][2][5][7] += accumulator[outregister_0][175];
              bram_output[bram_1][outregister_0][2][6][0] += accumulator[outregister_0][176];
              bram_output[bram_1][outregister_0][2][6][1] += accumulator[outregister_0][177];
              bram_output[bram_1][outregister_0][2][6][2] += accumulator[outregister_0][178];
              bram_output[bram_1][outregister_0][2][6][3] += accumulator[outregister_0][179];
              bram_output[bram_1][outregister_0][2][6][4] += accumulator[outregister_0][180];
              bram_output[bram_1][outregister_0][2][6][5] += accumulator[outregister_0][181];
              bram_output[bram_1][outregister_0][2][6][6] += accumulator[outregister_0][182];
              bram_output[bram_1][outregister_0][2][6][7] += accumulator[outregister_0][183];
              bram_output[bram_1][outregister_0][2][7][0] += accumulator[outregister_0][184];
              bram_output[bram_1][outregister_0][2][7][1] += accumulator[outregister_0][185];
              bram_output[bram_1][outregister_0][2][7][2] += accumulator[outregister_0][186];
              bram_output[bram_1][outregister_0][2][7][3] += accumulator[outregister_0][187];
              bram_output[bram_1][outregister_0][2][7][4] += accumulator[outregister_0][188];
              bram_output[bram_1][outregister_0][2][7][5] += accumulator[outregister_0][189];
              bram_output[bram_1][outregister_0][2][7][6] += accumulator[outregister_0][190];
              bram_output[bram_1][outregister_0][2][7][7] += accumulator[outregister_0][191];
              bram_output[bram_1][outregister_0][3][0][0] += accumulator[outregister_0][192];
              bram_output[bram_1][outregister_0][3][0][1] += accumulator[outregister_0][193];
              bram_output[bram_1][outregister_0][3][0][2] += accumulator[outregister_0][194];
              bram_output[bram_1][outregister_0][3][0][3] += accumulator[outregister_0][195];
              bram_output[bram_1][outregister_0][3][0][4] += accumulator[outregister_0][196];
              bram_output[bram_1][outregister_0][3][0][5] += accumulator[outregister_0][197];
              bram_output[bram_1][outregister_0][3][0][6] += accumulator[outregister_0][198];
              bram_output[bram_1][outregister_0][3][0][7] += accumulator[outregister_0][199];
              bram_output[bram_1][outregister_0][3][1][0] += accumulator[outregister_0][200];
              bram_output[bram_1][outregister_0][3][1][1] += accumulator[outregister_0][201];
              bram_output[bram_1][outregister_0][3][1][2] += accumulator[outregister_0][202];
              bram_output[bram_1][outregister_0][3][1][3] += accumulator[outregister_0][203];
              bram_output[bram_1][outregister_0][3][1][4] += accumulator[outregister_0][204];
              bram_output[bram_1][outregister_0][3][1][5] += accumulator[outregister_0][205];
              bram_output[bram_1][outregister_0][3][1][6] += accumulator[outregister_0][206];
              bram_output[bram_1][outregister_0][3][1][7] += accumulator[outregister_0][207];
              bram_output[bram_1][outregister_0][3][2][0] += accumulator[outregister_0][208];
              bram_output[bram_1][outregister_0][3][2][1] += accumulator[outregister_0][209];
              bram_output[bram_1][outregister_0][3][2][2] += accumulator[outregister_0][210];
              bram_output[bram_1][outregister_0][3][2][3] += accumulator[outregister_0][211];
              bram_output[bram_1][outregister_0][3][2][4] += accumulator[outregister_0][212];
              bram_output[bram_1][outregister_0][3][2][5] += accumulator[outregister_0][213];
              bram_output[bram_1][outregister_0][3][2][6] += accumulator[outregister_0][214];
              bram_output[bram_1][outregister_0][3][2][7] += accumulator[outregister_0][215];
              bram_output[bram_1][outregister_0][3][3][0] += accumulator[outregister_0][216];
              bram_output[bram_1][outregister_0][3][3][1] += accumulator[outregister_0][217];
              bram_output[bram_1][outregister_0][3][3][2] += accumulator[outregister_0][218];
              bram_output[bram_1][outregister_0][3][3][3] += accumulator[outregister_0][219];
              bram_output[bram_1][outregister_0][3][3][4] += accumulator[outregister_0][220];
              bram_output[bram_1][outregister_0][3][3][5] += accumulator[outregister_0][221];
              bram_output[bram_1][outregister_0][3][3][6] += accumulator[outregister_0][222];
              bram_output[bram_1][outregister_0][3][3][7] += accumulator[outregister_0][223];
              bram_output[bram_1][outregister_0][3][4][0] += accumulator[outregister_0][224];
              bram_output[bram_1][outregister_0][3][4][1] += accumulator[outregister_0][225];
              bram_output[bram_1][outregister_0][3][4][2] += accumulator[outregister_0][226];
              bram_output[bram_1][outregister_0][3][4][3] += accumulator[outregister_0][227];
              bram_output[bram_1][outregister_0][3][4][4] += accumulator[outregister_0][228];
              bram_output[bram_1][outregister_0][3][4][5] += accumulator[outregister_0][229];
              bram_output[bram_1][outregister_0][3][4][6] += accumulator[outregister_0][230];
              bram_output[bram_1][outregister_0][3][4][7] += accumulator[outregister_0][231];
              bram_output[bram_1][outregister_0][3][5][0] += accumulator[outregister_0][232];
              bram_output[bram_1][outregister_0][3][5][1] += accumulator[outregister_0][233];
              bram_output[bram_1][outregister_0][3][5][2] += accumulator[outregister_0][234];
              bram_output[bram_1][outregister_0][3][5][3] += accumulator[outregister_0][235];
              bram_output[bram_1][outregister_0][3][5][4] += accumulator[outregister_0][236];
              bram_output[bram_1][outregister_0][3][5][5] += accumulator[outregister_0][237];
              bram_output[bram_1][outregister_0][3][5][6] += accumulator[outregister_0][238];
              bram_output[bram_1][outregister_0][3][5][7] += accumulator[outregister_0][239];
              bram_output[bram_1][outregister_0][3][6][0] += accumulator[outregister_0][240];
              bram_output[bram_1][outregister_0][3][6][1] += accumulator[outregister_0][241];
              bram_output[bram_1][outregister_0][3][6][2] += accumulator[outregister_0][242];
              bram_output[bram_1][outregister_0][3][6][3] += accumulator[outregister_0][243];
              bram_output[bram_1][outregister_0][3][6][4] += accumulator[outregister_0][244];
              bram_output[bram_1][outregister_0][3][6][5] += accumulator[outregister_0][245];
              bram_output[bram_1][outregister_0][3][6][6] += accumulator[outregister_0][246];
              bram_output[bram_1][outregister_0][3][6][7] += accumulator[outregister_0][247];
              bram_output[bram_1][outregister_0][3][7][0] += accumulator[outregister_0][248];
              bram_output[bram_1][outregister_0][3][7][1] += accumulator[outregister_0][249];
              bram_output[bram_1][outregister_0][3][7][2] += accumulator[outregister_0][250];
              bram_output[bram_1][outregister_0][3][7][3] += accumulator[outregister_0][251];
              bram_output[bram_1][outregister_0][3][7][4] += accumulator[outregister_0][252];
              bram_output[bram_1][outregister_0][3][7][5] += accumulator[outregister_0][253];
              bram_output[bram_1][outregister_0][3][7][6] += accumulator[outregister_0][254];
              bram_output[bram_1][outregister_0][3][7][7] += accumulator[outregister_0][255];

            }  // outregister_0
          }  // bram_1
        }  // bram_0
        // drain partial-sum buffer -> DRAM (7168 elems)
        #pragma GCC nounroll
        for (int bram_1 = 0; bram_1 < 14; ++bram_1) {
          #pragma GCC nounroll
          for (int outregister_0 = 0; outregister_0 < 2; ++outregister_0) {
            int output_filter_tile = outregister_0;
            int output_row_tile = (dram_0 * 14 + bram_1);
            int output_col_tile = dram_1;
            int output_dram_offset = (output_filter_tile * Ptiles + output_row_tile) * Qtiles + output_col_tile;
            dram_output_p0[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][0][0];
            dram_output_p1[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][0][1];
            dram_output_p2[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][0][2];
            dram_output_p3[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][0][3];
            dram_output_p4[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][0][4];
            dram_output_p5[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][0][5];
            dram_output_p6[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][0][6];
            dram_output_p7[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][0][7];
            dram_output_p8[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][1][0];
            dram_output_p9[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][1][1];
            dram_output_p10[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][1][2];
            dram_output_p11[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][1][3];
            dram_output_p12[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][1][4];
            dram_output_p13[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][1][5];
            dram_output_p14[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][1][6];
            dram_output_p15[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][1][7];
            dram_output_p16[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][2][0];
            dram_output_p17[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][2][1];
            dram_output_p18[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][2][2];
            dram_output_p19[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][2][3];
            dram_output_p20[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][2][4];
            dram_output_p21[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][2][5];
            dram_output_p22[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][2][6];
            dram_output_p23[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][2][7];
            dram_output_p24[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][3][0];
            dram_output_p25[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][3][1];
            dram_output_p26[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][3][2];
            dram_output_p27[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][3][3];
            dram_output_p28[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][3][4];
            dram_output_p29[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][3][5];
            dram_output_p30[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][3][6];
            dram_output_p31[output_dram_offset * 8 + 0] = bram_output[bram_1][outregister_0][0][3][7];
            dram_output_p0[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][4][0];
            dram_output_p1[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][4][1];
            dram_output_p2[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][4][2];
            dram_output_p3[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][4][3];
            dram_output_p4[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][4][4];
            dram_output_p5[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][4][5];
            dram_output_p6[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][4][6];
            dram_output_p7[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][4][7];
            dram_output_p8[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][5][0];
            dram_output_p9[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][5][1];
            dram_output_p10[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][5][2];
            dram_output_p11[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][5][3];
            dram_output_p12[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][5][4];
            dram_output_p13[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][5][5];
            dram_output_p14[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][5][6];
            dram_output_p15[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][5][7];
            dram_output_p16[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][6][0];
            dram_output_p17[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][6][1];
            dram_output_p18[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][6][2];
            dram_output_p19[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][6][3];
            dram_output_p20[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][6][4];
            dram_output_p21[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][6][5];
            dram_output_p22[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][6][6];
            dram_output_p23[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][6][7];
            dram_output_p24[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][7][0];
            dram_output_p25[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][7][1];
            dram_output_p26[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][7][2];
            dram_output_p27[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][7][3];
            dram_output_p28[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][7][4];
            dram_output_p29[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][7][5];
            dram_output_p30[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][7][6];
            dram_output_p31[output_dram_offset * 8 + 1] = bram_output[bram_1][outregister_0][0][7][7];
            dram_output_p0[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][0][0];
            dram_output_p1[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][0][1];
            dram_output_p2[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][0][2];
            dram_output_p3[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][0][3];
            dram_output_p4[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][0][4];
            dram_output_p5[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][0][5];
            dram_output_p6[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][0][6];
            dram_output_p7[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][0][7];
            dram_output_p8[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][1][0];
            dram_output_p9[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][1][1];
            dram_output_p10[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][1][2];
            dram_output_p11[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][1][3];
            dram_output_p12[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][1][4];
            dram_output_p13[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][1][5];
            dram_output_p14[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][1][6];
            dram_output_p15[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][1][7];
            dram_output_p16[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][2][0];
            dram_output_p17[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][2][1];
            dram_output_p18[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][2][2];
            dram_output_p19[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][2][3];
            dram_output_p20[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][2][4];
            dram_output_p21[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][2][5];
            dram_output_p22[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][2][6];
            dram_output_p23[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][2][7];
            dram_output_p24[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][3][0];
            dram_output_p25[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][3][1];
            dram_output_p26[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][3][2];
            dram_output_p27[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][3][3];
            dram_output_p28[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][3][4];
            dram_output_p29[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][3][5];
            dram_output_p30[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][3][6];
            dram_output_p31[output_dram_offset * 8 + 2] = bram_output[bram_1][outregister_0][1][3][7];
            dram_output_p0[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][4][0];
            dram_output_p1[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][4][1];
            dram_output_p2[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][4][2];
            dram_output_p3[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][4][3];
            dram_output_p4[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][4][4];
            dram_output_p5[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][4][5];
            dram_output_p6[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][4][6];
            dram_output_p7[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][4][7];
            dram_output_p8[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][5][0];
            dram_output_p9[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][5][1];
            dram_output_p10[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][5][2];
            dram_output_p11[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][5][3];
            dram_output_p12[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][5][4];
            dram_output_p13[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][5][5];
            dram_output_p14[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][5][6];
            dram_output_p15[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][5][7];
            dram_output_p16[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][6][0];
            dram_output_p17[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][6][1];
            dram_output_p18[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][6][2];
            dram_output_p19[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][6][3];
            dram_output_p20[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][6][4];
            dram_output_p21[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][6][5];
            dram_output_p22[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][6][6];
            dram_output_p23[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][6][7];
            dram_output_p24[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][7][0];
            dram_output_p25[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][7][1];
            dram_output_p26[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][7][2];
            dram_output_p27[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][7][3];
            dram_output_p28[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][7][4];
            dram_output_p29[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][7][5];
            dram_output_p30[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][7][6];
            dram_output_p31[output_dram_offset * 8 + 3] = bram_output[bram_1][outregister_0][1][7][7];
            dram_output_p0[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][0][0];
            dram_output_p1[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][0][1];
            dram_output_p2[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][0][2];
            dram_output_p3[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][0][3];
            dram_output_p4[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][0][4];
            dram_output_p5[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][0][5];
            dram_output_p6[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][0][6];
            dram_output_p7[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][0][7];
            dram_output_p8[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][1][0];
            dram_output_p9[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][1][1];
            dram_output_p10[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][1][2];
            dram_output_p11[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][1][3];
            dram_output_p12[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][1][4];
            dram_output_p13[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][1][5];
            dram_output_p14[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][1][6];
            dram_output_p15[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][1][7];
            dram_output_p16[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][2][0];
            dram_output_p17[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][2][1];
            dram_output_p18[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][2][2];
            dram_output_p19[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][2][3];
            dram_output_p20[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][2][4];
            dram_output_p21[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][2][5];
            dram_output_p22[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][2][6];
            dram_output_p23[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][2][7];
            dram_output_p24[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][3][0];
            dram_output_p25[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][3][1];
            dram_output_p26[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][3][2];
            dram_output_p27[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][3][3];
            dram_output_p28[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][3][4];
            dram_output_p29[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][3][5];
            dram_output_p30[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][3][6];
            dram_output_p31[output_dram_offset * 8 + 4] = bram_output[bram_1][outregister_0][2][3][7];
            dram_output_p0[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][4][0];
            dram_output_p1[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][4][1];
            dram_output_p2[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][4][2];
            dram_output_p3[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][4][3];
            dram_output_p4[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][4][4];
            dram_output_p5[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][4][5];
            dram_output_p6[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][4][6];
            dram_output_p7[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][4][7];
            dram_output_p8[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][5][0];
            dram_output_p9[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][5][1];
            dram_output_p10[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][5][2];
            dram_output_p11[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][5][3];
            dram_output_p12[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][5][4];
            dram_output_p13[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][5][5];
            dram_output_p14[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][5][6];
            dram_output_p15[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][5][7];
            dram_output_p16[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][6][0];
            dram_output_p17[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][6][1];
            dram_output_p18[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][6][2];
            dram_output_p19[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][6][3];
            dram_output_p20[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][6][4];
            dram_output_p21[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][6][5];
            dram_output_p22[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][6][6];
            dram_output_p23[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][6][7];
            dram_output_p24[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][7][0];
            dram_output_p25[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][7][1];
            dram_output_p26[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][7][2];
            dram_output_p27[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][7][3];
            dram_output_p28[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][7][4];
            dram_output_p29[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][7][5];
            dram_output_p30[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][7][6];
            dram_output_p31[output_dram_offset * 8 + 5] = bram_output[bram_1][outregister_0][2][7][7];
            dram_output_p0[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][0][0];
            dram_output_p1[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][0][1];
            dram_output_p2[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][0][2];
            dram_output_p3[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][0][3];
            dram_output_p4[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][0][4];
            dram_output_p5[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][0][5];
            dram_output_p6[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][0][6];
            dram_output_p7[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][0][7];
            dram_output_p8[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][1][0];
            dram_output_p9[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][1][1];
            dram_output_p10[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][1][2];
            dram_output_p11[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][1][3];
            dram_output_p12[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][1][4];
            dram_output_p13[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][1][5];
            dram_output_p14[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][1][6];
            dram_output_p15[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][1][7];
            dram_output_p16[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][2][0];
            dram_output_p17[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][2][1];
            dram_output_p18[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][2][2];
            dram_output_p19[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][2][3];
            dram_output_p20[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][2][4];
            dram_output_p21[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][2][5];
            dram_output_p22[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][2][6];
            dram_output_p23[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][2][7];
            dram_output_p24[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][3][0];
            dram_output_p25[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][3][1];
            dram_output_p26[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][3][2];
            dram_output_p27[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][3][3];
            dram_output_p28[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][3][4];
            dram_output_p29[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][3][5];
            dram_output_p30[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][3][6];
            dram_output_p31[output_dram_offset * 8 + 6] = bram_output[bram_1][outregister_0][3][3][7];
            dram_output_p0[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][4][0];
            dram_output_p1[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][4][1];
            dram_output_p2[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][4][2];
            dram_output_p3[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][4][3];
            dram_output_p4[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][4][4];
            dram_output_p5[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][4][5];
            dram_output_p6[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][4][6];
            dram_output_p7[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][4][7];
            dram_output_p8[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][5][0];
            dram_output_p9[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][5][1];
            dram_output_p10[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][5][2];
            dram_output_p11[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][5][3];
            dram_output_p12[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][5][4];
            dram_output_p13[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][5][5];
            dram_output_p14[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][5][6];
            dram_output_p15[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][5][7];
            dram_output_p16[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][6][0];
            dram_output_p17[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][6][1];
            dram_output_p18[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][6][2];
            dram_output_p19[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][6][3];
            dram_output_p20[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][6][4];
            dram_output_p21[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][6][5];
            dram_output_p22[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][6][6];
            dram_output_p23[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][6][7];
            dram_output_p24[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][7][0];
            dram_output_p25[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][7][1];
            dram_output_p26[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][7][2];
            dram_output_p27[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][7][3];
            dram_output_p28[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][7][4];
            dram_output_p29[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][7][5];
            dram_output_p30[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][7][6];
            dram_output_p31[output_dram_offset * 8 + 7] = bram_output[bram_1][outregister_0][3][7][7];
          }
        }

      }  // dram_1
    }  // dram_0
}
