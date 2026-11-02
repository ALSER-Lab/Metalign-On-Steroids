#!/usr/bin/env python3
"""
Metalign Stage 2: Master Dynamic Retraining Engine
--------------------------------------------------
A zero-Slurm, single-file monolithic orchestrator for high-performance computing clusters. 
Executes greedy multiprocessing for CMash sketch generation, losslessly fuses HDF5 shards 
in-memory via /dev/shm, dynamically scales KMC indexing, and eliminates network filesystem 
I/O latency across massive genomic datasets.
"""

import os
import sys
import glob
import time
import h5py
import numpy as np
import shutil
import argparse
import tempfile
import subprocess
import multiprocessing
from concurrent.futures import ProcessPoolExecutor, as_completed

# =====================================================================
#  PHASE 1: HARDWARE & ENVIRONMENT DETECTION
# =====================================================================

def get_hardware_capacity(user_threads=None):
    """Dynamically determines safe CPU allocation across Standalone hosts or Slurm HPC allocations."""
    if user_threads:
        return user_threads
    
    # Check if spawned inside a Slurm allocation (sbatch/salloc/srun)
    slurm_cpus = os.getenv('SLURM_CPUS_PER_TASK')
    if slurm_cpus:
        print(f"[SYSTEM] Detected Slurm compute allocation: {slurm_cpus} cores.")
        return int(slurm_cpus)
    
    # Guardrail: Catch users executing directly on an HPC login node
    if shutil.which("sbatch") and not os.getenv("SLURM_JOB_ID"):
        print("\n[CRITICAL ERROR] Execution attempted on an HPC login node without a compute allocation!")
        print("Submit this job via 'sbatch' or request an interactive compute node via 'salloc'.")
        sys.exit(1)
        
    # Local fallback (Dedicated Workstation / Laptop)
    system_cores = multiprocessing.cpu_count()
    allocated = max(1, system_cores - 1)  # Polite reserve: leave 1 core for OS/I/O handling
    print(f"[SYSTEM] Detected standalone host. Allocating {allocated} worker cores.")
    return allocated

def run_shell(cmd, description):
    """Executes external subshell commands with strict error trapping, formatting, and timing."""
    print(f" -> Executing: {description}...")
    _t = time.time()
    try:
        subprocess.run(cmd, shell=True, check=True, executable="/bin/bash")
    except subprocess.CalledProcessError:
        print(f"\n[FATAL ERROR] Subprocess failed during: {description}")
        print(f"Command executed: {cmd}")
        sys.exit(1)
    print(f"    ...done in {time.time() - _t:.1f}s ({description})")

def get_available_ram_gb():
    """Dynamically calculates real-time available system RAM in gigabytes."""
    # 1. First choice: psutil (Fastest and most accurate if present in active Conda environment)
    try:
        import psutil
        return psutil.virtual_memory().available / (1024**3)
    except ImportError:
        pass

    # 2. Native Linux Fallback (Direct /proc/meminfo OS query)
    try:
        with open('/proc/meminfo', 'r') as f:
            for line in f:
                if line.startswith('MemAvailable:'):
                    return int(line.split()[1]) / (1024 * 1024)
    except Exception:
        pass

    # Failsafe: Return generous ceiling if OS query fails to prevent arbitrary locking
    return 999.0

def get_total_ram_gb():
    """Total physical RAM in GB (used to scale safety thresholds to the host)."""
    try:
        import psutil
        return psutil.virtual_memory().total / (1024**3)
    except ImportError:
        pass
    try:
        with open('/proc/meminfo', 'r') as f:
            for line in f:
                if line.startswith('MemTotal:'):
                    return int(line.split()[1]) / (1024 * 1024)
    except Exception:
        pass
    return 8.0

def _read_int_file(path):
    """Read a file containing a single integer; return None on any problem or non-numeric."""
    try:
        with open(path) as f:
            val = f.read().strip()
        return int(val) if val.isdigit() else None
    except Exception:
        return None

def get_cgroup_avail_bytes():
    """
    Best-effort headroom (bytes) left inside THIS process's cgroup memory limit.

    Returns None when there is no finite limit (a typical standalone machine), so callers
    can fall back to node memory. Handles both cgroup v2 (memory.max / memory.current) and
    cgroup v1 (memory.limit_in_bytes / memory.usage_in_bytes). This is what lets the
    prefilter respect a Slurm/container --mem cap that node-level MemAvailable can't see.
    """
    try:
        with open("/proc/self/cgroup") as f:
            lines = f.read().splitlines()
    except Exception:
        return None

    # cgroup v2: a single unified line "0::<path>"
    for ln in lines:
        parts = ln.split(":")
        if len(parts) == 3 and parts[1] == "":
            base = "/sys/fs/cgroup" + parts[2]
            lim = _read_int_file(os.path.join(base, "memory.max"))  # None if "max"
            cur = _read_int_file(os.path.join(base, "memory.current"))
            if lim is not None and cur is not None and lim < (1 << 62):
                return max(0, lim - cur)

    # cgroup v1: controller list contains "memory"
    for ln in lines:
        parts = ln.split(":")
        if len(parts) == 3 and "memory" in parts[1].split(","):
            base = "/sys/fs/cgroup/memory" + parts[2]
            lim = _read_int_file(os.path.join(base, "memory.limit_in_bytes"))
            cur = _read_int_file(os.path.join(base, "memory.usage_in_bytes"))
            # A near-INT64 limit means "unlimited"; ignore it.
            if lim is not None and cur is not None and lim < (1 << 62):
                return max(0, lim - cur)
    return None

