import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PKG, 'nodes'))
sys.path.insert(0, HERE)
sys.path.insert(0, PKG)

# P1's hutch-python package (branch 1020947-seeded-xas) for the estimator parity test and the sample files.
MFX_CLONE = os.environ.get('MFX_CLONE', '/sdf/home/l/lbgee/seeded_2026/build/mfx')
SAMPLES = os.environ.get('AMI_SAMPLES', '/sdf/home/l/lbgee/seeded_2026/build/samples/ami')
if os.path.isdir(MFX_CLONE):
    sys.path.insert(0, MFX_CLONE)
