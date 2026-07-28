#!/bin/bash
set -e

bbmapRandomReads="$BBMAP_PATH"
trainingFiles="training_files.txt"
numThreads=16
cmashBaseName="cmash_db_n1000_k60"
cmashDatabase="${cmashBaseName}.h5"
cmashDump="${cmashBaseName}_dump.fa"
prefilterName="cmash_db_n1000_k60_30-60-10.bf"
bbmapRef='mock_reference.fa'
mockCommunity="mock_community.fa"

echo "========================================================="
echo " Launching Monolithic Python Retraining Driver"
echo "========================================================="

# Execute the new Python engine
python -u "${REPO_DIR}/scripts/metalign_retrain.py" \
  --metalign-dir "$(pwd)" \
  --organism-files "${DATA_DIR}/organism_files" \
  --ref-met-dir "${FINAL_DATA_DIR}" \
  --cmash-root "${ENV_DIR}/lib/python3.8/site-packages/CMash" \
  --scripts-dir "${REPO_DIR}/local_tests"

echo "========================================================="
echo " Generating Mock Community for Validation"
echo "========================================================="

# --- MEDIAN-SAMPLING UPGRADE ---
# Calculate the exact middle line of the sorted manifest to guarantee a healthy genome
TOTAL_FILES=$(wc -l < "${trainingFiles}")
MID_LINE=$(( TOTAL_FILES / 2 ))

# Extract the two median genomes instead of the bottom two
sed -n "${MID_LINE},$(( MID_LINE + 1 ))p" "${trainingFiles}"
rm -f $bbmapRef
sed -n "${MID_LINE},$(( MID_LINE + 1 ))p" "${trainingFiles}" | xargs -I{} zcat {} >> "${bbmapRef}_temp"
# -------------------------------

awk '/^>/ {printf("\n%s\n",$0);next; } { printf("%s",$0);}  END {printf("\n");}' < "${bbmapRef}_temp" | tail -n +2 > "${bbmapRef}"
rm -f "${bbmapRef}_temp"

eval ${bbmapRandomReads} ref=${bbmapRef} out="${mockCommunity}_temp.fa" adderrors=false simplenames=t minlength=250 maxlength=250 maxsnps=0 coverage=20 maxsnps=0 maxinss=0 maxdels=0 maxsubs=0 maxns=0 maxinslen=0 maxdellen=0 maxsublen=0 maxnlen=0 mininslen=0 mindellen=0 minsublen=0 minnlen=0
awk '/^>/ {printf("\n%s\n",$0);next; } { printf("%s",$0);}  END {printf("\n");}' < "${mockCommunity}_temp.fa" | tail -n +2 > "${mockCommunity}"
rm -f "${mockCommunity}_temp.fa"