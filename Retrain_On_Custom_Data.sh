#!/bin/bash
set -e

# --- DYNAMIC CONFIGURATION ---
BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

export ENV_DIR="${BASE_DIR}/Metalign_Env"
export REPO_DIR="${BASE_DIR}/Metalign"
export DATA_DIR="${BASE_DIR}/custom_data"
export TEST_DIR="${REPO_DIR}/local_tests"
export BBMAP_PATH="${BASE_DIR}/bbmap/randomreads.sh"

echo "=========================================="
echo " STAGE 2: Retrain & Test Implementation"
echo "=========================================="

# 1. BBMap Extraction (Safety Check)
if [ ! -f "$BBMAP_PATH" ]; then
    TARBALL="${BASE_DIR}/BBMap_39.56.tar.gz"
    if [ -f "$TARBALL" ]; then
        echo " -> Extracting local BBMap..."
        tar -xzf "$TARBALL" -C "$BASE_DIR"
    else
        echo "ERROR: BBMap tarball missing at $TARBALL"
        exit 1
    fi
fi

# 2. Environment Activation
echo "[1/2] Activating Environment..."
module load miniconda3 jdk 2>/dev/null || true
source "$(conda info --base)/etc/profile.d/conda.sh"
conda activate "$ENV_DIR"

# 3. Pathing & Python Module Configuration
# We point specifically to the CMash folder inside site-packages for Python 3.8
export PATH="${ENV_DIR}/bin:$PATH"
export PYTHONPATH="${ENV_DIR}/lib/python3.8/site-packages/CMash:$PYTHONPATH"
export PYTHONPATH="${ENV_DIR}/lib/python3.8/site-packages:${REPO_DIR}:$PYTHONPATH"

# 4. Execution
echo "[2/2] Running retrain script..."
cd "$TEST_DIR"

# Ensure the script is executable
chmod +x retrain_and_test_metalign.sh

# Run it
./retrain_and_test_metalign.sh

echo "=========================================="
echo " STAGE 2 PARTIAL COMPLETE"
echo "=========================================="