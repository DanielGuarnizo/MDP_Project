/* End-to-end functional model: feeder -> distributors -> mesh -> collector -> drain.
 *
 * WHY THIS EXISTS
 *   The mesh was verified standalone (128/128 exact in xsim) driven by a
 *   testbench that fed it correctly by construction. The feeder was only ever
 *   checked for "does Bambu emit m_axi and fifo in one module". The SEAM between
 *   them was never tested, and that is exactly where the bugs were:
 *     - the feeder re-emitted weights every step, but the PE consumes n_w once;
 *     - psum was seeded to zero every chunk and the drain OVERWROTE the same
 *       address, so the reduction over C*R*S never actually summed.
 *   This model reproduces the exact ordering the round-robin distributors and
 *   collector impose, so an index or ordering error fails here in a second
 *   rather than after a five-hour build.
 *
 * DATAFLOW (the corrected one)
 *   reduction j = ((c_in*Rk) + r_k)*Sk + s_k,  j = ch*ROWS + row
 *   output channel m = mb*COLS + col
 *   position k -> (p,q) = (k/Q, k%Q)
 *   one PASS = load ROWS weights per column, then stream n_pos positions
 *   passes = (C*Rk*Sk / ROWS) * (M / COLS)
 *   partial sums accumulate ACROSS chunks, in the drain, not in HBM.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifndef ROWS
#define ROWS 16
#endif
#ifndef COLS
#define COLS 16
#endif

/* Small conv: the DATAFLOW is under test, not the size. Dims are chosen so the
 * reduction and channel counts divide the mesh exactly, as they do for ex12
 * (C*R*S = 576 = 36*16, M = 64 = 4*16). */
#ifndef M
#define M   32
#endif
#ifndef Cc
#define Cc  16          /* C*Rk*Sk = 144 = 9*16, divides ROWS as ex12's 576 = 36*16 does */
#endif
#define Rk  3
#define Sk  3
#ifndef P
#define P   6
#endif
#ifndef Q
#define Q   6
#endif
#define H   (P + Rk - 1)
#define W_  (Q + Sk - 1)

#define NRED   (Cc * Rk * Sk)        /* 72 */
#define NCHUNK (NRED / ROWS)         /* must divide: 72/16 is NOT integral ->  */
#define NPOS   (P * Q)
#define NMB    (M / COLS)

static float in[Cc][H][W_], wt[M][Cc][Rk][Sk];
static float gold[M][P][Q], got[M][P][Q];

int main(void)
{
    if (NRED % ROWS) {
        printf("SKIP: reduction %d not a multiple of ROWS %d\n", NRED, ROWS);
        return 2;
    }
    srand(11);
    for (int c = 0; c < Cc; ++c) for (int h = 0; h < H; ++h) for (int w = 0; w < W_; ++w)
        in[c][h][w] = (float)(1 + rand() % 16) / 4.0f;
    for (int m = 0; m < M; ++m) for (int c = 0; c < Cc; ++c)
        for (int r = 0; r < Rk; ++r) for (int s = 0; s < Sk; ++s)
            wt[m][c][r][s] = (float)(1 + rand() % 12) / 4.0f;

    for (int m = 0; m < M; ++m) for (int p = 0; p < P; ++p) for (int q = 0; q < Q; ++q) {
        float acc = 0.0f;
        for (int c = 0; c < Cc; ++c) for (int r = 0; r < Rk; ++r) for (int s = 0; s < Sk; ++s)
            acc += in[c][p + r][q + s] * wt[m][c][r][s];
        gold[m][p][q] = acc;
    }

    /* Drain's accumulator: NPOS positions x COLS channels, reused per M-block. */
    static float dacc[NPOS][COLS];

    for (int mb = 0; mb < NMB; ++mb) {
        memset(dacc, 0, sizeof dacc);
        for (int ch = 0; ch < NCHUNK; ++ch) {
            /* ---- feeder: weights, emitted r-major so the round-robin lands
             * w(r,c) in column c, arriving in r order (PE(r,c) keeps the r-th) */
            float wcol[ROWS][COLS];
            for (int r = 0; r < ROWS; ++r) {
                int j = ch * ROWS + r;
                int s = j % Sk, rk = (j / Sk) % Rk, c_in = j / (Sk * Rk);
                for (int c = 0; c < COLS; ++c)
                    wcol[r][c] = wt[mb * COLS + c][c_in][rk][s];
            }
            /* ---- feeder: activations, k-major then row, so the round-robin
             * lands a(r,k) in row r ---- */
            for (int k = 0; k < NPOS; ++k) {
                int p = k / Q, q = k % Q;
                float a[ROWS];
                for (int r = 0; r < ROWS; ++r) {
                    int j = ch * ROWS + r;
                    int s = j % Sk, rk = (j / Sk) % Rk, c_in = j / (Sk * Rk);
                    a[r] = in[c_in][p + rk][q + s];
                }
                /* ---- mesh: psum enters north at 0 and accumulates south ---- */
                for (int c = 0; c < COLS; ++c) {
                    float psum = 0.0f;
                    for (int r = 0; r < ROWS; ++r) psum += a[r] * wcol[r][c];
                    /* ---- drain: accumulate ACROSS chunks (the bug that was) */
                    dacc[k][c] += psum;
                }
            }
        }
        for (int k = 0; k < NPOS; ++k)
            for (int c = 0; c < COLS; ++c)
                got[mb * COLS + c][k / Q][k % Q] = dacc[k][c];
    }

    int bad = 0; float worst = 0.0f;
    for (int m = 0; m < M; ++m) for (int p = 0; p < P; ++p) for (int q = 0; q < Q; ++q) {
        float d = got[m][p][q] - gold[m][p][q];
        if (d < 0) d = -d;
        if (d > worst) worst = d;
        if (d > 1e-3f) ++bad;
    }
    printf("passes=%d n_pos=%d outputs=%d mismatches=%d worst_abs_err=%g\n",
           NCHUNK * NMB, NPOS, M * P * Q, bad, worst);
    printf(bad ? "E2E FAIL\n" : "E2E PASS - feeder ordering + mesh + drain accumulation match golden conv\n");
    return bad != 0;
}
