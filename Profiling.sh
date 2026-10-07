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

python metalign.py --temp_dir "$TEMP_DIR" "$TARGET_INPUT" "${FINAL_DATA_DIR}" --keep_temp_files --threads "$NUM_THREADS" --output "$RAW_OUTPUT"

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