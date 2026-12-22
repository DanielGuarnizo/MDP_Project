#!/usr/bin/env python3
"""The word counts of the position flow (grp_ctrl = flow): one place for every generator, stage 2 and FactorFlow.

A flow kernel moves one word per position PAIR on every link of the array, N/2 pairs a pass of N positions, and no
stage ever waits for a block or a pass to end. The stages' pipelines are filled and emptied by extra words:

  the grp   runs NP dummy pairs (NP = N/2: they bring the first pass's weights), the NPASS x NP real ones, and
            flush() more; its outputs lag 3 pairs (the tree's 2 and the output registers)
  the drain skips lead() words of each input, takes the real ones and words_after() more, which bring its last
            output beat to the bottom of the shift register and empty its pipeline; it reads one word ahead
  the afeed sends a dummy pass, the stream, and tail_words() words more (their data are never used)
  the wpace sends the weights (cols a pass), then NP + tail_words() zero words, the last one the grp's end mark
"""


MAX_PAIRS = 64          # pairs a pass: the drain's accumulator is a delay line of that many 64-bit words


def tree_depth(n: int) -> int:
    """Levels of the balanced pairwise tree over n inputs (at least 1: the drain's carried read stage)."""
    return max(1, (n - 1).bit_length())


def lead(npos: int) -> int:
    """Words of each grp output before the first real one (gen_drain --skip)."""
    return npos // 2 + 3


def words_after(npos: int, nin: int) -> int:
    """Words the drain takes after the last real one (npos positions a pass, nin inputs)."""
    np_ = npos // 2
    return -(-np_ // 8) * 8 - np_ + tree_depth(nin) + 1


def flush(npos: int, nin: int, npass: int) -> int:
    """Pairs the grp runs after its last real output (gen_grp --flush): words_after(), the one read ahead, and one
    more when the afeed's word count would be odd (it sends two words an iteration)."""
    n = words_after(npos, nin) + 1
    return n + ((npass + 1) * (npos // 2) + 4 + n) % 2


def tail_words(npos: int, nin: int, npass: int) -> int:
    """Words after the npass passes (gen_afeed --tail / 2, gen_small --wpace-tail): the grp pipeline's 3 pairs, the
    word read ahead and flush()."""
    return 4 + flush(npos, nin, npass)
