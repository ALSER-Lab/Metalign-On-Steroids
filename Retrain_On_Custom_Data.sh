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
export NUM_THREADS=${SLURM_CPUS_PER_TASK:-$(nproc 2>/dev/null || echo 16)}

# --- RUN IDENTIFICATION & LOGGING SETUP ---
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
mkdir -p "${BASE_DIR}/output"
NEXT_NUM=$(ls "${BASE_DIR}/output" 2>/dev/null | grep -E "^Retrain_Testing_" | wc -l || true)
NEXT_NUM=$((NEXT_NUM + 1))
RUN_NAME="Retrain_Testing_${NEXT_NUM}_${TIMESTAMP}"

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

# 1. Environment Activation & Pathing
echo "[1/6] Activating Environment & Setting Paths..."
load_hpc_module "Conda" miniconda3 anaconda3 miniconda anaconda miniconda/3
load_hpc_module "Java" jdk java openjdk java/1.8.0 default-jre

source "$(conda info --base)/etc/profile.d/conda.sh"
conda activate "$ENV_DIR"

export PATH="${ENV_DIR}/bin:$PATH"
export PYTHONPATH="${ENV_DIR}/lib/python3.8/site-packages/CMash:${ENV_DIR}/lib/python3.8/site-packages:${REPO_DIR}:$PYTHONPATH"

# 2. Pre-flight Check: Ensure organism files exist
echo "[2/6] Running Pre-flight Checks..."
# NOTE: use find, not a *.fna.gz glob -- at ~200k files a glob exceeds ARG_MAX
# ("Argument list too long") and would falsely report 0 files.
FILE_COUNT=$(find "${DATA_DIR}/organism_files" -maxdepth 1 -type f -name '*.fna.gz' 2>/dev/null | wc -l || true)

if [ "$FILE_COUNT" -eq 0 ]; then
    echo " -> FATAL ERROR: No .fna.gz files found in ${DATA_DIR}/organism_files/"
    echo " -> Stopping execution. Please run Stage 1 to fetch genomes."
    exit 1
else
    echo " -> Found $FILE_COUNT organism files. Proceeding with retraining..."
fi

# Disk pre-flight: fail fast (in seconds) rather than dying hours in on a full volume.
# Only the DIFFERENT-filesystem case needs a full copy of the input; a same-FS deploy is a
# rename and needs no extra space.
INPUT_KB=$(du -sk "${DATA_DIR}/organism_files" 2>/dev/null | cut -f1 || echo 0)
STAGE_FS=$(df -P "${DATA_DIR}/organism_files" 2>/dev/null | awk 'NR==2{print $1}')
PROD_FS=$(df -P "${FINAL_DATA_DIR}" 2>/dev/null | awk 'NR==2{print $1}')
PROD_FREE_KB=$(df -Pk "${FINAL_DATA_DIR}" 2>/dev/null | awk 'NR==2{print $4}')
if [ -n "$PROD_FREE_KB" ] && [ "$STAGE_FS" != "$PROD_FS" ]; then
    NEED_KB=$(( INPUT_KB * 11 / 10 ))   # input + 10% for the cross-FS production copy
    if [ "$PROD_FREE_KB" -lt "$NEED_KB" ]; then
        echo " -> FATAL: production volume (${FINAL_DATA_DIR}) has ~$(( PROD_FREE_KB/1024/1024 )) GB free,"
        echo "    but needs ~$(( NEED_KB/1024/1024 )) GB to copy ~$(( INPUT_KB/1024/1024 )) GB of genomes across filesystems."
        echo " -> Free up space, or put custom_data and Metalign/data on the SAME filesystem (enables an instant rename)."
        exit 1
    fi
fi
echo " -> Disk pre-flight OK (input ~$(( INPUT_KB/1024/1024 )) GB; production free ~$(( ${PROD_FREE_KB:-0}/1024/1024 )) GB)."

# 3. Execution of Retraining
echo "[3/6] Running Retrain Script (Database Generation)..."
cd "$TEST_DIR"
chmod +x retrain_and_test_metalign.sh

# Instrumentation. retrain_and_test_metalign.sh is NOT modified: per-stage
# timings are derived by timestamping the stage markers it already echoes, and
# /usr/bin/time -v supplies wall clock and peak RSS for the whole process tree
# (peak RSS is the number to watch on a memory-tight box). Timestamping prefers
# bash's printf %(...)T (fork-free); on bash < 4.2 it falls back to date(1).
RETRAIN_METRICS="${LOG_DIR}/${RUN_NAME}_retrain_metrics.txt"
RETRAIN_TRACE="${LOG_DIR}/${RUN_NAME}_retrain_trace.tsv"
: > "$RETRAIN_TRACE"
echo " -> Peak RSS / wall clock -> ${RETRAIN_METRICS}"
echo " -> Timestamped stage trace -> ${RETRAIN_TRACE}"

# Probe for GNU time specifically: BSD/busybox time has no -v, and invoking it
# would take the retrain run down with it. An array avoids relying on word
# splitting of an unquoted variable.
TIME_CMD=()
if /usr/bin/time -v true >/dev/null 2>&1; then
    TIME_CMD=(/usr/bin/time -v -o "$RETRAIN_METRICS")
