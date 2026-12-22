"""Targets: the hardware generators of the design flow, described for FactorFlow.

Each module here is a FactorFlow TARGET (FactorFlow/targets.py): a family of
architectures over a parameter space, with what every point costs on a board.
FactorFlow enumerates the space, maps every point that can be built and fits
the board, ranks them by time or by efficiency (MAC/s per fraction of the
device) and writes the full specification of the chosen accelerator
(ff_arch.json) and the choice the family's generator (stage 2) reads
(ff_choice.json). Every number in a target is data with its provenance.

    python FactorFlow/main_cli.py --target src/design_flow/targets/rowsplit.py \\
        --layer 128,128,28,28,3,3 --precision fp32 --board alveo-u55c \\
        --objective efficiency --out DIR
"""
