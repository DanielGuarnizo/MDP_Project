/* Vectors for the composed-top RTL testbench (feeder + mesh + drain over AXI).
 *
 * Dims are small but must keep the structural properties of ex12: the reduction
 * C*Rk*Sk must be a multiple of ROWS and M a multiple of COLS, because that is
 * what makes a pass exactly one weight-load plus n_pos positions.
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
#ifndef M
#define M   16
#endif
#ifndef Cc
#define Cc  16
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
#define NRED   (Cc * Rk * Sk)
#define NCHUNK (NRED / ROWS)
#define NPOS   (P * Q)
#define NMB    (M / COLS)

static float in[Cc][H][W_], wt[M][Cc][Rk][Sk], gold[M][P][Q];
static unsigned bits(float f){ unsigned u; memcpy(&u,&f,4); return u; }

static void dump(const char *n, const float *v, int c){
    FILE *f = fopen(n, "w");
    for (int i = 0; i < c; ++i) fprintf(f, "%08x\n", bits(v[i]));
    fclose(f);
}

int main(void){
    srand(23);
    for (int c=0;c<Cc;++c) for(int h=0;h<H;++h) for(int w=0;w<W_;++w)
        in[c][h][w] = (float)(1 + rand()%16)/4.0f;
    for (int m=0;m<M;++m) for(int c=0;c<Cc;++c) for(int r=0;r<Rk;++r) for(int s=0;s<Sk;++s)
        wt[m][c][r][s] = (float)(1 + rand()%12)/4.0f;
    for (int m=0;m<M;++m) for(int p=0;p<P;++p) for(int q=0;q<Q;++q){
        float a=0.0f;
        for (int c=0;c<Cc;++c) for(int r=0;r<Rk;++r) for(int s=0;s<Sk;++s)
            a += in[c][p+r][q+s]*wt[m][c][r][s];
        gold[m][p][q]=a;
    }
    dump("vec/dram_in.hex",(float*)in,   Cc*H*W_);
    dump("vec/dram_w.hex", (float*)wt,   M*Cc*Rk*Sk);
    dump("vec/golden.hex", (float*)gold, M*P*Q);
    /* Parameters the testbench must drive, printed so they cannot drift. */
    FILE *f = fopen("vec/params.txt","w");
    fprintf(f,"H %d\nW %d\nCc %d\nRk %d\nSk %d\nP %d\nQ %d\n"
              "n_mb %d\nn_chunk %d\nn_pos %d\nn_w %d\nn %d\nn_pass %d\n"
              "in_words %d\nw_words %d\nout_words %d\n",
            H,W_,Cc,Rk,Sk,P,Q,NMB,NCHUNK,NPOS,ROWS,NPOS,NCHUNK*NMB,
            Cc*H*W_, M*Cc*Rk*Sk, M*P*Q);
    fclose(f);
    printf("vectors: passes=%d n_pos=%d out_words=%d\n", NCHUNK*NMB, NPOS, M*P*Q);
    return 0;
}
