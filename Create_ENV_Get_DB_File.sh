#!/bin/bash
set -e

# --- DYNAMIC CONFIGURATION ---
BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export ENV_DIR="${BASE_DIR}/Metalign_Env"
export REPO_DIR="${BASE_DIR}/Metalign"
export DATA_DIR="${BASE_DIR}/custom_data"
export FINAL_DATA_DIR="${REPO_DIR}/data"
export REQ_FILE="${BASE_DIR}/req_meta.yml"

# --- DROPBOX CONFIG ---
DROPBOX_DIRECT_URL="https://www.dropbox.com/scl/fi/0dvollezwo7re6bdi92u9/db_info.txt.tar.gz?rlkey=p818ijdn6uma4h66hfkw63aa7&st=10c0fclj&dl=1"
DB_FILE="${FINAL_DATA_DIR}/db_info.txt.tar.gz" 

# --- RUN IDENTIFICATION & LOGGING SETUP ---
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
mkdir -p "${BASE_DIR}/logs"
NEXT_NUM=$(ls "${BASE_DIR}/logs" 2>/dev/null | grep -E "^Stage1_DataPrep_" | wc -l || true)
NEXT_NUM=$((NEXT_NUM + 1))
RUN_NAME="Stage1_DataPrep_${NEXT_NUM}_${TIMESTAMP}"
LOG_FILE="${BASE_DIR}/logs/${RUN_NAME}.log"

exec > >(tee -i "$LOG_FILE") 2>&1

echo "=========================================="
echo " STAGE 1: Setup & Data Acquisition"
echo " Run ID: ${RUN_NAME}"
echo " Log File: ${LOG_FILE}"
echo "=========================================="

# 1. Validate Structure
if [ ! -d "$REPO_DIR" ]; then
    echo " -> ERROR: 'Metalign' source code folder not found in $BASE_DIR"
    exit 1
fi

# Set up both staging and production directories
mkdir -p "${DATA_DIR}/organism_files"
mkdir -p "${FINAL_DATA_DIR}"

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

# 2. Environment Initialization
echo "[1/4] Initializing HPC Environment..."
load_hpc_module "Conda" miniconda3 anaconda3 miniconda anaconda miniconda/3
load_hpc_module "Java" jdk java openjdk java/1.8.0 default-jre

CONDA_PROFILE="$(conda info --base)/etc/profile.d/conda.sh"
if [ -f "$CONDA_PROFILE" ]; then
    source "$CONDA_PROFILE"
else
    echo " -> ERROR: Could not find conda.sh"
    exit 1
fi

# 3. Create/Update Environment
echo "[2/4] Managing Conda Environment..."
if [ ! -d "$ENV_DIR" ]; then
    echo " -> Creating Environment from req_meta.yml..."
    conda env create --prefix "$ENV_DIR" --file "$REQ_FILE"
else
    echo " -> Syncing existing Environment..."
    conda env update --prefix "$ENV_DIR" --file "$REQ_FILE" --prune
fi

# 4. Local BBMap Extraction
echo "[3/4] Checking BBMap Installation..."
BBMAP_TAR="${BASE_DIR}/BBMap_39.56.tar.gz"

if [ ! -d "${BASE_DIR}/bbmap" ]; then
    if [ -f "$BBMAP_TAR" ]; then
        echo " -> Found local BBMap tarball. Extracting..."
        tar -xzf "$BBMAP_TAR" -C "${BASE_DIR}"
        echo " -> BBMap installed successfully to ${BASE_DIR}/bbmap"
    else
        echo " -> ERROR: bbmap folder is missing AND ${BBMAP_TAR} was not found!"
        echo " -> Please ensure the tarball is in the base directory."
        exit 1
    fi
else
    echo " -> BBMap already exists in ${BASE_DIR}. Skipping extraction."
fi

# 5. Download & Extract Database directly to Production
echo "[4/4] Checking Database Files..."
if [ ! -f "${FINAL_DATA_DIR}/db_info.txt" ]; then
    echo " -> db_info.txt not found in production. Downloading from Dropbox..."
    
    wget --no-check-certificate "$DROPBOX_DIRECT_URL" -O "$DB_FILE"
    
    echo " -> Extracting database files directly to ${FINAL_DATA_DIR}..."
    tar -xzf "$DB_FILE" -C "$FINAL_DATA_DIR"
    
    rm -f "$DB_FILE"
    echo " -> Extraction complete."
else
    echo " -> db_info.txt already exists in ${FINAL_DATA_DIR}. Skipping download."
fi

echo "=========================================="
echo " STAGE 1 COMPLETE"
echo " Run Log Saved To: ${LOG_FILE}"
echo "=========================================="