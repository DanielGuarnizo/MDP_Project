/* Weight-stationary systolic PE with partial-sum accumulation.
 *
 * WHY THIS SHAPE (see docs/BOTTLENECK_LOG.md #22, #25)
 * FactorFlow places a REDUCTION dim spatially across rows (SARows carries C:8),
 * so the 8 rows of a column each produce a partial product of the SAME output.
 * Those partials must be summed. The systolic way is to flow partial sums down
 * the column, accumulating at every hop -- the classic TPU arrangement:
 *
 *      w  load north->south, then held stationary
 *      a  flows west->east
 *      psum flows north->south:   psum_out = psum_in + a*w
 *      completed sums drain at the SOUTH edge
 *
 * Each PE therefore touches only its own registers and its 4 neighbours. That
 * locality is the whole point: our HLS broadcast design needed a global crossbar
 * (233,670 mux signals) and Vivado refused it at 86.85% vertical wire
 * utilisation. The structural mesh routes at 230 MHz with ZERO congested windows.
 *
 * NOTE on the weight chain: each PE consumes the FIRST weight it sees and
 * forwards the remainder, so one stream per column loads the whole column. That
 * costs `rows` cycles of fill and avoids a broadcast tree.
 */
#pragma HLS interface port=a_in     mode=fifo
#pragma HLS interface port=w_in     mode=fifo
#pragma HLS interface port=psum_in  mode=fifo
#pragma HLS interface port=a_out    mode=fifo
#pragma HLS interface port=w_out    mode=fifo
#pragma HLS interface port=psum_out mode=fifo

void pe(float *a_in, float *w_in, float *psum_in,
        float *a_out, float *w_out, float *psum_out,
        int n_w, int n)
{
  /* Phase 1: take our stationary weight, forward the rest down the column. */
  float w = w_in[0];
  for (int i = 1; i < n_w; ++i)
    w_out[i - 1] = w_in[i];

  /* Phase 2: stream activations; accumulate the column's partial sum. */
  for (int k = 0; k < n; ++k) {
    float a = a_in[k];
    float p = psum_in[k];
    psum_out[k] = p + a * w;   /* reduction hop */
    a_out[k]    = a;           /* forward east  */
  }
}
