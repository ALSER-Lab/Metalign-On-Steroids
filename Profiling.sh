#!/bin/bash
set -e

# --- DYNAMIC CONFIGURATION ---
BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export ENV_DIR="${BASE_DIR}/Metalign_Env"
export REPO_DIR="${BASE_DIR}/Metalign"
export FINAL_DATA_DIR="${REPO_DIR}/data"
INPUT_DIR_BASE="${BASE_DIR}/input"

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

echo "[1/5] Initializing HPC Environment..."
load_hpc_module "Conda" miniconda3 anaconda3 miniconda anaconda miniconda/3

echo "[2/5] Activating Conda Environment..."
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

echo "[3/5] Scanning ${INPUT_DIR_BASE} for sequence files..."
# Find the first loose sequence file in the base input directory
ORIGINAL_INPUT=$(find "$INPUT_DIR_BASE" -maxdepth 1 -type f \( -name "*.fa" -o -name "*.fq" -o -name "*.fastq" \) | head -n 1)

if [ -z "$ORIGINAL_INPUT" ]; then
    echo " -> ERROR: No valid input file (.fa, .fq, .fastq) found in ${INPUT_DIR_BASE}."
    echo " -> Please place your sequence file directly in the 'input' folder and try again."
    exit 1
fi

echo " -> Found input file: $(basename "$ORIGINAL_INPUT")"

# --- DIRECTORY SETUP ---
INPUT_DIR="${INPUT_DIR_BASE}/${RUN_NAME}"
OUTPUT_DIR="${BASE_DIR}/output/${RUN_NAME}"
TEMP_DIR="${BASE_DIR}/temp/${RUN_NAME}"

mkdir -p "$INPUT_DIR"
mkdir -p "$OUTPUT_DIR"
mkdir -p "$TEMP_DIR"

# Isolate input file to keep the hot folder clean
mv "$ORIGINAL_INPUT" "${INPUT_DIR}/"
TARGET_INPUT="${INPUT_DIR}/$(basename "$ORIGINAL_INPUT")"

echo "[4/5] Executing Metalign Profiling for ${RUN_NAME}..."
# Navigating specifically to the scripts directory
cd "${REPO_DIR}/scripts"

python metalign.py --temp_dir "$TEMP_DIR" "$TARGET_INPUT" "${FINAL_DATA_DIR}" --keep_temp_files --threads 16 --output "${OUTPUT_DIR}/results.csv"

echo "[5/5] Cleaning up temporary files..."
rm -rf "$TEMP_DIR"

echo "=========================================="
echo " PROFILING COMPLETE"
echo " Input used: ${TARGET_INPUT}"
echo " Results Saved To: ${OUTPUT_DIR}/results.csv"
echo " Run Log Saved To: ${LOG_FILE}"
echo "=========================================="