else
    echo " -> WARNING: GNU 'time -v' unavailable; peak RSS will not be recorded."
    echo " -> Wall-clock timing is unaffected."
fi

if printf -v _probe '%(%s)T' -1 2>/dev/null; then TS_FAST=1; else TS_FAST=0; fi

RETRAIN_START=$(date +%s)
set +e
"${TIME_CMD[@]}" ./retrain_and_test_metalign.sh 2>&1 \
  | while IFS= read -r line; do
        if [ "$TS_FAST" = 1 ]; then
            printf -v _hms '%(%H:%M:%S)T' -1
            printf -v _ts  '%(%s)T'       -1
        else
            _hms=$(date +%H:%M:%S); _ts=$(date +%s)
        fi
        printf '[%s] %s\n' "$_hms" "$line"
        printf '%s\t%s\n' "$_ts" "$line" >&3
    done 3>>"$RETRAIN_TRACE"
RETRAIN_RC=${PIPESTATUS[0]}
set -e
RETRAIN_ELAPSED=$(( $(date +%s) - RETRAIN_START ))

echo " -> Retrain script exited ${RETRAIN_RC} after ${RETRAIN_ELAPSED}s ($(( RETRAIN_ELAPSED / 60 )) min)."
if [ "$RETRAIN_RC" -ne 0 ]; then
    echo " -> WARNING: non-zero exit from the retrain script."
fi
echo " -> NOTE: retrain_and_test_metalign.sh runs with 'set -e' commented out,"
echo " -> so exit 0 does NOT prove every stage succeeded. Check the trace below"
echo " -> and scan the log for errors before recording a benchmark number."

# Per-stage wall time, derived from the markers the script already prints.
if [ -s "$RETRAIN_TRACE" ]; then
    echo " -> Per-stage wall time:"
    LC_ALL=C awk -F'\t' '
        $2 == "getting organism files"      || $2 == "getting taxonomy" ||
        $2 == "re-training CMash"           || $2 == "making streaming pre-filter" ||
        $2 == "dumping training k-mers"     || $2 == "running kmc" ||
        $2 == "mock community organisms:" {
            if (prev != "") printf("      %-32s %7d s\n", prev, $1 - prevts)
            prev = $2; prevts = $1
        }
        { last = $1 }
        END { if (prev != "") printf("      %-32s %7d s (to end)\n", prev, last - prevts) }
    ' "$RETRAIN_TRACE"
fi
if [ -f "$RETRAIN_METRICS" ]; then
    grep -E "Maximum resident set size|Elapsed \(wall clock\)|User time|System time" \
        "$RETRAIN_METRICS" | sed 's/^/      /' || true
fi

# 4. Dynamic Test Directory Setup
echo "[4/6] Organizing Test Directories..."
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

# 5. Final Metalign Profiling
echo "[5/6] Executing Metalign Profiling for ${RUN_NAME}..."
cd "${REPO_DIR}/scripts"

if [ -f "${BASE_DIR}/input/${RUN_NAME}/mock_community.fa" ]; then
    python metalign.py \
        --temp_dir "${BASE_DIR}/temp/${RUN_NAME}" \
        "${BASE_DIR}/input/${RUN_NAME}/mock_community.fa" \
        "${TEST_DIR}" \
        --keep_temp_files \
        --threads $NUM_THREADS \
        --output "${BASE_DIR}/output/${RUN_NAME}/results.csv"
else
    echo " -> Skipping Metalign execution: Missing mock_community.fa input."
fi

# 6. Evaluation, Backup & Migration
echo "[6/6] Evaluating Results..."
RESULT_FILE="${BASE_DIR}/output/${RUN_NAME}/results.csv"

# Give the OS 5 seconds to naturally flush any zombie file locks from Python
sleep 5

