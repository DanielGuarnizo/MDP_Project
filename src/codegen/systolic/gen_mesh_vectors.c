/* Emit stimulus and expected results for the RTL mesh testbench.
 *
 * sim_dataflow.c proved the DATAFLOW is a correct convolution. It said nothing
 * about the Verilog: systolic_mesh.v is verified only structurally, by the fact
 * that it routes. This closes that gap by producing vectors the testbench can
 * drive into the real RTL and compare against.
 *
 * One mesh pass of N steps computes, for every column c and step k:
 *     out[c][k] = sum over rows r of  a[r][k] * w[r][c]
 * which is exactly what PE(r,c) implements -- a flows east unchanged, psum
 * flows south accumulating, the weight stays put.
 *
 * Files are $readmemh-friendly: one 32-bit IEEE-754 word per line.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Overridable so the testbench can shrink to a 1x1 or 2x2 mesh: when the full
 * 16x16 disagrees with the model, the smallest mesh that still disagrees is the
 * one that says which hop is wrong. */
#ifndef ROWS
#define ROWS 16
#endif
#ifndef COLS
#define COLS 16
#endif
#ifndef NSTEP
#define NSTEP 8          /* activations per row per pass; keep the sim short */
#endif

static float a[ROWS][NSTEP], w[ROWS][COLS], expect[COLS][NSTEP];

static unsigned bits(float f) { unsigned u; memcpy(&u, &f, 4); return u; }

static void dump(const char *name, const float *v, int n)
{
    FILE *f = fopen(name, "w");
    if (!f) { perror(name); exit(1); }
    for (int i = 0; i < n; ++i) fprintf(f, "%08x\n", bits(v[i]));
    fclose(f);
}

int main(void)
{
    char name[64];
    srand(7);
    /* Small exact-in-float values: any mismatch is then a real dataflow bug,
     * not rounding. Same reasoning as sim_dataflow.c. */
    for (int r = 0; r < ROWS; ++r) {
        /* NEVER zero. A 1x1 mesh once drew w = 0, every expected value was 0,
         * and the testbench "passed" while proving nothing. Non-zero operands
         * make a pass mean something. Still quarter-integers, so exact. */
        for (int k = 0; k < NSTEP; ++k) a[r][k] = (float)(1 + rand() % 16) / 4.0f;
        for (int c = 0; c < COLS; ++c)  w[r][c] = (float)(1 + rand() % 12) / 4.0f;
    }
    for (int c = 0; c < COLS; ++c)
        for (int k = 0; k < NSTEP; ++k) {
            float s = 0.0f;
            for (int r = 0; r < ROWS; ++r) s += a[r][k] * w[r][c];
            expect[c][k] = s;
        }

    for (int r = 0; r < ROWS; ++r) {
        sprintf(name, "vec/a_west_%d.hex", r);  dump(name, a[r], NSTEP);
    }
    /* Column c's north edge receives the whole weight column, top row first:
     * PE(0,c) keeps w[0][c] and forwards the rest south. */
    for (int c = 0; c < COLS; ++c) {
        float col[ROWS], zero[NSTEP];
        for (int r = 0; r < ROWS; ++r) col[r] = w[r][c];
        for (int k = 0; k < NSTEP; ++k) zero[k] = 0.0f;
        sprintf(name, "vec/w_north_%d.hex",  c); dump(name, col,  ROWS);
        sprintf(name, "vec/ps_north_%d.hex", c); dump(name, zero, NSTEP);
        sprintf(name, "vec/expect_%d.hex",   c); dump(name, expect[c], NSTEP);
    }
    printf("vectors: ROWS=%d COLS=%d NSTEP=%d\n", ROWS, COLS, NSTEP);
    return 0;
}
