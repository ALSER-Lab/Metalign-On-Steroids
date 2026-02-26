#!/bin/bash
set -e

# --- DYNAMIC CONFIGURATION ---
BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export ENV_DIR="${BASE_DIR}/Metalign_Env"
export REPO_DIR="${BASE_DIR}/Metalign"
export FINAL_DATA_DIR="${REPO_DIR}/data"
INPUT_DIR_BASE="${BASE_DIR}/input"

mkdir -p "$INPUT_DIR_BASE"

# --- INPUT DISCOVERY ---
echo "=========================================="
echo " STAGE 3: Metalign Profiling"
echo "=========================================="
echo "[1/5] Scanning ${INPUT_DIR_BASE} for sequence files..."

# Find the first file ending in .fa, .fq, or .fastq (ignoring subdirectories)
ORIGINAL_INPUT=$(find "$INPUT_DIR_BASE" -maxdepth 1 -type f \( -name "*.fa" -o -name "*.fq" -o -name "*.fastq" \) | head -n 1)

if [ -z "$ORIGINAL_INPUT" ]; then
    echo " -> ERROR: No valid input file (.fa, .fq, .fastq) found in ${INPUT_DIR_BASE}."
    echo " -> Please place your sequence file directly in the 'input' folder and try again."
    exit 1
fi

echo " -> Found input file: $(basename "$ORIGINAL_INPUT")"

# --- RUN IDENTIFICATION (The "x" Logic) ---
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
NEXT_NUM=$(ls "$INPUT_DIR_BASE" 2>/dev/null | grep -E "^Profiling_" | wc -l || true)
NEXT_NUM=$((NEXT_NUM + 1))
X="${NEXT_NUM}_${TIMESTAMP}"

# --- DIRECTORY SETUP ---
INPUT_DIR="${INPUT_DIR_BASE}/Profiling_${X}"
OUTPUT_DIR="${BASE_DIR}/output/Profiling_result_${X}"
TEMP_DIR="${BASE_DIR}/temp/Profiling_${X}"
LOG_DIR="${BASE_DIR}/logs"
LOG_FILE="${LOG_DIR}/profiling_${X}.log"

mkdir -p "$INPUT_DIR"
mkdir -p "$OUTPUT_DIR"
mkdir -p "$TEMP_DIR"
mkdir -p "$LOG_DIR"

# --- LOGGING SETUP ---
exec > >(tee -i "$LOG_FILE") 2>&1

echo " Run ID (x): ${X}"
echo " Log File: ${LOG_FILE}"
echo "------------------------------------------"

# --- ISOLATE INPUT FILE ---
echo "[2/5] Packaging input file into structured directory..."
# We MOVE the file so the base input directory stays clean for the next run
mv "$ORIGINAL_INPUT" "${INPUT_DIR}/"
TARGET_INPUT="${INPUT_DIR}/$(basename "$ORIGINAL_INPUT")"

# --- ENVIRONMENT ACTIVATION ---
echo "[3/5] Activating Environment..."
module load miniconda3 jdk 2>/dev/null || true
source "$(conda info --base)/etc/profile.d/conda.sh"
conda activate "$ENV_DIR"

export PATH="${ENV_DIR}/bin:$PATH"
export PYTHONPATH="${ENV_DIR}/lib/python3.8/site-packages/CMash:${ENV_DIR}/lib/python3.8/site-packages:${REPO_DIR}:$PYTHONPATH"

# --- METALIGN EXECUTION ---
echo "[4/5] Executing Metalign Profiling..."
cd "$REPO_DIR/scripts"

python metalign.py --temp_dir "$TEMP_DIR" "$TARGET_INPUT" "${FINAL_DATA_DIR}" --keep_temp_files --threads 16 --output "${OUTPUT_DIR}/results.csv"

# --- CLEANUP ---
echo "[5/5] Cleaning up temporary files..."
rm -rf "$TEMP_DIR"

echo "=========================================="
echo " PROFILING COMPLETE"
echo " Input used: ${TARGET_INPUT}"
echo " Results Saved To: ${OUTPUT_DIR}/results.csv"
echo " Run Log Saved To: ${LOG_FILE}"
echo "=========================================="