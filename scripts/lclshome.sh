#!/usr/bin/env bash
# Launch the newest lclshome PyDM screen (S3DF AFS mirror) instead of the stale PCDS checkout.
unset PYTHONPATH   # don't leak hutch-python's dev paths into pydm
# conda first: dev_conda clears TOOLS, which edmPath_lclsHome.sh sets
source /cds/group/pcds/pyps/conda/dev_conda
SETUP_SITE_TOP=${SETUP_SITE_TOP:-/cds/group/pcds/setup}
source $SETUP_SITE_TOP/edmPath_lclsHome.sh
LCLS_TOOLS=/cds/group/pcds/package/epics/lcls/tools
LCLSHOME=/sdf/group/ad/transition/afs/slac/g/lcls/vol3/tools/pydm/display/lcls/lclshome
PYDM_DISPLAYS_PATH=$LCLS_TOOLS/pydm/display/:$PYDM_DISPLAYS_PATH PYDM_DEFAULT_PROTOCOL=ca \
  pydm --stylesheet $LCLS_TOOLS/pydm/stylesheet/default.qss $LCLSHOME/lclshome.py "$@"
