#!/bin/bash
# ARP END_OF_RUN executable for mfx102094727 seeded XAS (P4).
# ARP sets EXPERIMENT and RUN_NUM; the eLog "parameters" string is passed as arguments.
#
#   run_job.sh [--post] [--no-producer] [--local] [--cores N] [--queue Q] [--time HH:MM:SS]
#              [--points-root DIR] [--out-root DIR] [--smd FILE] [--n-boot N]
#
# Without --local (and outside a SLURM job) the script submits itself with `sbatch --wait`
# (the ARP job stays alive until the analysis is done, as smalldata_tools' submit_smd.sh does).
# Inside the job: the P2 producer (seeded_smd.py, MPI) unless --no-producer, then the P4 driver
# seeded_xas_job.py. --post is the ONLY switch that posts to the eLog; default is a dry run.
set -u
# sbatch runs a spooled copy of this script: the real location comes from SEEDED_XAS_ARP_DIR
HERE="${SEEDED_XAS_ARP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
export SEEDED_XAS_ARP_DIR="$HERE"
OFFLINE="$(dirname "$HERE")"
EXP="${EXPERIMENT:-mfx102094727}"
RUN="${RUN_NUM:-}"
CORES=64
QUEUE=milano
TLIM=00:25:00
LOCAL=0
PRODUCER=1
DRIVER_ARGS=()
ALL_ARGS=("$@")
while [ $# -gt 0 ]; do
    case "$1" in
        --local) LOCAL=1 ;;
        --no-producer) PRODUCER=0 ;;
        --cores) CORES="$2"; shift ;;
        --queue) QUEUE="$2"; shift ;;
        --time) TLIM="$2"; shift ;;
        --run) RUN="$2"; shift ;;
        --exp) EXP="$2"; shift ;;
        --post) DRIVER_ARGS+=("--post") ;;
        --points-root|--out-root|--smd|--n-boot|--calib) DRIVER_ARGS+=("$1" "$2"); shift ;;
        *) echo "run_job.sh: unknown argument $1" >&2; exit 2 ;;
    esac
    shift
done
if [ -z "$RUN" ]; then echo "run_job.sh: RUN_NUM not set (use --run N)" >&2; exit 2; fi

if [ "$LOCAL" = 0 ] && [ -z "${SLURM_JOB_ID:-}" ]; then
    LOG=/sdf/data/lcls/ds/mfx/$EXP/scratch/seeded_xas_arp
    mkdir -p "$LOG"
    exec sbatch --wait --account="lcls:$EXP" --partition="$QUEUE" --nodes=1 --ntasks="$CORES" \
        --time="$TLIM" --job-name="sxas_r$RUN" --output="$LOG/run$(printf %04d "$RUN")_%j.out" \
        --export=ALL,EXPERIMENT="$EXP",RUN_NUM="$RUN",SEEDED_XAS_ARP_DIR="$HERE" "$HERE/run_job.sh" --local ${ALL_ARGS[@]+"${ALL_ARGS[@]}"}
fi

source /sdf/group/lcls/ds/ana/sw/conda2/manage/bin/psconda.sh >/dev/null 2>&1 || true
export PYTHONPATH="$OFFLINE${PYTHONPATH:+:$PYTHONPATH}"
T0=$(date +%s)
if [ "$PRODUCER" = 1 ]; then
    export PS_SRV_NODES=${PS_SRV_NODES:-2}
    mpirun -n "$CORES" python "$OFFLINE/smalldata/seeded_smd.py" --exp "$EXP" --run "$RUN" \
        || echo "FAIL producer exit $? (driver still runs; PA0 will report missing fields)"
fi
T1=$(date +%s)
echo "producer wall: $((T1 - T0)) s"
python "$HERE/seeded_xas_job.py" --exp "$EXP" --run "$RUN" ${DRIVER_ARGS[@]+"${DRIVER_ARGS[@]}"}
RC=$?
echo "driver wall: $(( $(date +%s) - T1 )) s, total $(( $(date +%s) - T0 )) s"
exit $RC
