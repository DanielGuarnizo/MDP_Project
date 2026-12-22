"""FactorFlow's input, written by stage 1 of the design flow: an architecture space.

Every candidate is one array configuration of the 'dataflow-bambu' generator for
this workload. FactorFlow drops those whose `resources` exceed `resource_budget`,
maps the others and keeps the best; on a tie the earlier candidate wins, so the
order below is stage 1's preference (measured costs first, then fewer LUTs,
then fewer BRAM tiles).

Rerun by hand, from the FactorFlow directory of the MDP repository:
    python main_cli.py <this folder>/arch_space.py <this folder>/comp.py --threads 1 --objective latency
"""
import os
import sys

# The hardware description lives in the MDP repository's src/, next to FactorFlow.
import arch as _factorflow
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(_factorflow.__file__))), "src"))
del _factorflow

from design_flow.boards import get_board
from design_flow.templates import TEMPLATES, Config

board = get_board('alveo-u55c')
template = TEMPLATES['dataflow-bambu']
workload = {'M': 64, 'C': 64, 'P': 56, 'Q': 56, 'R': 3, 'S': 3}

CANDIDATES = [
    {'rows': 16, 'cols': 32, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 32, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 32, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 32, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 32, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 32, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 32, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 32, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 32, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 32, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 32, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 32, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 32, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 32, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 32, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 1, 'line': 1, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 1, 'line': 8, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 1, 'line': 1, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 2, 'line': 1, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 2, 'line': 8, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 1, 'line': 16, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 1, 'line': 8, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 2, 'line': 16, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 1, 'line': 1, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 2, 'line': 1, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 4, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 4, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 2, 'line': 8, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 1, 'line': 16, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 4, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 1, 'line': 8, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 2, 'line': 16, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 1, 'line': 1, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 2, 'line': 1, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 4, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 8, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 8, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 4, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 8, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 2, 'line': 8, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 1, 'line': 16, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 4, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 1, 'line': 8, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 2, 'line': 16, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 1, 'line': 1, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 2, 'line': 1, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 4, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 8, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 16, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 16, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 8, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 16, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 4, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 8, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 2, 'line': 8, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 1, 'line': 16, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 4, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 1, 'line': 8, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 2, 'line': 16, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 2, 'line': 1, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 4, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 8, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 16, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 16, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 8, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 16, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 4, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 8, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 2, 'line': 8, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 1, 'line': 16, 'masters': 8, 'stages': 1, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 4, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 2, 'line': 16, 'masters': 8, 'stages': 2, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 4, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 8, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 16, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 64, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 64, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 1, 'cols': 64, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 16, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 8, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 16, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 4, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 8, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 4, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 8, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 16, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 64, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 64, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 2, 'cols': 64, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 16, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 8, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 16, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 8, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 16, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 64, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 64, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 4, 'cols': 64, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 16, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 16, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 64, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 64, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 8, 'cols': 64, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 64, 'line': 1, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 64, 'line': 8, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'},
    {'rows': 16, 'cols': 64, 'line': 16, 'masters': 8, 'stages': 4, 'wpack': 16, 'owpack': 16, 'positions_per_beat': 1, 'precision': 'fp32'}
]

arch_space = [template.candidate(Config(**c), workload, board) for c in CANDIDATES]
resource_budget = template.budget(board)
