#!/usr/bin/env python3
"""
Metalign High-Speed K-mer Unpacker (dump_kmers.py)
--------------------------------------------------
Streams k-mers straight from the CMash HDF5 sketch database into a plain-text FASTA
file for KMC indexing. Reads ONE sketch group at a time via h5py, so memory stays flat
regardless of how many genomes are in the database (never loads all sketches at once --
this is what makes it safe at 200k+ genomes on memory-capped nodes). Keeps the 16 MB
write buffer and live progress heartbeats for network-filesystem throughput.
"""

import sys
import os
import time
import h5py


def dump_kmers_fast(training_database, dump_file):
    if not os.path.exists(training_database):
        print(f"[ERROR] Database not found: {training_database}")
        sys.exit(1)

    print(f" -> Streaming sketches from: {training_database}...")
    start_time = time.time()

    # 16 MB write buffer to saturate network storage bandwidth on Lustre/NFS.
    buffer_size = 16 * 1024 * 1024

    i = 0
    with h5py.File(training_database, 'r') as h5, \
            open(dump_file, 'w', buffering=buffer_size) as fid:
        if "CountEstimators" not in h5:
            print("[ERROR] HDF5 database has no 'CountEstimators' group.")
            sys.exit(1)

        ce_group = h5["CountEstimators"]
        keys = list(ce_group.keys())
        total_ces = len(keys)
        print(f" -> Found {total_ces} genomic sketches. Beginning streamed dump...")

        for ce_idx, key in enumerate(keys, 1):
            subgrp = ce_group[key]
            if "kmers" not in subgrp:
                continue  # sketch stored without k-mers -- nothing to dump

            # Read ONLY this sketch's k-mers into memory, then release it.
            kmers = subgrp["kmers"][...]
            for kmer in kmers:
                if isinstance(kmer, bytes):
                    kmer = kmer.decode("ascii")
                fid.write(f">seq{i}\n{kmer}\n")
                i += 1
            del kmers  # free before the next sketch (keeps memory flat)

            # Live console heartbeat every 500 genomes.
            if ce_idx % 500 == 0 or ce_idx == total_ces:
                elapsed = time.time() - start_time
                rate = ce_idx / max(0.1, elapsed)
                print(f"    ... dumped {ce_idx}/{total_ces} genomes ({((ce_idx / total_ces) * 100):.1f}%) | {i:,} total k-mers written | Rate: {rate:.1f} genomes/sec")

    total_time = time.time() - start_time
    final_size_mb = os.path.getsize(dump_file) // (1024 ** 2)
    print(f" -> ASCII dump complete in {total_time:.1f}s! Saved: {dump_file} ({final_size_mb} MB)")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python dump_kmers.py <input.h5> <output.fa>")
        sys.exit(1)
    dump_kmers_fast(sys.argv[1], sys.argv[2])
