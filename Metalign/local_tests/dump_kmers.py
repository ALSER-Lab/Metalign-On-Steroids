#!/usr/bin/env python3
"""
Metalign High-Speed K-mer Unpacker (dump_kmers.py)
--------------------------------------------------
Extracts raw k-mers natively from CMash CountEstimator objects into a plain-text 
FASTA file for KMC indexing. Implements a 16MB write buffer and live progress 
heartbeats to eliminate network filesystem I/O freezes on Slurm HPC clusters.
"""

import sys
import os
import time

# Ensure CMash MinHash module can be imported cleanly from your local environment
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))) + "/CMash/CMash")
try:
    import MinHash as MH
except ImportError:
    # Fallback if path manipulation isn't needed inside your active Conda env
    from CMash import MinHash as MH

def dump_kmers_fast(training_database, dump_file):
    if not os.path.exists(training_database):
        print(f"[ERROR] Database not found: {training_database}")
        sys.exit(1)

    print(f" -> Loading CountEstimators from: {training_database}...")
    start_time = time.time()
    
    # Import CEs natively using CMash's exact deserialization method
    CEs = MH.import_multiple_from_single_hdf5(training_database)
    total_ces = len(CEs)
    print(f" -> Successfully loaded {total_ces} genomic sketch objects. Beginning buffered dump...")

    # 16 MB Buffer allocation to saturate network storage bandwidth on Lustre/NFS
    buffer_size = 16 * 1024 * 1024 
    
    i = 0
    with open(dump_file, 'w', buffering=buffer_size) as fid:
        for ce_idx, CE in enumerate(CEs, 1):
            for kmer in CE._kmers:
                # OPTIMIZATION: Combine both writes into a single f-string operation
                fid.write(f">seq{i}\n{kmer}\n")
                i += 1
            
            # Print live console heartbeat every 500 genomes processed
            if ce_idx % 500 == 0 or ce_idx == total_ces:
                elapsed = time.time() - start_time
                rate = ce_idx / max(0.1, elapsed)
                print(f"    ... dumped {ce_idx}/{total_ces} genomes ({((ce_idx/total_ces)*100):.1f}%) | {i:,} total k-mers written | Rate: {rate:.1f} genomes/sec")

    total_time = time.time() - start_time
    final_size_mb = os.path.getsize(dump_file) // (1024 ** 2)
    print(f" -> ASCII dump complete in {total_time:.1f}s! Saved: {dump_file} ({final_size_mb} MB)")

if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python dump_kmers.py <input.h5> <output.fa>")
        sys.exit(1)
    dump_kmers_fast(sys.argv[1], sys.argv[2])