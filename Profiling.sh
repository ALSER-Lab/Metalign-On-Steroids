#!/bin/bash
set -e

# --- DYNAMIC CONFIGURATION ---
BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export ENV_DIR="${BASE_DIR}/Metalign_Env"
export REPO_DIR="${BASE_DIR}/Metalign"
export FINAL_DATA_DIR="${REPO_DIR}/data"
INPUT_DIR_BASE="${BASE_DIR}/input"
# Use the full Slurm allocation (falls back to nproc, then 16) instead of a hardcoded 16.
# metalign.py passes this to KMC and minimap2 -- which were previously capped at 16 cores
# even on a 64-core node, leaving profiling running at quarter capacity.
export NUM_THREADS=${SLURM_CPUS_PER_TASK:-$(nproc 2>/dev/null || echo 16)}

mkdir -p "$INPUT_DIR_BASE"

# --- RUN IDENTIFICATION & LOGGING SETUP ---
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
mkdir -p "${BASE_DIR}/output"
NEXT_NUM=$(ls "${BASE_DIR}/output" 2>/dev/null | grep -E "^Profiling_" | wc -l || true)
NEXT_NUM=$((NEXT_NUM + 1))
RUN_NAME="Profiling_${NEXT_NUM}_${TIMESTAMP}"

LOG_DIR="${BASE_DIR}/logs"
mkdir -p "$LOG_DIR"
LOG_FILE="${LOG_DIR}/${RUN_NAME}.log"

# Redirects ALL stdout and stderr to the log file AND the console
exec > >(tee -i "$LOG_FILE") 2>&1

echo "=========================================="
echo " STAGE 3: Metalign Profiling"
echo " Run ID: ${RUN_NAME}"
echo " Log File: ${LOG_FILE}"
echo "=========================================="

# --- DYNAMIC HPC MODULE LOADER ---
load_hpc_module() {
    local tool_name=$1
    shift
    local module_list=("$@")
    local loaded=false
    for mod in "${module_list[@]}"; do
        if module load "$mod" 2>/dev/null; then
            echo " -> Successfully loaded $tool_name module: $mod"
            loaded=true
            break
        fi
    done
    if [ "$loaded" = false ]; then
        echo " -> WARNING: No module found for $tool_name. Assuming it is already in your PATH."
    fi
}

echo "[1/4] Initializing HPC Environment..."
load_hpc_module "Conda" miniconda3 anaconda3 miniconda anaconda miniconda/3

echo "[2/4] Activating Conda Environment..."
CONDA_PROFILE="$(conda info --base)/etc/profile.d/conda.sh"
if [ -f "$CONDA_PROFILE" ]; then
    source "$CONDA_PROFILE"
else
    echo " -> ERROR: Could not find conda.sh"
    exit 1
fi
conda activate "$ENV_DIR"

export PATH="${ENV_DIR}/bin:$PATH"
export PYTHONPATH="${ENV_DIR}/lib/python3.8/site-packages/CMash:${ENV_DIR}/lib/python3.8/site-packages:${REPO_DIR}:$PYTHONPATH"

echo "[3/4] Scanning ${INPUT_DIR_BASE} for files..."
# Find the first loose sequence file in the base input directory
ORIGINAL_INPUT=$(find "$INPUT_DIR_BASE" -maxdepth 1 -type f \( -name "*.fa" -o -name "*.fq" -o -name "*.fastq" -o -name "*.fq.gz" -o -name "*.fastq.gz" \) | head -n 1)

# Find if a corresponding Gold Standard profile exists
GOLD_PROFILE=$(find "$INPUT_DIR_BASE" -maxdepth 1 -type f -name "*.profile" | head -n 1)

if [ -z "$ORIGINAL_INPUT" ]; then
    echo " -> ERROR: No valid input file (.fa, .fq, .fastq) found in ${INPUT_DIR_BASE}."
    echo " -> Please place your sequence file directly in the 'input' folder and try again."
    exit 1
fi

echo " -> Found sequence file: $(basename "$ORIGINAL_INPUT")"

# --- DIRECTORY SETUP ---
INPUT_DIR="${INPUT_DIR_BASE}/${RUN_NAME}"
OUTPUT_DIR="${BASE_DIR}/output/${RUN_NAME}"
TEMP_DIR="${BASE_DIR}/temp/${RUN_NAME}"

mkdir -p "$INPUT_DIR" "$OUTPUT_DIR" "$TEMP_DIR"

# Isolate sequence file to keep the hot folder clean
mv "$ORIGINAL_INPUT" "${INPUT_DIR}/"
TARGET_INPUT="${INPUT_DIR}/$(basename "$ORIGINAL_INPUT")"

