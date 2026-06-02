#!/bin/bash
set -e

# --- HELP & USAGE MENU ---
usage() {
    echo "========================================================="
    echo " Stage 4: OPAL Benchmarking & Evaluation (Standalone)"
    echo "========================================================="
    echo "Usage: ./Run_OPAL.sh -m <metalign_results.tsv> -g <gold_standard.profile>"
    echo ""
    echo "Required Arguments:"
    echo "  -m, --metalign   Path to the raw Metalign results (.tsv/.csv) file."
    echo "  -g, --gold       Path to the CAMI Gold Standard (.profile) file."
    echo ""
    echo "Optional Arguments:"
    echo "  -h, --help       Show this help message and exit."
    echo "========================================================="
}

# --- ARGUMENT PARSING ---
# If no arguments and no environment variables are passed, show help
if [ $# -eq 0 ] && [ -z "$METALGN_OUTPUT" ] && [ -z "$GOLD_STANDARD" ]; then
    usage
    exit 1
fi

while [[ "$#" -gt 0 ]]; do
    case $1 in
        -m|--metalign) METALGN_OUTPUT="$2"; shift ;;
        -g|--gold) GOLD_STANDARD="$2"; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo " -> FATAL ERROR: Unknown parameter passed: $1"; usage; exit 1 ;;
    esac
    shift
done

# Convert to absolute paths just in case the script is called from a weird directory
if [ -f "$METALGN_OUTPUT" ]; then METALGN_OUTPUT=$(readlink -f "$METALGN_OUTPUT"); fi
if [ -f "$GOLD_STANDARD" ]; then GOLD_STANDARD=$(readlink -f "$GOLD_STANDARD"); fi

# --- INPUT VALIDATION ---
if [ ! -f "$METALGN_OUTPUT" ]; then
    echo " -> FATAL ERROR: Metalign output file not found at: $METALGN_OUTPUT"
    exit 1
fi
if [ ! -f "$GOLD_STANDARD" ]; then
    echo " -> FATAL ERROR: Gold Standard file not found at: $GOLD_STANDARD"
    exit 1
fi

# --- DYNAMIC CONFIGURATION ---
BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export ENV_DIR="${BASE_DIR}/Metalign_Env"

# --- RUN IDENTIFICATION & LOGGING SETUP ---
TIMESTAMP=$(date +"%Y%m%d_%H%M%S")
mkdir -p "${BASE_DIR}/output"
NEXT_NUM=$(ls "${BASE_DIR}/output" 2>/dev/null | grep -E "^OPAL_Eval_" | wc -l || true)
NEXT_NUM=$((NEXT_NUM + 1))
RUN_NAME="OPAL_Eval_${NEXT_NUM}_${TIMESTAMP}"

LOG_DIR="${BASE_DIR}/logs"
mkdir -p "$LOG_DIR"
LOG_FILE="${LOG_DIR}/${RUN_NAME}.log"

exec > >(tee -i "$LOG_FILE") 2>&1

echo "=========================================="
echo " STAGE 4: OPAL Benchmarking & Evaluation"
echo " Run ID: ${RUN_NAME}"
echo " Log File: ${LOG_FILE}"
echo "=========================================="
echo " -> Target Metalign File: $(basename "$METALGN_OUTPUT")"
echo " -> Target Gold Standard: $(basename "$GOLD_STANDARD")"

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
}

echo "[1/3] Initializing HPC Environment..."
load_hpc_module "Conda" miniconda3 anaconda3 miniconda anaconda miniconda/3

CONDA_PROFILE="$(conda info --base)/etc/profile.d/conda.sh"
if [ -f "$CONDA_PROFILE" ]; then source "$CONDA_PROFILE"; fi
conda activate "$ENV_DIR"

OPAL_OUT_DIR="${BASE_DIR}/output/${RUN_NAME}"
SANITIZED_OUTPUT="${OPAL_OUT_DIR}/metalign_compliant.profile"
mkdir -p "$OPAL_OUT_DIR"

echo "[2/3] Sanitizing Metalign Output into CAMI Format..."
# --- THE BULLETPROOF PYTHON SANITIZER (With SampleID Sync) ---
"${ENV_DIR}/bin/python" -c "
import sys
infile = '$METALGN_OUTPUT'
outfile = '$SANITIZED_OUTPUT'
gold_file = '$GOLD_STANDARD'

# 1. Extract the exact SampleID from the Gold Standard
gold_sample_id = 'UnknownSample'
try:
    with open(gold_file, 'r') as gf:
        for line in gf:
            if line.startswith('@SampleID:'):
                gold_sample_id = line.split(':', 1)[1].strip()
                break
except Exception:
    pass

# 2. Clean the Metalign file and inject the matching SampleID
try:
    with open(infile, 'r') as fin, open(outfile, 'w') as fout:
        for line in fin:
            line = line.strip()
            if not line:
                continue
            
            # Force the SampleID to match the Gold Standard exactly
            if line.startswith('@SampleID:'):
                fout.write('@SampleID:' + gold_sample_id + '\n')
                
            # Fix the rest of the headers (Remove spaces after colons)
            elif line.startswith('@') and not line.startswith('@@'):
                if ':' in line:
                    key, val = line.split(':', 1)
                    fout.write(key + ':' + val.strip() + '\n')
                else:
                    fout.write(line + '\n')
            
            # Force strict 5-column structure for the data header
            elif line.startswith('@@TAXID'):
                fout.write('@@TAXID\tRANK\tTAXPATH\tTAXPATHSN\tPERCENTAGE\n')
                
            # Keep exactly 5 columns of data for the results
            else:
                parts = line.split('\t')
                fout.write('\t'.join(parts[:5]) + '\n')
except FileNotFoundError:
    print('WARNING: Raw Metalign output not found.')
"
echo " -> Metalign results successfully sanitized and synced to Gold Standard by Python."

echo "[3/3] Executing OPAL Evaluation..."
OPAL_CMD="${ENV_DIR}/bin/python ${ENV_DIR}/bin/opal.py"

$OPAL_CMD \
    -g "$GOLD_STANDARD" \
    -o "$OPAL_OUT_DIR" \
    -l "Metalign_Prediction" \
    -p \
    "$SANITIZED_OUTPUT"

echo "=========================================="
echo " OPAL EVALUATION COMPLETE"
echo " HTML Report & Plots Saved To: ${OPAL_OUT_DIR}"
echo "=========================================="