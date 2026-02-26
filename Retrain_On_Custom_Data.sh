#!/bin/bash
set -e

# --- DYNAMIC CONFIGURATION ---
BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

export ENV_DIR="${BASE_DIR}/Metalign_Env"
export REPO_DIR="${BASE_DIR}/Metalign"
export DATA_DIR="${BASE_DIR}/custom_data"
export TEST_DIR="${REPO_DIR}/local_tests"
export BBMAP_PATH="${BASE_DIR}/bbmap/randomreads.sh"
export FINAL_DATA_DIR="${REPO_DIR}/data"

# --- RUN IDENTIFICATION & LOGGING SETUP ---
mkdir -p "${BASE_DIR}/output"
NEXT_ID=$(ls "${BASE_DIR}/output" 2>/dev/null | grep "Retrain_Testing_" | wc -l || true)
NEXT_ID=$((NEXT_ID + 1))
RUN_NAME="Retrain_Testing_${NEXT_ID}"

LOG_DIR="${BASE_DIR}/logs"
mkdir -p "$LOG_DIR"
LOG_FILE="${LOG_DIR}/${RUN_NAME}.log"

# Redirects ALL stdout and stderr to the log file AND the console
exec > >(tee -i "$LOG_FILE") 2>&1

echo "=========================================="
echo " Retrain & Automated Testing"
echo " Run ID: ${RUN_NAME}"
echo " Log File: ${LOG_FILE}"
echo "=========================================="

# 1. Environment Activation & Pathing
echo "[1/5] Activating Environment & Setting Paths..."
module load miniconda3 jdk 2>/dev/null || true
source "$(conda info --base)/etc/profile.d/conda.sh"
conda activate "$ENV_DIR"

export PATH="${ENV_DIR}/bin:$PATH"
export PYTHONPATH="${ENV_DIR}/lib/python3.8/site-packages/CMash:${ENV_DIR}/lib/python3.8/site-packages:${REPO_DIR}:$PYTHONPATH"

# 2. Execution of Retraining
echo "[2/5] Running Retrain Script (Database Generation)..."
cd "$TEST_DIR"
chmod +x retrain_and_test_metalign.sh
./retrain_and_test_metalign.sh

# 3. Dynamic Test Directory Setup
echo "[3/5] Organizing Test Directories..."
mkdir -p "${BASE_DIR}/temp/${RUN_NAME}"
mkdir -p "${BASE_DIR}/input/${RUN_NAME}"
mkdir -p "${BASE_DIR}/output/${RUN_NAME}"

if [ -f "${TEST_DIR}/mock_community.fa" ]; then
    mv "${TEST_DIR}/mock_community.fa" "${BASE_DIR}/input/${RUN_NAME}/"
else
    echo "ERROR: mock_community.fa was not generated. Check retraining logs."
fi

if [ -f "${TEST_DIR}/mock_reference.fa" ]; then
    cp "${TEST_DIR}/mock_reference.fa" "${BASE_DIR}/output/${RUN_NAME}/"
    echo " -> Saved mock_reference.fa to output folder."
fi

# 4. Final Metalign Profiling
echo "[4/5] Executing Metalign Profiling for ${RUN_NAME}..."
cd "$REPO_DIR/scripts"

if [ -f "${BASE_DIR}/input/${RUN_NAME}/mock_community.fa" ]; then
    python metalign.py --temp_dir "${BASE_DIR}/temp/${RUN_NAME}" "${BASE_DIR}/input/${RUN_NAME}/mock_community.fa" "${TEST_DIR}" --keep_temp_files --threads 16 --output "${BASE_DIR}/output/${RUN_NAME}/results.csv"
else
    echo " -> Skipping Metalign execution: Missing mock_community.fa input."
fi

# 5. Evaluation, Backup & Migration
echo "[5/5] Evaluating Results..."
RESULT_FILE="${BASE_DIR}/output/${RUN_NAME}/results.csv"

if [ -f "$RESULT_FILE" ]; then
    LINE_COUNT=$(wc -l < "$RESULT_FILE")
    
    if [ "$LINE_COUNT" -gt 2 ]; then
        echo " -> SUCCESS: Found $LINE_COUNT lines in results. Validation passed!"
        echo " -> Executing backup and migration..."
        
        # A. Move the retrained DB files (.h5, .bf)
        mv "${TEST_DIR}/cmash_db_"* "${FINAL_DATA_DIR}/" 2>/dev/null || true
        
        # B. Create Timestamped Backup for Organism Files
        TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
        BACKUP_DIR="${DATA_DIR}/last_trained_organism_files_${TIMESTAMP}"
        mkdir -p "$BACKUP_DIR"
        
        echo " -> Backing up current organisms to ${BACKUP_DIR}..."
        cp "${DATA_DIR}/organism_files/"*.fna.gz "$BACKUP_DIR/" 2>/dev/null || true
        
        # C. Clear the Production Directory
        echo " -> Wiping existing organism files in ${FINAL_DATA_DIR}/organism_files..."
        mkdir -p "${FINAL_DATA_DIR}/organism_files"
        rm -rf "${FINAL_DATA_DIR}/organism_files"/*
        
        # D. Move New Organism Files into Production
        echo " -> Moving newly trained organisms to production..."
        mv "${DATA_DIR}/organism_files/"*.fna.gz "${FINAL_DATA_DIR}/organism_files/" 2>/dev/null || true
        
        # E. Copy Taxonomy Info
        cp "${DATA_DIR}/db_info.txt" "${FINAL_DATA_DIR}/" 2>/dev/null || true
        
        echo " -> Database successfully migrated to ${FINAL_DATA_DIR}"
        
        # F. Cleanup local_tests
        echo " -> Cleaning up ${TEST_DIR}..."
        find "$TEST_DIR" -mindepth 1 -maxdepth 1 \
            ! -name "dump_kmers.py" \
            ! -name "README.md" \
            ! -name "retrain_and_test_metalign.sh" \
            -exec rm -rf {} +
        echo " -> Cleanup complete. local_tests is reset."
        
    else
        echo " -> WARNING: Profiling results have 2 or fewer lines."
        echo " -> Retraining may not have worked as expected. Files left in ${TEST_DIR} for debugging."
    fi
else
    echo " -> ERROR: results.csv not found. Profiling likely crashed."
fi

echo "=========================================="
echo " RETRAINING AND TESTING COMPLETE"
echo " Run Log Saved To: ${LOG_FILE}"
echo "=========================================="