def get_slurm_mem_gb():
    """
    Memory (GB) allocated to this Slurm step, if any. This is the *reliable* HPC signal
    when cgroup files are unreadable (many clusters restrict them). Handles both --mem
    (SLURM_MEM_PER_NODE) and --mem-per-cpu (SLURM_MEM_PER_CPU x allocated CPUs).
    """
    m = os.getenv("SLURM_MEM_PER_NODE")
    if m and m.isdigit():
        return int(m) / 1024.0  # MB -> GB
    mpc = os.getenv("SLURM_MEM_PER_CPU")
    if mpc and mpc.isdigit():
        cpus = os.getenv("SLURM_CPUS_PER_TASK") or os.getenv("SLURM_JOB_CPUS_PER_NODE") or "1"
        # SLURM_JOB_CPUS_PER_NODE may look like "64" or "64(x2)"; take the leading integer.
        num = ""
        for ch in str(cpus):
            if ch.isdigit():
                num += ch
            else:
                break
        if num:
            return int(mpc) * int(num) / 1024.0
    return None

def get_memory_budget_gb():
    """
    Usable RAM in GB = min of every reliable signal we can find: node-available memory,
    cgroup headroom, and the Slurm step allocation. Taking the min keeps us safe under an
    HPC --mem cap (which node-level free memory can't see) while still working on a plain
    standalone host (where only node memory is known).
    """
    candidates = [get_available_ram_gb()]
    cg = get_cgroup_avail_bytes()
    if cg is not None:
        candidates.append(cg / (1024**3))
    sl = get_slurm_mem_gb()
    if sl is not None:
        candidates.append(sl)
    return min(candidates)

def _ram_floor_gb():
    """
    Adaptive low-memory guard for the worker wait-loops. Keeps the 5 GB floor on big HPC
    hosts but scales down on small standalone machines so the guard can never deadlock
    (e.g. an 8 GB laptop would use a ~0.8 GB floor instead of waiting forever for 5 GB).
    """
    return min(5.0, max(0.5, get_total_ram_gb() * 0.1))

# =====================================================================
#  PHASE 2: GREEDY PARALLEL WORKERS & STORAGE ROUTING
# =====================================================================

def get_linux_shard_dir(base_metalign_dir):
    """
    Routes CMash intermediate HDF5 sketch files directly to physical system RAM (/dev/shm) 
    to eliminate network disk-I/O latency and swap-thrashing on Lustre/NFS filesystems.
    """
    shm_path = "/dev/shm"
    if os.path.exists(shm_path) and os.access(shm_path, os.W_OK):
        free_bytes = shutil.disk_usage(shm_path).free
        if free_bytes > (2 * 1024 ** 3):  # 2 GB safety guardrail
            ram_dir = tempfile.mkdtemp(prefix="metalign_shards_", dir=shm_path)
            print(f"[SYSTEM] Linux RAM disk active ({free_bytes // (1024**2)} MB free physical RAM): {ram_dir}")
            return ram_dir, True
            
    fallback_dir = os.path.join(base_metalign_dir, "cmash_db_shards")
    os.makedirs(fallback_dir, exist_ok=True)
    print(f"[SYSTEM] Defaulting to standard disk storage for shards: {fallback_dir}")
    return fallback_dir, False

def pick_scratch(needed_bytes):
    """
    Choose a directory for a transient file: /dev/shm (RAM) when it comfortably holds
    `needed_bytes`, otherwise the standard on-disk temp dir. Adaptive and infra-independent
    -- fast where a RAM disk exists and fits, correct everywhere else. Returns (dir, in_ram).

    Crucially, /dev/shm is tmpfs (RAM), so what it holds is charged to this job's cgroup.
    `shutil.disk_usage` reports node-level free space, which ignores a Slurm/container --mem
    cap -- so we ALSO require the file to fit within a safe fraction of the memory budget.
    That keeps a big transient off the RAM disk on a tight allocation (it goes to disk),
    while still using RAM freely on a roomy one.
    """
    if os.path.isdir("/dev/shm") and os.access("/dev/shm", os.W_OK):
        try:
            budget_bytes = get_memory_budget_gb() * (1024 ** 3)
            shm_free = shutil.disk_usage("/dev/shm").free
            if shm_free > int(needed_bytes * 1.3) and needed_bytes < 0.40 * budget_bytes:
                return "/dev/shm", True
        except OSError:
            pass
    return tempfile.gettempdir(), False

