#!/bin/bash
set -e

# --- DYNAMIC CONFIGURATION ---
BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export ENV_DIR="${BASE_DIR}/Metalign_Env"
export REPO_DIR="${BASE_DIR}/Metalign"
export CUSTOM_DATA="${BASE_DIR}/custom_data"
export REQ_FILE="${BASE_DIR}/req_meta.yml"

# --- ONEDRIVE CONFIG ---
# 1. Get your Share link from OneDrive
# 2. For Business/Edu: Append '&download=1' to the end of it
# 3. For Personal: Replace 'embed' with 'download'
ONEDRIVE_DIRECT_URL="https://www.dropbox.com/scl/fi/0dvollezwo7re6bdi92u9/db_info.txt.tar.gz?rlkey=p818ijdn6uma4h66hfkw63aa7&st=10c0fclj&dl=1"
DB_FILE="${CUSTOM_DATA}/db_info.txt.tar.gz"

echo "=========================================="
echo " STAGE 1: Setup & Data Acquisition (OneDrive)"
echo "=========================================="

# 1. Validate Structure
if [ ! -d "$REPO_DIR" ]; then
    echo "ERROR: 'Metalign' source code folder not found in $BASE_DIR"
    exit 1
fi
mkdir -p "$CUSTOM_DATA/organism_files"

# 2. Conda Initialization
module load miniconda3 2>/dev/null || true
CONDA_PROFILE="$(conda info --base)/etc/profile.d/conda.sh"
if [ -f "$CONDA_PROFILE" ]; then
    source "$CONDA_PROFILE"
else
    echo "ERROR: Could not find conda.sh"
    exit 1
fi

# 3. Create/Update Environment
if [ ! -d "$ENV_DIR" ]; then
    echo "[1/2] Creating Environment..."
    conda env create --prefix "$ENV_DIR" --file "$REQ_FILE"
else
    echo "[1/2] Syncing Environment..."
    conda env update --prefix "$ENV_DIR" --file "$REQ_FILE" --prune
fi

# 4. Download & Extract Database via wget
echo "[2/2] Checking Database Files..."
if [ ! -f "$CUSTOM_DATA/db_info.txt" ]; then
    echo " -> db_info.txt not found. Downloading from OneDrive..."
    
    # Simple wget works for OneDrive direct links
    wget --no-check-certificate "$ONEDRIVE_DIRECT_URL" -O "$DB_FILE"
    
    echo " -> Extracting database files..."
    tar -xzf "$DB_FILE" -C "$CUSTOM_DATA"
    
    # Clean up the tarball
    rm "$DB_FILE"
    echo " -> Extraction complete."
else
    echo " -> db_info.txt already exists. Skipping download."
fi

echo "=========================================="
echo " STAGE 1 COMPLETE"
echo "=========================================="