# Isolate Gold Standard profile (if it exists)
TARGET_PROFILE=""
if [ -n "$GOLD_PROFILE" ]; then
    mv "$GOLD_PROFILE" "${INPUT_DIR}/"
    TARGET_PROFILE="${INPUT_DIR}/$(basename "$GOLD_PROFILE")"
    echo " -> Found Gold Standard profile: $(basename "$TARGET_PROFILE")"
fi

echo "[4/4] Executing Metalign Profiling for ${RUN_NAME} on ${NUM_THREADS} cores..."
# Navigating specifically to the scripts directory
cd "${REPO_DIR}/scripts"

RAW_OUTPUT="${OUTPUT_DIR}/results.tsv"

# --- Metrics instrumentation (mirrors Retrain_On_Custom_Data.sh) ---
# /usr/bin/time -v captures whole-run peak RSS + CPU% + wall clock for the profiling process
# tree; a timestamped trace is written alongside. Per-step wall times are already printed by
# select_db/map_and_profile ("[select_db] …", "[map_and_profile] …") and minimap2 reports its
# own Peak RSS/CPU, so no per-stage awk is needed here. GNU 'time -v' is probed (BSD/busybox
# time has no -v); timestamping prefers bash printf %(...)T, falling back to date(1).
PROFILING_METRICS="${LOG_DIR}/${RUN_NAME}_profiling_metrics.txt"
PROFILING_TRACE="${LOG_DIR}/${RUN_NAME}_profiling_trace.tsv"
: > "$PROFILING_TRACE"
echo " -> Peak RSS / wall clock -> ${PROFILING_METRICS}"
echo " -> Timestamped stage trace -> ${PROFILING_TRACE}"

TIME_CMD=()
if /usr/bin/time -v true >/dev/null 2>&1; then
    TIME_CMD=(/usr/bin/time -v -o "$PROFILING_METRICS")
else
    echo " -> WARNING: GNU 'time -v' unavailable; peak RSS will not be recorded. Wall timing unaffected."
fi

if printf -v _probe '%(%s)T' -1 2>/dev/null; then TS_FAST=1; else TS_FAST=0; fi

PROFILING_START=$(date +%s)
set +e
"${TIME_CMD[@]}" python metalign.py --temp_dir "$TEMP_DIR" "$TARGET_INPUT" "${FINAL_DATA_DIR}" \
    --keep_temp_files --threads "$NUM_THREADS" --output "$RAW_OUTPUT" 2>&1 \
  | while IFS= read -r line; do
        if [ "$TS_FAST" = 1 ]; then
            printf -v _hms '%(%H:%M:%S)T' -1
            printf -v _ts  '%(%s)T'       -1
        else
            _hms=$(date +%H:%M:%S); _ts=$(date +%s)
        fi
        printf '[%s] %s\n' "$_hms" "$line"
        printf '%s\t%s\n' "$_ts" "$line" >&3
    done 3>>"$PROFILING_TRACE"
PROFILING_RC=${PIPESTATUS[0]}
set -e
PROFILING_ELAPSED=$(( $(date +%s) - PROFILING_START ))

echo " -> Profiling exited ${PROFILING_RC} after ${PROFILING_ELAPSED}s ($(( PROFILING_ELAPSED / 60 )) min)."
if [ -f "$PROFILING_METRICS" ]; then
    grep -E "Maximum resident set size|Elapsed \(wall clock\)|Percent of CPU|User time|System time" \
        "$PROFILING_METRICS" | sed 's/^/      /' || true
fi

echo " -> Cleaning up temporary files..."
rm -rf "$TEMP_DIR"

# --- AUTO-TRIGGER LOGIC FOR STAGE 4 ---
if [ -n "$TARGET_PROFILE" ] && [ -f "$TARGET_PROFILE" ]; then
    echo "=========================================="
    echo " OPAL EVALUATION TRIGGERED"
    echo " -> Passing isolated files to Stage 4..."
    
    # Export the exact isolated paths to the Stage 4 script
    export METALGN_OUTPUT="$RAW_OUTPUT"
    export GOLD_STANDARD="$TARGET_PROFILE"
    
    # Trigger Stage 4
    bash "${BASE_DIR}/Run_OPAL.sh"
else
    echo "=========================================="
    echo " PROFILING COMPLETE"
    echo " Input used: ${TARGET_INPUT}"
    echo " Results Saved To: ${RAW_OUTPUT}"
    echo " Run Log Saved To: ${LOG_FILE}"
    echo " -> No .profile file found. Skipping Evaluation phase."
    echo "=========================================="
fi