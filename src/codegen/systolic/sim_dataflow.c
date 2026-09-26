/* Functional model of the systolic conv dataflow.
 *
 * Purpose: the RTL mesh ROUTES (226.6 MHz, 0 congested windows) but nothing has
 * ever verified that the DATAFLOW computes a correct convolution. This models
 * the exact mesh semantics -- weight-stationary PEs, activations west->east,
 * partial sums north->south accumulating -- and checks the result against a
 * straightforward golden conv.
 *
 * Mesh semantics being modelled (must match src/codegen/systolic/mesh.py):
 *   PE(r,c) holds a stationary weight w[r][c]
 *   psum_out = psum_in + a_in * w        (psum flows south, accumulating)
 *   a_out    = a_in                      (activation flows east)
 *   column c drains a completed sum at the south edge
 *
 * Mapping (FF, 256-PE routable): rows carry the C reduction, columns carry M.
 */
#include <stdio.h>
#include <stdlib.h>
#include <math.h>

#define ROWS 16      /* SARows: C:8 x M:2 -> reduction across rows */
#define COLS 16      /* SACols: Q:2 x M:8 -> outputs across columns */

/* Small conv so the model runs fast; the DATAFLOW is what is under test. */
#define M 16
#define P 4
#define Q 4
#define C 16
#define R 3
#define S 3
#define H (P + R - 1)
#define W_ (Q + S - 1)

static float in[C][H][W_], wt[M][C][R][S], gold[M][P][Q], got[M][P][Q];

/* One pass of the mesh: rows reduce over a C-slice, columns produce M outputs.
 * Returns the column's drained partial sum, exactly as the south edge would. */
static void mesh_pass(const float a_col[ROWS], const float w_col[ROWS][COLS],
                      float out[COLS])
{
    /* Each column c: psum starts at 0 at the north edge and accumulates down. */
    for (int c = 0; c < COLS; ++c) {
        float psum = 0.0f;                    /* injected at psum_north */
        for (int r = 0; r < ROWS; ++r) {
            float a = a_col[r];               /* activation entering row r */
            psum = psum + a * w_col[r][c];    /* PE(r,c): the reduction hop */
        }
        out[c] = psum;                        /* drained at psum_south */
    }
}

int main(void)
{
    srand(1);
    for (int c = 0; c < C; ++c) for (int h = 0; h < H; ++h) for (int w = 0; w < W_; ++w)
        in[c][h][w] = (float)(rand() % 17) / 4.0f;
    for (int m = 0; m < M; ++m) for (int c = 0; c < C; ++c)
        for (int r = 0; r < R; ++r) for (int s = 0; s < S; ++s)
            wt[m][c][r][s] = (float)(rand() % 13) / 4.0f;

    /* golden */
    for (int m = 0; m < M; ++m) for (int p = 0; p < P; ++p) for (int q = 0; q < Q; ++q) {
        float acc = 0.0f;
        for (int c = 0; c < C; ++c) for (int r = 0; r < R; ++r) for (int s = 0; s < S; ++s)
            acc += in[c][p + r][q + s] * wt[m][c][r][s];
        gold[m][p][q] = acc;
    }

    /* systolic: for each output pixel (p,q) and each M-group of COLS outputs,
     * walk the (C,R,S) reduction in ROWS-sized chunks through the mesh. */
    for (int m0 = 0; m0 < M; m0 += COLS) {
        for (int p = 0; p < P; ++p) for (int q = 0; q < Q; ++q) {
            float acc[COLS]; for (int c = 0; c < COLS; ++c) acc[c] = 0.0f;
            /* flatten the reduction (c,r,s) and feed it ROWS at a time */
            int total = C * R * S;
            for (int base = 0; base < total; base += ROWS) {
                float a_col[ROWS]; float w_col[ROWS][COLS]; float out[COLS];
                for (int r_ = 0; r_ < ROWS; ++r_) {
                    int idx = base + r_;
                    if (idx < total) {
                        int s  =  idx % S;
                        int r  = (idx / S) % R;
                        int cc =  idx / (S * R);
                        a_col[r_] = in[cc][p + r][q + s];
                        for (int c2 = 0; c2 < COLS; ++c2)
                            w_col[r_][c2] = (m0 + c2 < M) ? wt[m0 + c2][cc][r][s] : 0.0f;
                    } else {
                        a_col[r_] = 0.0f;
                        for (int c2 = 0; c2 < COLS; ++c2) w_col[r_][c2] = 0.0f;
                    }
                }
                mesh_pass(a_col, w_col, out);
                for (int c2 = 0; c2 < COLS; ++c2) acc[c2] += out[c2];   /* psum chain across passes */
            }
            for (int c2 = 0; c2 < COLS && m0 + c2 < M; ++c2) got[m0 + c2][p][q] = acc[c2];
        }
    }

    int bad = 0; double worst = 0;
    for (int m = 0; m < M; ++m) for (int p = 0; p < P; ++p) for (int q = 0; q < Q; ++q) {
        double d = fabs(gold[m][p][q] - got[m][p][q]);
        double tol = 1e-3 * (fabs(gold[m][p][q]) + 1.0);
        if (d > tol) { if (bad < 5) printf("  MISMATCH m=%d p=%d q=%d gold=%.4f got=%.4f\n", m,p,q,gold[m][p][q],got[m][p][q]); bad++; }
        if (d > worst) worst = d;
    }
    printf("  outputs=%d mismatches=%d worst_abs_err=%.6g\n", M*P*Q, bad, worst);
    printf(bad ? "  DATAFLOW FAIL\n" : "  DATAFLOW PASS — systolic result matches golden conv\n");
    return bad != 0;
}