if [ -f "$RESULT_FILE" ]; then
    LINE_COUNT=$(wc -l < "$RESULT_FILE")
    
    if [ "$LINE_COUNT" -gt 2 ]; then
        echo " -> SUCCESS: Found $LINE_COUNT lines in results. Validation passed!"
        echo " -> Executing backup and migration..."

        # Portable same-filesystem test, shared by the DB-file (A) and organism-file (C) deploys.
        same_fs() { [ "$(df -P "$1" 2>/dev/null | awk 'NR==2{print $1}')" = "$(df -P "$2" 2>/dev/null | awk 'NR==2{print $1}')" ]; }

        # A. Deploy the retrained DB files (cmash_db_*: .h5 .tst .bf .bf.desc .kmc_pre .kmc_suf)
        #    to production -- ADAPTIVE: same filesystem -> instant rename (mv), else rsync copy.
        #    A move is equivalent to a copy here (these files live only transiently in
        #    local_tests, which is wiped in step E) and it's instant on a same-FS layout.
        echo "   ...Syncing database files"
        mkdir -p "${FINAL_DATA_DIR}"
        if same_fs "${TEST_DIR}" "${FINAL_DATA_DIR}"; then
            echo "   -> Same filesystem: moving DB files via instant rename."
            for f in "${TEST_DIR}/"cmash_db_*; do
                [ -e "$f" ] && mv -f "$f" "${FINAL_DATA_DIR}/" || true
            done
        else
            echo "   -> Different filesystem: copying DB files via rsync."
            rsync -a "${TEST_DIR}/"cmash_db_* "${FINAL_DATA_DIR}/" || true
        fi
        
        # B. Record the trained-organism set as a lightweight MANIFEST (replaces the old
        #    bulky per-run full-copy backup). The genomes already live in production and are
        #    all re-fetchable from NCBI by their taxid filenames, so a name list is enough
        #    for an audit trail -- and it saves tens of GB per run.
        echo "   ...Recording trained-organism manifest"
        MANIFEST="${DATA_DIR}/last_trained_${TIMESTAMP}.txt"
        # find (not a glob) -- ARG_MAX-safe at ~200k files. -printf '%f' = basename only.
        find "${DATA_DIR}/organism_files" -maxdepth 1 -type f -name '*.fna.gz' -printf '%f\n' 2>/dev/null | sort > "$MANIFEST" || true
        MANIFEST_COUNT=$(wc -l < "$MANIFEST" 2>/dev/null | tr -d ' ')
        echo "   -> Manifest: ${MANIFEST_COUNT:-0} organisms -> ${MANIFEST}"

        # C. Deploy organisms to production -- ADAPTIVE & infra-independent:
        #      same filesystem  -> instant rename (mv): zero bytes copied, contention-immune
        #      different FS      -> rsync copy: portable fallback, always correct
        #    (Same-FS is the default for a standard checkout; the rename also sidesteps the
        #     shared-FS contention that made a 238 GB copy take hours.)
        echo "   ...Deploying organisms to production"
        mkdir -p "${FINAL_DATA_DIR}"

        deployed=false
        if same_fs "${DATA_DIR}/organism_files" "${FINAL_DATA_DIR}"; then
            echo "   -> Same filesystem: deploying via instant rename."
            rm -rf "${FINAL_DATA_DIR}/organism_files.old" 2>/dev/null || true
            if [ -e "${FINAL_DATA_DIR}/organism_files" ]; then
                mv "${FINAL_DATA_DIR}/organism_files" "${FINAL_DATA_DIR}/organism_files.old" || true
            fi
            if mv "${DATA_DIR}/organism_files" "${FINAL_DATA_DIR}/organism_files"; then
                mkdir -p "${DATA_DIR}/organism_files"                       # recreate empty staging
                rm -rf "${FINAL_DATA_DIR}/organism_files.old" 2>/dev/null &  # drop old set in background
                deployed=true
            else
                # Rename unexpectedly failed -- restore old set and fall through to rsync.
                [ -e "${FINAL_DATA_DIR}/organism_files.old" ] && \
                    mv "${FINAL_DATA_DIR}/organism_files.old" "${FINAL_DATA_DIR}/organism_files" 2>/dev/null || true
            fi
        fi

        if [ "$deployed" = false ]; then
            echo "   -> Different filesystem (or rename unavailable): deploying via rsync copy."
            mkdir -p "${FINAL_DATA_DIR}/organism_files"
            rsync -a --delete "${DATA_DIR}/organism_files/" "${FINAL_DATA_DIR}/organism_files/" || true
        fi

        # D. Record what the LIVE production DB is now trained on (overwritten each run).
        find "${FINAL_DATA_DIR}/organism_files" -maxdepth 1 -type f -name '*.fna.gz' -printf '%f\n' 2>/dev/null | sort > "${FINAL_DATA_DIR}/trained_manifest.txt" || true
        
        # (db_info.txt is now downloaded directly to FINAL_DATA_DIR in Stage 1, so no move is needed here!)
        
        # E. Cleanup local_tests
        echo "   ...Cleaning up local_tests"
        for f in "${TEST_DIR}"/*; do
            filename=$(basename "$f")
            if [ "$filename" != "dump_kmers.py" ] && [ "$filename" != "README.md" ] && [ "$filename" != "retrain_and_test_metalign.sh" ]; then
                rm -rf "$f"
            fi
        done
            
        # F. Empty the staging area (custom_data) for the next run
        # find -delete (not rm glob) -- ARG_MAX-safe at ~200k files.
        echo "   ...Resetting staging area"
        find "${DATA_DIR}/organism_files" -mindepth 1 -delete
        
        echo " -> Cleanup complete. Staging area and local_tests are reset."
        echo " -> Database successfully migrated to ${FINAL_DATA_DIR}"
        
    else
        echo " -> WARNING: Profiling results have 2 or fewer lines."
        echo " -> Retraining may not have worked as expected. Files left in ${TEST_DIR} for debugging."
    fi
else
    echo " -> ERROR: results.csv not found. Profiling likely crashed."
fi

echo "=========================================="
echo " Retrain & Automated Testing COMPLETE"
echo " Run Log Saved To: ${LOG_FILE}"
echo "=========================================="