def sketch_genome_chunk(args):
    """
    Worker task operating on a CHUNK of genomes rather than a single file.
    Each worker invokes MakeStreamingDNADatabase.py exactly ONCE for its whole chunk,
    so the heavy CMash/khmer imports (which dominated the old per-genome design) are
    paid ~num_workers times instead of once per genome. CMash sketches every file in
    the chunk sequentially inside that single process, writing one multi-genome shard.
    """
    chunk_genomes, chunk_idx, shard_dir = args

    # --- DYNAMIC RAM SAFETY GATE ---
    # Pause the worker while free physical memory is under an adaptive floor (5 GB on big
    # HPC hosts, scaled down on small standalone machines so it can never deadlock).
    _floor = _ram_floor_gb()
    while get_available_ram_gb() < _floor:
        time.sleep(3)
    # -------------------------------

    fd, chunk_manifest = tempfile.mkstemp(suffix=".manifest", text=True)
    with os.fdopen(fd, 'w') as f:
        f.write("\n".join(chunk_genomes) + "\n")

    out_h5 = os.path.join(shard_dir, f"cmash_db.part_chunk_{chunk_idx:05d}.h5")

    # -t 1: keep each worker single-threaded; parallelism comes from the outer pool
    # (num_chunks == cores), so we avoid oversubscribing the CPU.
    cmd = (
        f"MakeStreamingDNADatabase.py "
        f"{chunk_manifest} {out_h5} -n 1000 -k 60 -t 1"
    )

    try:
        subprocess.run(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        os.remove(chunk_manifest)

        if not os.path.exists(out_h5):
            print(f"\n[SILENT FAILURE] CMash exited cleanly but produced no shard for chunk {chunk_idx} ({len(chunk_genomes)} genomes)")
            return (False, chunk_idx, len(chunk_genomes), None)

        return (True, chunk_idx, len(chunk_genomes), out_h5)
    except Exception as e:
        if os.path.exists(chunk_manifest):
            os.remove(chunk_manifest)
        print(f"\n[WORKER CRASH] Unhandled exception on chunk {chunk_idx}: {str(e)}")
        return (False, chunk_idx, len(chunk_genomes), None)

# =====================================================================
#  PHASE 3: INLINED HDF5 FUSION
# =====================================================================

def fuse_h5_shards(shard_dir, output_filepath):
    """Losslessly fuses distributed CMash group-based shards into a monolithic master database."""
    shards = sorted(glob.glob(os.path.join(shard_dir, "*.h5")))
    if not shards:
        raise FileNotFoundError(f"No CMash .h5 shards located inside {shard_dir}")

    print(f" -> Fusing {len(shards)} HDF5 shards into monolithic master database...")

    with h5py.File(output_filepath, "w") as master_db:
        master_ce = master_db.create_group("CountEstimators")
        
        # Inherit global mathematical attributes (k=60, n=1000) from lead shard
        with h5py.File(shards[0], "r") as lead:
            for k, v in lead.attrs.items():
                master_db.attrs[k] = v

        cataloged = set()
        for filepath in shards:
            with h5py.File(filepath, "r") as sub:
                if "CountEstimators" not in sub:
                    raise KeyError(f"Corrupted shard detected {filepath}: missing /CountEstimators group")
                
                for ref_key in sub["CountEstimators"].keys():
                    if ref_key in cataloged:
                        continue  # Protect against duplicate accession collisions across subshards
                    
                    src_group = sub["CountEstimators"][ref_key]
                    sub.copy(src_group, master_ce, name=ref_key)
                    cataloged.add(ref_key)

    print(f" -> Fusion complete. Master DB compiled ({len(cataloged)} organism sketches).")

# =====================================================================
#  PHASE 3b: PARALLEL BLOOM PREFILTER (drop-in for MakeStreamingPrefilter.py)
# =====================================================================

def _prefilter_shard_worker(args):
    """
    Builds one PARTIAL Bloom-filter prefilter over a contiguous slice of TST key-IDs.

    The worker mmaps the TST itself and reconstructs only its assigned keys via
    ``restore_key(id)`` -- so no giant key list is held in the parent or shipped over the
    pipe (keeps memory tiny, which matters on standalone hosts). Every shard is built with
    the *same* (num_elements, fp, ignore_case) as the single-threaded CMash builder, so all
    shard .bf files share an identical bit-array size and identical (deterministic murmur)
    hashing. Because a Bloom insert only sets bits, the OR of the shards equals the exact
    bit array CMash would produce in one pass -- bit-identical, not merely equivalent.
    """
    tst_file, id_start, id_end, k_range, num_elements, shard_path = args

    # RAM safety gate: adaptive floor (never deadlocks on small machines).
    _floor = _ram_floor_gb()
    while get_available_ram_gb() < _floor:
        time.sleep(3)

    import marisa_trie as mt
    import khmer
    from hydra import WritingBloomFilter

    # mmap() (NOT load()) is critical: load() reads the whole trie into THIS process's RAM,
    # so N workers would hold N private copies. mmap() shares one read-only mapping across
    # all workers, keeping per-worker memory tiny.
    tree = mt.Trie()
    tree.mmap(tst_file)

    bf = WritingBloomFilter(num_elements, 0.01, ignore_case=True, filename=shard_path)
    for kid in range(id_start, id_end):
        kmer = tree.restore_key(kid).split('x')[0]  # strip CMash location metadata
        for ksize in k_range:
            sub = kmer[0:ksize]
            bf.add(sub)
            bf.add(khmer.reverse_complement(sub))
    bf.close()  # fdatasync_on_close flushes the full bit array to disk
    return shard_path


def build_prefilter_parallel(tst_file, out_bf, k_range, cores, mem_fraction=0.70, force_disk=False):
    """
    Drop-in parallel replacement for CMash's single-threaded MakeStreamingPrefilter.py.

    Partitions the TST key-ID space across memory-capped workers, builds one partial Bloom
    filter each, then OR-merges the raw mmap bit arrays into the final prefilter and writes
    the matching hydra ``.desc`` sidecar. Output is bit-identical to the serial CMash
    builder (validate with: cmp <ours>.bf <cmash-built>.bf).

    Runs on HPC and standalone alike: the concurrent-shard count is capped to fit the
    memory budget (respecting any cgroup/Slurm --mem limit), and scratch spills to disk
    when /dev/shm is too small.

    `mem_fraction` and `force_disk` let the caller step *down* on retry (the OOM-degrade
    ladder in main): a smaller fraction runs fewer concurrent filters, and force_disk keeps
    the full-size partials off the RAM disk entirely.
    """
    import marisa_trie as mt

    if not os.path.exists(tst_file):
        raise FileNotFoundError(f"TST file not found for prefilter: {tst_file}")

    tree = mt.Trie()
    tree.mmap(tst_file)  # shared read-only map; just need len() here
    total = len(tree)  # number of keys, without materializing them
    if total == 0:
        raise RuntimeError("Prefilter: TST contains no keys.")

    # EXACT sizing from CMash.Query.Create.create_BF_prefilter (fudge factor of 5).
    num_elements = total * len(k_range) * 5
    # hydra uses ~10 bits/element at fp=0.01 (empirically 1.25 B/elem); +margin for safety.
    filter_bytes = int(num_elements * 1.30)

    # --- Memory-aware concurrency: cap #concurrent full-size filters to fit the budget. ---
    # Each live shard costs one full-size partial filter (in scratch) plus ~256 MB of worker
    # slack. Use `mem_fraction` of the budget for concurrent shards, leaving room for the
    # merge accumulator, the numpy read buffer, and OS/other-phase overhead. An explicit env
    # override (METALIGN_PREFILTER_SHARDS) always wins for users who know their host.
    budget_bytes = get_memory_budget_gb() * (1024**3)
    per_shard_bytes = filter_bytes + (256 << 20)
    max_by_mem = max(1, int((budget_bytes * mem_fraction) // per_shard_bytes))
    env_shards = os.getenv("METALIGN_PREFILTER_SHARDS")
    if env_shards and env_shards.isdigit() and int(env_shards) > 0:
        n_shards = max(1, min(int(env_shards), int(cores), total))
    else:
        n_shards = max(1, min(int(cores), total, max_by_mem))

    # --- RAM-pin the prefilter scratch (standalone AND cluster): each shard's Bloom filter is
    #     an mmap on the scratch dir, and random bit-sets to a DISK-backed mmap thrash via
    #     writeback -- slow on local /tmp, catastrophic on a network FS (BeeGFS/Lustre). Under
    #     Slurm you don't control which node (hence which /tmp) you land on, so pin scratch to
    #     /dev/shm, which is ALWAYS local RAM -> node-independent, fast everywhere. Cap the
    #     concurrent shard count to what /dev/shm holds; `max_by_mem` above already bounds it by
    #     the Slurm/cgroup budget, so this never OOMs. If /dev/shm can't hold even one full-size
    #     partial, fall through to the on-disk path below (original behavior). Skipped when the
    #     user pinned METALIGN_PREFILTER_SHARDS or on an OOM-degrade retry (force_disk). ---
    if not force_disk and not (env_shards and env_shards.isdigit()):
        try:
            if os.path.isdir("/dev/shm") and os.access("/dev/shm", os.W_OK):
                shm_cap = int(shutil.disk_usage("/dev/shm").free / (filter_bytes * 1.3))
                if shm_cap >= 1:
                    n_shards = max(1, min(n_shards, shm_cap))
        except OSError:
            pass

    # --- Scratch routing: prefer /dev/shm, but only if it can hold the partials (and the
    #     caller hasn't forced disk on an OOM-degrade retry). ---
    needed_scratch = filter_bytes * n_shards
    pf_base = tempfile.gettempdir()
    if not force_disk and os.path.isdir("/dev/shm") and os.access("/dev/shm", os.W_OK):
        try:
            if shutil.disk_usage("/dev/shm").free > int(needed_scratch * 1.3):
                pf_base = "/dev/shm"
        except OSError:
            pass
    pf_dir = tempfile.mkdtemp(prefix="metalign_prefilter_", dir=pf_base)

    print(f" -> Prefilter: {total:,} TST keys | num_elements={num_elements:,} | "
          f"~{filter_bytes / (1024**2):.0f} MB/shard | budget {budget_bytes / (1024**3):.0f} GB | "
          f"{n_shards} shards (cores={int(cores)}, mem-cap={max_by_mem}, frac={mem_fraction}) | scratch={pf_base}")

    # Partition the key-ID space [0, total) into n_shards contiguous ranges (order is
    # irrelevant -- a Bloom union is commutative).
    step = (total + n_shards - 1) // n_shards
    payloads = []
    for i in range(n_shards):
        s, e = i * step, min((i + 1) * step, total)
        if s >= e:
            continue
        payloads.append((tst_file, s, e, k_range, num_elements,
                         os.path.join(pf_dir, f"prefilter.part_{i:05d}.bf")))

    acc = None
    try:
        with ProcessPoolExecutor(max_workers=n_shards) as pool:
            futures = {pool.submit(_prefilter_shard_worker, p): p[5] for p in payloads}
            merged = 0
            for future in as_completed(futures):
                shard_path = future.result()
                # Stream-merge each shard as it finishes, then delete it, to keep peak
                # scratch bounded at roughly n_shards * filter_bytes.
                arr = np.fromfile(shard_path, dtype=np.uint8)
                if acc is None:
                    acc = arr
                elif arr.size != acc.size:
                    raise RuntimeError(f"Prefilter shard size mismatch: {arr.size} vs {acc.size}")
                else:
                    acc |= arr
                os.remove(shard_path)
                if os.path.exists(shard_path + ".desc"):
                    os.remove(shard_path + ".desc")
                merged += 1
                print(f"   ... prefilter shard {merged}/{len(payloads)} merged")

        if acc is None:
            raise RuntimeError("Prefilter produced no shards (empty TST?)")

        acc.tofile(out_bf)
        # hydra reads BF metadata from this external sidecar (num_elements, fp, ignore_case).
        with open(out_bf + ".desc", "w") as fh:
            fh.write(f"{num_elements}\n")
            fh.write(f"{0.01:0.8f}\n")
            fh.write("1\n")  # ignore_case=True
        print(f" -> Prefilter written: {out_bf} ({acc.size:,} bytes)")
    finally:
        shutil.rmtree(pf_dir, ignore_errors=True)

# =====================================================================
#  MASTER TIMELINE & EXECUTION DRIVER
# =====================================================================

def main():
    parser = argparse.ArgumentParser(description="Metalign Monolithic Retraining Driver")
    parser.add_argument("--metalign-dir", required=True, help="Root Metalign working directory")
    parser.add_argument("--organism-files", required=True, help="Absolute path containing source *.fna.gz genomes")
    parser.add_argument("--ref-met-dir", required=True, help="Path to reference Metalign directory containing db_info.txt")
    parser.add_argument("--cmash-root", required=True, help="Path to CMash library installation")
    parser.add_argument("--scripts-dir", required=True, help="Path containing external helpers (e.g., local_tests)")
    parser.add_argument("--threads", type=int, default=None, help="Force explicit CPU core count allocation")
    args = parser.parse_args()

    os.chdir(args.metalign_dir)
    t_engine = time.time()
    cores = get_hardware_capacity(args.threads)

    print("\n" + "="*65)
    print("  METALIGN PIPELINE: STAGE 2 DYNAMIC RETRAINING ENGINE")
    print("="*65)

    # -------------------------------------------------------------
    # 1. SYMLINK BRIDGE & HIGH-SPEED BLOCK SCANNING
    # -------------------------------------------------------------
    # Create a 0-byte symlink bridge to avoid copying 30GB+ of datasets while guaranteeing 
    # that CMash records clean, portable relative paths (organism_files/...) into the database.
    local_org_dir = "organism_files"
    abs_source = os.path.abspath(args.organism_files)
    abs_local = os.path.abspath(local_org_dir)
    
    if abs_local != abs_source:
        if os.path.exists(abs_local) or os.path.islink(abs_local):
            if os.path.islink(abs_local):
                os.unlink(abs_local)
            else:
                print(f"[WARNING] Existing physical directory found at {abs_local}. Using existing directory.")
        if not os.path.exists(abs_local):
            os.symlink(abs_source, abs_local)
            print(f"[SYSTEM] Created 0-byte symlink bridge: {abs_local} -> {abs_source}")

    # OPTIMIZATION 1: High-Speed Recursive Block Scan + LPT Sorting
    # Eliminates network filesystem metadata storms by leveraging os.walk inode caching.
    print(f"\n[PHASE 1] Scanning {local_org_dir} using high-speed block reads...")
    t_scan = time.time()
    entries = []
    for root, _, files in os.walk(local_org_dir):
        for file in files:
            if file.endswith(".fna.gz"):
                full_path = os.path.join(root, file)
                entries.append((full_path, os.path.getsize(full_path)))

    if not entries:
        print(f"[FATAL ERROR] Zero .fna.gz files discovered in: {local_org_dir}")
        sys.exit(1)
        
    # LPT Sort: Longest Processing Time first (largest file sizes descending)
    # Perfectly balances multi-core workload by feeding heaviest eukaryotic genomes to workers first.
    entries.sort(key=lambda x: x[1], reverse=True)
    genomes = [path for path, _ in entries]
    print(f" -> Scan + LPT sort completed in {time.time() - t_scan:.1f}s.")
        
    print(f"[PHASE 1] Discovered and LPT-sorted {len(genomes)} reference genomes.")
    
    manifest_path = "training_files.txt"
    with open(manifest_path, 'w') as f:
        f.write("\n".join(genomes) + "\n")

    # Extract taxonomy mappings using clean relative paths.
    # OPTIMIZATION: the old serial `for f in *.fna.gz` loop decompressed every genome on a
    # single core (a major hidden bottleneck). Here xargs fans the zcat|grep header scan
    # across all cores. Each worker writes its accessions to a private per-genome file in a
    # local-scratch temp dir (avoids the data corruption that concurrent `>>` appends to one
    # file would cause), then everything is concatenated for a single taxonomy grep.
    tax_extraction = f"""
    rm -f db_info.txt headers.tmp
    TAXTMP=$(mktemp -d)
    trap 'rm -rf "$TAXTMP"' EXIT
    find -L organism_files -maxdepth 1 -type f -name '*.fna.gz' -print0 \\
        | xargs -0 -P {cores} -I{{}} sh -c 'zcat "$1" | grep "^>" | cut -d" " -f1 | tr -d ">" > "$2/$(basename "$1").hdr"' _ {{}} "$TAXTMP"
    find "$TAXTMP" -type f -name '*.hdr' -print0 | xargs -0 cat > headers.tmp
    LC_ALL=C grep -F -w -f headers.tmp {args.ref_met_dir}/db_info.txt > db_info.txt
    """
    run_shell(tax_extraction, "Harvesting NCBI Accessions & Taxonomy Mapping (parallel)")

    # -------------------------------------------------------------
    # 2. DISTRIBUTED CMASH SKETCHING (GREEDY MULTIPROCESSING POOL)
    # -------------------------------------------------------------
    # OPTIMIZATION 2: RAM Disk Storage Routing
    shards_dir, is_in_ram = get_linux_shard_dir(args.metalign_dir)
    os.makedirs(shards_dir, exist_ok=True)

    # OPTIMIZATION 2b: CHUNKED WORK DISTRIBUTION
    # Split the genomes into ~cores chunks so MakeStreamingDNADatabase.py is launched
    # ~cores times total instead of once per genome. This eliminates ~18k redundant
    # Python-interpreter startups + CMash/khmer imports, which previously dominated Phase 2
    # (measured ~6s/genome, almost all of it process/import overhead). Genomes are already
    # LPT-sorted (largest first); round-robin dealing spreads the big genomes evenly across
    # chunks so every worker ends up with a balanced total workload.
    num_chunks = min(int(cores), len(genomes))
    chunks = [[] for _ in range(num_chunks)]
    for idx, genome in enumerate(genomes):
        chunks[idx % num_chunks].append(genome)

    worker_payload = [(chunk, ci, shards_dir) for ci, chunk in enumerate(chunks) if chunk]
    failed_sketches = []
    done_genomes = 0

    print(f"\n[PHASE 2] Unleashing Multiprocessing Pool: {len(genomes)} genomes across "
          f"{len(worker_payload)} chunks on {cores} worker cores...")
    t0 = time.time()

    with ProcessPoolExecutor(max_workers=int(cores)) as pool:
        future_to_chunk = {pool.submit(sketch_genome_chunk, p): p[1] for p in worker_payload}

        for future in as_completed(future_to_chunk):
            success, chunk_idx, chunk_size, _ = future.result()
            done_genomes += chunk_size
            if not success:
                # Whole chunk failed; record its genomes for the retry log.
                failed_sketches.extend(chunks[chunk_idx])

            # Console heartbeat per completed chunk (prevents Slurm log freeze illusions).
            print(f"   ... chunk {chunk_idx} done | {done_genomes}/{len(genomes)} genomes "
                  f"sketched ({(done_genomes / len(genomes)) * 100:.1f}%)")

    print(f" -> Sketching finished in {(time.time() - t0):.2f}s.")

    if failed_sketches:
        print(f"[WARNING] {len(failed_sketches)} genomes threw errors during sketching. Exported to failed_sketches.log")
        with open("failed_sketches.log", "w") as err_log:
            err_log.write("\n".join(failed_sketches) + "\n")

    # -------------------------------------------------------------
    # 3. DATABASE FUSION & INDEX ASSEMBLY
    # -------------------------------------------------------------
    print(f"\n[PHASE 3] Compiling Master Indices & Lookup Tables...")
    
    db_base = "cmash_db_n1000_k60"
    master_h5 = f"{db_base}.h5"
    dump_fasta = f"{db_base}_dump.fa"
    prefilter_bf = f"{db_base}_30-60-10.bf"

    # A. Inlined HDF5 Fusion
    # HARDENING: fusion writes ~200k small HDF5 groups into the master file. On a contended
    # shared filesystem that meltdown once cost 4.8 h (Run 15). So we build the master in
    # /dev/shm (RAM) when it fits -- contention-immune -- then move it to disk as ONE
    # sequential copy. Falls back to writing straight to disk when the RAM disk is too small.
    t_fuse = time.time()
    try:
        shard_bytes = sum(os.path.getsize(p) for p in glob.glob(os.path.join(shards_dir, "*.h5")))
    except OSError:
        shard_bytes = 0
    fuse_scratch, fuse_in_ram = pick_scratch(shard_bytes)
    if fuse_in_ram:
        tmp_master = os.path.join(fuse_scratch, f".fuse_{os.getpid()}_{master_h5}")
        fuse_h5_shards(shards_dir, tmp_master)
        print(f" -> Moving master DB from RAM disk to {master_h5}...")
        shutil.move(tmp_master, master_h5)  # single sequential shm->disk copy
    else:
        fuse_h5_shards(shards_dir, master_h5)
    print(f" -> Fusion completed in {time.time() - t_fuse:.1f}s.")

    # Free the sketch shard set NOW, not at process exit. On a RAM disk it is tens of GB of
    # /dev/shm; leaving it resident through the TST build and the (memory-heavy) prefilter
    # starves them -- on a single ~128 GB node it evicts the mmap'd TST from page cache and
    # forces prefilter scratch off /dev/shm onto disk, which was the standalone slowdown.
    # This does NOT touch build_prefilter_parallel, so the big-RAM cluster path is unchanged
    # (it just frees shm a little earlier); the exit-time purge below then no-ops.
    if is_in_ram and os.path.isdir(shards_dir):
        shutil.rmtree(shards_dir, ignore_errors=True)
        print(f" -> Reclaimed RAM disk after fusion: purged sketch shards ({shards_dir}).")

    # B. Finalize TST (Self-Healing Generation via PATH resolution)
    dump_tst_script = os.path.join(args.scripts_dir, "MakeStreamingDNADatabase_DumpTST.py")
    orig_script = shutil.which("MakeStreamingDNADatabase.py")
    
    if not orig_script:
        print("\n[FATAL ERROR] MakeStreamingDNADatabase.py not found in active Conda PATH!")
        sys.exit(1)
    
    # Replicate developer TST dump modification dynamically. This variant reuses the already
    # built .h5, so it comments out the sketching block (lines 77-90). We ALSO comment out any
    # line that references `genome_sketches`: if the CMash file carries the optional
    # `del genome_sketches` memory patch (added just past that range), leaving its `del` live
    # would raise UnboundLocalError here, since the assignment above is now commented out. This
    # makes DumpTST generation robust whether or not the CMash install is patched.
    with open(orig_script, 'r') as f_in, open(dump_tst_script, 'w') as f_out:
        for i, line in enumerate(f_in):
            if (76 <= i <= 89) or ('genome_sketches' in line):  # 0-indexed lines 77-90
                f_out.write(f"# {line}")
            else:
                f_out.write(line)
                
    run_shell(
        f"python {dump_tst_script} {manifest_path} {master_h5} -n 1000 -k 60 -t {cores} -v",
        "Finalizing CMash Ternary Search Tree (TST)"
    )

    # C. Probabilistic Prefilter (PARALLELIZED)
    # Replaces single-threaded CMash MakeStreamingPrefilter.py (~12 min) with a sharded
    # build + bitwise-OR merge. Safe because hydra keeps BF metadata in an external .desc
    # sidecar and the .bf is a headerless bit array, so identical-param shards OR-merge into
    # a bit-identical filter. k-range "30-60-10" == [30, 40, 50, 60]. The .tst was written
    # by the DumpTST step above as "{db_base}.tst".
    tst_file = f"{db_base}.tst"
    prefilter_k_range = list(range(30, 61, 10))
    t_pf = time.time()
    print(" -> Executing: Generating Probabilistic Bloom Prefilter (.bf) [parallel]...")
    # OOM-DEGRADE LADDER: an OOM kills a worker as an uncatchable SIGKILL -> BrokenProcessPool.
    # We can't catch it inside the worker, but the (small) parent survives and retries with a
    # smaller footprint: fewer concurrent full-size filters + partials forced onto disk. Each
    # rung uses less memory; if even 1-shard-on-disk fails, we fall back to serial CMash.
    prefilter_ok = False
    ladder = [
        dict(mem_fraction=0.70, force_disk=False),  # fast path (RAM disk)
        dict(mem_fraction=0.45, force_disk=True),   # fewer shards, on disk
        dict(mem_fraction=0.25, force_disk=True),
        dict(mem_fraction=0.10, force_disk=True),   # ~1 shard, on disk
    ]
    for attempt, opts in enumerate(ladder, 1):
        try:
            build_prefilter_parallel(tst_file, prefilter_bf, prefilter_k_range, cores, **opts)
            prefilter_ok = True
            print(f"    ...done in {time.time() - t_pf:.1f}s (Bloom Prefilter, attempt {attempt}/{len(ladder)})")
            break
        except Exception as e:
            print(f" -> [WARN] Prefilter attempt {attempt}/{len(ladder)} failed "
                  f"({type(e).__name__}: {e}).")
            if attempt < len(ladder):
                print(" -> Retrying with fewer concurrent shards + on-disk scratch...")

    if not prefilter_ok:
        # Last resort: single-threaded CMash tool -- slow (~12 min) but battle-tested.
        print(" -> All parallel attempts exhausted. Falling back to serial MakeStreamingPrefilter.py...")
        run_shell(
            f"MakeStreamingPrefilter.py {master_h5} {prefilter_bf} 30-60-10",
            "Generating Probabilistic Bloom Prefilter (.bf) [serial fallback]"
        )

    # D. Unpack K-mers (streaming dump_kmers.py). HARDENING: route the transient ~15 GB ASCII
    # dump through /dev/shm when it fits, so both the dump write and the KMC read stay off a
    # contended shared filesystem. Falls back to disk automatically when the RAM disk is small.
    dump_est = len(genomes) * 80 * 1024   # ~73 KB/genome measured, + margin
    dump_dir, dump_in_ram = pick_scratch(dump_est)
    dump_fasta_path = os.path.join(dump_dir, dump_fasta)
    run_shell(
        f"python {args.scripts_dir}/dump_kmers.py {master_h5} {dump_fasta_path}",
        "Unpacking 60-mers to raw ASCII FASTA via dump_kmers.py"
    )

    # OPTIMIZATION 4: KMC Memory Scaling & Scratch Routing
    # Use the BUDGET (min of node RAM, cgroup, Slurm --mem), NOT node-level free RAM -- else
    # KMC could be told to use more than the cgroup allows and get OOM-killed. KMC is an
    # external-memory algorithm: given a smaller ceiling, it spills to disk instead of dying.
    budget_ram_gb = get_memory_budget_gb()
    kmc_ram_flag = f"-m{max(4, int(budget_ram_gb * 0.7))}"
    kmc_tmp_dir = os.getenv("SLURM_TMPDIR", tempfile.gettempdir())

    print(f" -> Configuring KMC: Allocating {kmc_ram_flag.replace('-m','')}GB RAM | Local Scratch: {kmc_tmp_dir}")

    # E. KMC Binary Indexing
    run_shell(
        f"kmc -v -k60 -fa -ci0 -cs3 {kmc_ram_flag} -t{cores} -jlogsample {dump_fasta_path} {db_base}_dump {kmc_tmp_dir}",
        "Compiling High-Speed Binary K-mer Lookup Tables (KMC)"
    )

    # -------------------------------------------------------------
    # 4. AUTOMATED STORAGE & RAM DISK CLEANUP
    # -------------------------------------------------------------
    # Purge intermediate ASCII text dump immediately to reclaim 15-40 GB (RAM or disk)
    if os.path.exists(dump_fasta_path):
        os.remove(dump_fasta_path)
        print(f" -> Reclaimed storage space: Deleted intermediate ASCII dump ({dump_fasta_path})")
        
    # If shards were written to physical RAM (/dev/shm), wipe memory clean before process exit
    if is_in_ram and os.path.exists(shards_dir):
        shutil.rmtree(shards_dir, ignore_errors=True)
        print(f" -> Reclaimed physical memory: Purged temporary RAM disk ({shards_dir})")

    _total = time.time() - t_engine
    print("\n" + "="*65)
    print("  STAGE 2 RETRAINING PIPELINE COMPLETED SUCCESSFULLY")
    print(f"  Total engine wall time: {_total:.1f}s ({_total / 60:.1f} min)")
    print("="*65 + "\n")

if __name__ == "__main__":
    main()