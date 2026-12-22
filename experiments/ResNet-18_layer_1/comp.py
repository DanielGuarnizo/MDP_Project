"""The workload, as FactorFlow's computation file (written by stage 1)."""
from computations import Shape, conv_coupling_with_stride_and_batches

coupling = conv_coupling_with_stride_and_batches
comp = Shape(**{'M': 64, 'C': 64, 'P': 56, 'Q': 56, 'R': 3, 'S': 3, 'N': 1, 'Pstride': 1, 'Qstride': 1, 'Rdilation': 1, 'Sdilation': 1})
