#! /usr/bin/env python
import argparse, gzip, os, subprocess, sys, time
from concurrent.futures import ProcessPoolExecutor, as_completed


start = time.time()  # start a program timer
RANKS = ['superkingdom', 'phylum', 'class', 'order', 'family', 'genus', 'species', 'strain']


def echo(msg, verbose):
	if not verbose:  # only print if args.verbose flag was used
		return
	global start
	seconds = time.time() - start
	m, s = divmod(seconds, 60)
	h, m = divmod(m, 60)
	hms = "%02d:%02d:%02d" % (h, m, s)
	print('['+hms+'] ' + msg)


def profile_parseargs():  # handle user arguments
	parser = argparse.ArgumentParser(description='Compute abundance estimations for species in a sample.')
	parser.add_argument('infiles', nargs='+', help='sam or reads file(s) (space-delimited if multiple). Required.')
	parser.add_argument('data', help='Path to data/ directory with the files from setup_data.sh')
	parser.add_argument('--db', default='NONE', help='Path to database from select_db.py. Required if read files given')
	parser.add_argument('--dbinfo', default='AUTO', help='Location of db_info file. Default: data/db_info.txt')
	parser.add_argument('--input_type', default='AUTO', choices=['fastq', 'fasta', 'sam', 'AUTO'],
		help='Type of input file (fastq/fasta/sam). Default: try to automatically determine')
	parser.add_argument('--length_normalize', action='store_true', help='Normalize abundances by genome length.')
	parser.add_argument('--low_mem', action='store_true',
		help='Run in low memory mode, with inexact multimapped processing.')
	parser.add_argument('--min_abundance', type=float, default=10**-4,
		help='Minimum abundance for a taxa to be included in the results. Default: 10^(-4).')
	parser.add_argument('--rank_renormalize', action='store_true',
		help='Renormalize abundances to 100 pct. at each rank, e.g if an organism has a species but not genus label.')
	parser.add_argument('--output', default='abundances.tsv', help='Output abundances file. Default: abundances.txt')
	parser.add_argument('--pct_id', type=float, default=0.5,
		help='Minimum percent identity from reference to count a hit.')
	parser.add_argument('--no_quantify_unmapped', action='store_true',
		help='Do not factor in unmapped reads in abundance estimation.')
	parser.add_argument('--read_cutoff', type=int, default=1, help='Number of reads to count an organism as present.')
	parser.add_argument('--sampleID', default='NONE', help='Sample ID for output. Defaults to input file name(s).')
	parser.add_argument('--threads', type=int, default=4, help='Number of compute threads for Minimap2. Default: 4')
	parser.add_argument('--verbose', action='store_true', help='Print verbose output.')
	args = parser.parse_args()
	return args


# Given a taxonomic lineage, get the rank of the taxid
def get_taxid_rank(taxlin):
	# get number of empty tax ranks at end of taxlin
	end_empty, splits = 0, taxlin.split('|')
	for i in range(1, len(taxlin)+1):
		if splits[-i] == '':
			end_empty += 1
			continue
		break
	return RANKS[-(end_empty+1)]


# Parses information in dbinfo file, which maps NCBI accession to
# 	accession length, taxid, name lineage, and taxid lineage.
# Also maps all lowest-level taxids to organism length, which is the sum of
#  	accession lengths for accessions with that taxid, and lineage info
def get_acc2info(args):
	echo('Reading dbinfo file...', args.verbose)
	acc2info, taxid2info = {}, {}
	with(open(args.dbinfo, 'r')) as infofile:
		infofile.readline()  # skip header line
		for line in infofile:
			acc, acclen, taxid, namelin, taxlin = line.strip().split('\t')
			rank = get_taxid_rank(taxlin)
			if rank == 'strain' and acc != 'Unmapped':
				taxid += '.1'  # CAMI formatting specification
				taxlin += '.1'
			acclen = int(acclen)
			acc2info[acc] = [acclen, taxid, namelin, taxlin]
			if taxid in taxid2info:
				taxid2info[taxid][0] += acclen
			else:
				taxid2info[taxid] = [acclen, rank, namelin, taxlin]
	return acc2info, taxid2info


# Determine whether to count a mapping hit based on user specifications
# Return True if hit should be filtered out, False otherwise
def filter_line(args, splits):
	cigar = splits[5]  # quality of mapping determined by CIGAR string
	matched_len, total_len, cur = 0, 0, 0
	for ch in cigar:
		if not ch.isalpha():  # ch is a number
			cur = (cur * 10) + int(ch)
		else:  # ch is a letter
			if ch == 'M' or ch == '=':
				matched_len += cur
			total_len += cur
			cur = 0
	edit_distance = int(splits[11][5:])
	if float(matched_len) / float(total_len) < args.pct_id:
		return True
	return False  # if read passes quality checks, don't filter


# Parses FLAG field in sam line
def parse_flag(flag, cigar):
	# 1st or 2nd read in a pair, both false if single end
	pair1 = (flag & 1 != 0) and (flag & 64 != 0)
	pair2 = (flag & 1 != 0) and (flag & 128 != 0)
	chimeric = (flag & 2048 != 0)
	# "bad" here means unmapped or cigar string unavailable
	is_bad = (flag & 4 != 0) or (cigar == '*')  # or (flag & 2048 != 0)
	return pair1, pair2, chimeric, is_bad


# for paired end reads, return read hits to references that both paired ends hit
def intersect_read_hits(read_hits, pair1maps, pair2maps):
	if pair1maps == 0 or pair2maps == 0:  # one end unmapped means no intersect
		return [], []
	# gather all ref hits then partition into hits for each pair
	all_ref_hits = [hit[2] for hit in read_hits]
	pair1refs, pair2refs = all_ref_hits[:pair1maps], all_ref_hits[pair1maps:]
	# now intersect the lists and return hits to references in the intersect
	intersect = set([ref for ref in pair1refs if ref in pair2refs])
	#intersect = set([ref for ref in all_ref_hits])
	intersect_hits = [hit for hit in read_hits if hit[2] in intersect]
	return [intersect, intersect_hits]


# Given hits for a read, extract total hit length and quality scores for both
#  	ends of a read pair (if paired), and filter reads using user specification
def clean_read_hits(args, read_hits, pair1maps, pair2maps):
	hitlen, readquals = 0, ''
	filtered_hits = []
	for hit in range(len(read_hits)):
		# remove user-filtered & chimeric reads, update # of pair end map counts
		if filter_line(args, read_hits[hit]) or read_hits[hit][1][2]:
			filtered_hits.append(hit)
			if read_hits[hit][1][0]:
				pair1maps -= 1
			elif read_hits[hit][1][1]:
				pair2maps -= 1

		if read_hits[hit][9] != '*':  # first hit for a read / paired end
			readquals += read_hits[hit][10]
			hitlen += len(read_hits[hit][9])
	read_hits = [read_hits[i] for i in range(len(read_hits))
					if i not in filtered_hits]
	return read_hits, [pair1maps, pair2maps, hitlen, readquals]


# Given all hits for a read, decide whether to use it and whether multimapped
# Returns multimapped reads, and if not, taxid and hit length of uniq map
def process_read(args, read_hits, pair1, pair2, pair1maps, pair2maps):
	read_hits, properties = clean_read_hits(args,read_hits,pair1maps,pair2maps)
	pair1maps, pair2maps, hitlen, readquals = properties
	if len(read_hits) == 0:  # all lines filtered
		return [], 'Ambiguous', '', -1
	if pair1 or pair2:  # paired read
		if pair1maps + pair2maps == 1:
			# if uniq mapped to one end and unmapped to other, count mapped end
			return [], read_hits[0][2], readquals, hitlen

		intersect, intersect_hits = intersect_read_hits(
			read_hits, pair1maps, pair2maps)
		if len(intersect) == 0:  # one end unmapped, other multimapped
			return [], 'Ambiguous', '', -1  #we consider this case too ambiguous
		elif len(intersect) == 1:  # read pairs only agree on one taxid
			return [], read_hits[0][2], readquals, hitlen  # considered uniq map
		else:  # both ends multimapped, handle later
			return intersect_hits, '', readquals, hitlen

	else:  # single end
		if pair1maps > 1:  # multimapped
			return read_hits, '', readquals, hitlen  # multimapped
		else:
			#return False, read_hits[0][2], readquals, hitlen
			return [], read_hits[0][2], readquals, hitlen


# Remove hits to taxids not in taxids2abs (no unique mappings to that taxid)
def preprocess_multimapped(args, multimapped, taxids2abs):
	for i in range(len(multimapped)):
		hitlen = multimapped[i][-1]
		multimapped[i] = [hit for hit in multimapped[i][:-1]
			if hit in taxids2abs]
		if len(multimapped[i]) > 0:
			multimapped[i].append(hitlen)  # ensure hitlen is kept
	multimapped = [read for read in multimapped if len(read) > 0]
	return multimapped


# Processes minimap2 output and returns a dict of taxids mapped to number of
#  	uniquely mapped reads & bases for that taxid, & a list of multimapped reads.
def map_and_process(args, instream, acc2info, taxid2info):
	taxids2abs, multimapped = {}, []  # taxids to abundances, multimapped reads
	low_mem_mmap = {}  # tracks multimapped read hits per taxon in low_mem mode
	taxids2abs['Unmapped'] = ([0.0, 0.0] + taxid2info['Unmapped'])  #placeholder
	prev_read, read_hits = '', [] # read tracker, all hits for read (full lines)
	pair1maps, pair2maps = 0, 0  # reads mapped to each pair (single = pair1)
	tot_rds = 0  # total number of reads in the file

	for line in instream:
		if not args.input_type == 'sam':
			line = line.decode('utf-8')
			if not line:  # process finished
				break
		if line.startswith('@'):
			continue
		splits = line.strip().split()
		if len(splits) < 6:
			continue
		pair1, pair2, chimer, is_bad = parse_flag(int(splits[1]), splits[5])
		if is_bad:  # unmapped or cigar string unavailable
			continue
		splits[1] = [pair1, pair2, chimer, is_bad]  # store flag fields
		# here we change accession to taxid since we want to
		#  	profile by organisms, not accessions
		splits[2] = acc2info[splits[2]][1]

		read, ref = splits[0], splits[2]
		if read != prev_read:
			tot_rds += 1
			if tot_rds % 100000 == 0:
				echo('Processed ' + str(tot_rds) + ' read hits.', args.verbose)
			# get uniq hit taxid and hitlen, or multimapped hits intersect
			intersect_hits, taxid, readquals, hitlen = process_read(
				args, read_hits, pair1, pair2, pair1maps, pair2maps)
			# reset these read-specific variables
			prev_read, read_hits, pair1maps, pair2maps = read, [], 0, 0
			if taxid == 'Ambiguous':  # ambiguous mapping (see process_read)
				if not args.no_quantify_unmapped:
					taxids2abs['Unmapped'][0] += 1.0  # reads hit
				continue
			if taxid != '' and args.length_normalize:
				hitlen /= taxid2info[taxid][0]  # normalize by genome length
			if intersect_hits == []:  # unique hit
				if taxid in taxids2abs:
					taxids2abs[taxid][0] += 1  # reads hit
					taxids2abs[taxid][1] += hitlen  # bases hit
				else:  # also store lineage for taxid
					taxids2abs[taxid] = [1, hitlen] + taxid2info[taxid]
			else:  # multimapped hit
				# store taxids hit and length (in bases) of hits
				#intersect_hits = [[hit[2], len(hit[9])]
				#	for hit in intersect_hits]
				if not args.low_mem:  # store set of taxids per multimapped read
					intersect_hits = [hit[2] for hit in intersect_hits]
					intersect_hits.append(hitlen)  # total hit length
					multimapped.append(intersect_hits)
				else:  # low_mem just stores overall num. of hit bases per taxid
					for hit in intersect_hits:
						taxid = hit[2]
						if taxid in low_mem_mmap:
							low_mem_mmap[taxid] += len(hitlen)
						else:
							low_mem_mmap[taxid] = len(hitlen)
		#else:
		pair1maps += pair1 or not(pair1 or pair2)  # pair1 or single
		pair2maps += pair2  # unchanged if pair2 false
		read_hits.append(splits)
	if not args.no_quantify_unmapped:
		if tot_rds == 0:
			sys.exit('No reads mapped. Aborting...')
		taxids2abs['Unmapped'][1] = taxids2abs['Unmapped'][0] / float(tot_rds)
	# tot_rds is returned so the parallel path can recompute the GLOBAL Unmapped fraction
	# after merging shards (the per-shard value above is overwritten in the merge).
	return taxids2abs, multimapped, low_mem_mmap, tot_rds


# Assign multimapped reads to specific organisms via proportional method,
#  	e.g. proportional to uniquely mapped reads; method used by MiCoP1
def resolve_multi_prop(args, taxids2abs, multimapped, low_mem_mmap, taxid2info):
	echo('Assigning multimapped reads...', args.verbose)
	# handle low_mem case: simply add hits weighted by unique abundance
	if args.low_mem:
		sum_abs = float(sum([taxids2abs[tax][1] for tax in taxids2abs]))
		for taxid in low_mem_mmap:
			if taxid not in taxids2abs:  # no uniquely-mapped reads
				continue
			proportion = taxids2abs[taxid][1] / sum_abs
			weighted_hits = low_mem_mmap[taxid] * proportion
			if args.length_normalize:  # normalize by genome length if requested
				weighted_hits /= taxid2info[taxid][0]
			taxids2abs[taxid][1] += weighted_hits
		return taxids2abs

	# ensures early read assignments don't affect proportions of later ones
	to_add = {}
	for read_hits in multimapped:
		# get abundances of all taxids in read_hits
		all_taxids = list(set([hit for hit in read_hits[:-1]
			if hit in taxids2abs]))
		if len(all_taxids) == 0:  # all hits were to taxids with no unique hits
			continue
		taxid_abs = [taxids2abs[tax][1] for tax in all_taxids]

		## now get cumulative proportional abs. of taxids relative to each other
		sumabs = sum(taxid_abs)
		if sumabs == 0.0:
			continue
		proportions = [ab / sumabs for ab in taxid_abs]
		hitlen = read_hits[-1]

		# divide hit length proportionally among hit taxids; divided assignment
		for i in range(len(all_taxids)):
			this_hitlen = proportions[i] * hitlen
			if args.length_normalize:
				this_hitlen /= taxid2info[all_taxids[i]][0]
			if all_taxids[i] in to_add:
				to_add[all_taxids[i]] += this_hitlen
			else:
				to_add[all_taxids[i]] = this_hitlen
	for taxid in to_add:  # add in the multimapped portions
		taxids2abs[taxid][1] += to_add[taxid]
	return taxids2abs


# Renormalize each taxonomic rank so each rank sums to 100% abundance
def rank_renormalize(args, clades2abs, only_strains=False):
	rank_totals = {}
	for i in RANKS:
		rank_totals[i] = 0.0
	mapped_pct = 100.0
	if not args.no_quantify_unmapped:  # normalize using pct of mapped reads
		if 'Unmapped' in clades2abs:
			mapped_pct = 100.0 - (100.0 * clades2abs['Unmapped'][-1])
	for clade in clades2abs:
		if clade == 'Unmapped':
			continue
		rank, ab = clades2abs[clade][1], clades2abs[clade][-1]
		if only_strains and rank != 'strain':
			continue
		rank_totals[rank] += ab  # add this to the rank sum total

	for clade in clades2abs:  # here's the normalization
		if clade == 'Unmapped':
			continue
		rank = clades2abs[clade][1]
		if only_strains and rank != 'strain':
			continue
		clades2abs[clade][-1]/= (rank_totals[clades2abs[clade][1]] / mapped_pct)
	return clades2abs


# given initital taxids2abs, some taxids will be higher than strain level;
#  	we insert "unknown" taxa down to strain level for normalization purposes
def gen_lower_taxa(taxids2abs):
	to_add = {}  # lower taxa to add after iteration
	for taxid in taxids2abs:
		taxid, rank, taxlin, namelin, ab = taxids2abs[taxid]
		if rank == 'strain':  # already lowest level
			continue
		# make a new taxid and name for this strain indicating that it is a
		#  	placeholder for a higher taxon that we cannot further narrow down
		rankpos = RANKS.index(rank)
		lowest_name = namelin.split('|')[rankpos]
		new_name = lowest_name + ' unknown strain'
		new_taxid = taxid+'.0'
		to_add[new_taxid] = [new_taxid, 'strain', taxlin + new_taxid,
			namelin + new_name, ab]

	# add in the new taxa
	for taxa in to_add:
		taxids2abs[taxa] = to_add[taxa]
	# clean out higher taxa listings -- they will return when we fill the tree
	taxids2abs = {k:v for k,v in taxids2abs.items() if v[1] == 'strain'}
	return taxids2abs


# Get abundances for all clades in the tree and put in CAMI format
def tree_results_cami(args, taxids2abs):
	# rearrange fields to be in CAMI format
	for taxid in taxids2abs:
		old = taxids2abs[taxid]
		taxids2abs[taxid] = [taxid, old[3], old[5], old[4], old[1]]
	taxids2abs = gen_lower_taxa(taxids2abs)  # ensures everything strain level
	# always renormalize strains, to ensure legitimate profile
	taxids2abs = rank_renormalize(args, taxids2abs, only_strains=True)

	# Now compute higher clade abundances
	clades2abs = {k:v for k,v in taxids2abs.items()}
	for taxid in taxids2abs:
		taxlin = taxids2abs[taxid][2].split('|')
		namelin = taxids2abs[taxid][3].split('|')
		for i in range(len(taxlin)-1):
			clade = taxlin[i]
			if clade == '':  # unspecified at this level
				continue
			if clade in clades2abs:  # already have clade entry, add abundance
				clades2abs[clade][-1] += taxids2abs[taxid][-1]
			else:
				# determine CAMI fields for this clade
				clade_taxid, clade_rank = clade, RANKS[i]
				clade_taxlin = '|'.join(taxlin[:i+1])
				clade_namelin = '|'.join(namelin[:i+1])
				clade_ab = taxids2abs[taxid][-1]  # currently just lower tax ab
				clades2abs[clade_taxid] = [clade_taxid, clade_rank,
					clade_taxlin, clade_namelin, clade_ab]

	if args.rank_renormalize:
		clades2abs = rank_renormalize(args, clades2abs)
	return clades2abs


# ---------------------------------------------------------------------------
#  PARALLEL MAP+PROFILE (pathway A): shard the reads, map+process each shard in
#  parallel against a shared index, then merge. Exact two-pass reduction --
#  per-read decisions are independent, unique counts add, multimapped lists
#  concatenate, and the global resolve runs once on the merge -- so the result
#  is identical to the serial path (modulo float-summation order, far below the
#  5-decimal output precision). Falls back to serial on any error.
# ---------------------------------------------------------------------------

_W_ARGS = None
_W_ACC2INFO = None
_W_TAX2INFO = None


def _worker_init(args, acc2info, tax2info):
	global _W_ARGS, _W_ACC2INFO, _W_TAX2INFO
	_W_ARGS, _W_ACC2INFO, _W_TAX2INFO = args, acc2info, tax2info


def _idx_size(db):
	try:
		rb = os.path.getsize(db)
	except OSError:
		rb = 0
	return str(max(4 * 1024 ** 3, rb + 1024 ** 3))


def _avail_mem_gb():
	m = os.getenv('SLURM_MEM_PER_NODE')
	if m and m.isdigit():
		return int(m) / 1024.0
	try:
		with open('/proc/meminfo') as f:
			for line in f:
				if line.startswith('MemAvailable:'):
					return int(line.split()[1]) / (1024 * 1024)
	except Exception:
		pass
	return 8.0


def _decide_shards(args):
	# Each shard runs its own minimap2, which holds the whole index in RAM (~2x the
	# reference size). Cap the shard count so the concurrent indexes fit the memory
	# budget, and by --threads. METALIGN_PROFILE_SHARDS overrides for manual tuning.
	env = os.getenv('METALIGN_PROFILE_SHARDS')
	if env and env.isdigit() and int(env) > 0:
		return max(1, min(int(env), int(args.threads)))
	if int(args.threads) <= 1:
		return 1
	try:
		ref_gb = os.path.getsize(args.db) / 1e9
	except OSError:
		ref_gb = 4.0
	# Each shard's minimap2 holds the FULL single-part index resident (single-part is
	# required for correctness). Observed footprint ~6-7x the reference fasta size, so on
	# 128 GB with an ~8 GB reference only ~2 shards fit. Cap accordingly; more RAM (or the
	# METALIGN_PROFILE_SHARDS override) unlocks more shards.
	est_footprint_gb = max(8.0, ref_gb * 6.0)
	mem_cap = max(1, int(0.80 * _avail_mem_gb() / est_footprint_gb))
	return max(1, min(int(args.threads), mem_cap, 16))


def _split_reads(infile, input_type, n_shards, temp_dir):
	# Decompress once and round-robin whole records into n_shards plaintext files.
	# Records stay intact; reads are mapped single-end, so each is independent.
	lines_per_rec = 4 if input_type == 'fastq' else 2
	opener = gzip.open if infile.endswith('.gz') else open
	shard_paths = [temp_dir + 'reads_shard_%03d.fq' % i for i in range(n_shards)]
	fhs = [open(p, 'w') for p in shard_paths]
	try:
		with opener(infile, 'rt') as inf:
			rec, idx = [], 0
			for line in inf:
				rec.append(line)
				if len(rec) == lines_per_rec:
					fhs[idx % n_shards].writelines(rec)
					rec = []
					idx += 1
	finally:
		for fh in fhs:
			fh.close()
	return shard_paths


def _map_shard(shard_fq, mmi, idx_size, mm_threads):
	# Worker: map one read shard against the shared index and process the stream.
	args, acc2info, tax2info = _W_ARGS, _W_ACC2INFO, _W_TAX2INFO
	mapper = subprocess.Popen(['minimap2', '-ax', 'sr', '-I', idx_size, '-t', str(mm_threads),
		'-2', '-n1', '--secondary=yes', mmi, shard_fq], stdout=subprocess.PIPE, bufsize=1)
	instream = iter(mapper.stdout.readline, "")
	result = map_and_process(args, instream, acc2info, tax2info)
	mapper.stdout.close()
	mapper.wait()
	return result  # (taxids2abs, multimapped, low_mem_mmap, tot_rds)


def _merge_partials(partials, tax2info):
	# Exact reduction: sum unique reads/bases, concatenate multimapped, sum low_mem,
	# recompute the GLOBAL Unmapped fraction from summed hits / summed reads.
	taxids2abs, multimapped, low_mem = {}, [], {}
	tot_rds, unmapped_hits = 0, 0.0
	for sh_abs, sh_multi, sh_low, sh_tot in partials:
		tot_rds += sh_tot
		if 'Unmapped' in sh_abs:
			unmapped_hits += sh_abs['Unmapped'][0]
		for tax, val in sh_abs.items():
			if tax == 'Unmapped':
				continue
			if tax in taxids2abs:
				taxids2abs[tax][0] += val[0]
				taxids2abs[tax][1] += val[1]
			else:
				taxids2abs[tax] = list(val)
		multimapped.extend(sh_multi)
		for tax, c in sh_low.items():
			low_mem[tax] = low_mem.get(tax, 0) + c
	frac = (unmapped_hits / float(tot_rds)) if tot_rds else 0.0
	taxids2abs['Unmapped'] = [unmapped_hits, frac] + list(tax2info['Unmapped'])
	return taxids2abs, multimapped, low_mem


def _map_serial(args, infile, acc2info, tax2info):
	if args.input_type == 'sam':
		instream = open(infile, 'r')
		res = map_and_process(args, instream, acc2info, tax2info)
		instream.close()
	else:
		mapper = subprocess.Popen(['minimap2', '-ax', 'sr', '-I', _idx_size(args.db),
			'-t', str(args.threads), '-2', '-n1', '--secondary=yes', args.db, infile],
			stdout=subprocess.PIPE, bufsize=1)
		instream = iter(mapper.stdout.readline, "")
		res = map_and_process(args, instream, acc2info, tax2info)
		mapper.stdout.close()
		mapper.wait()
	taxids2abs, multimapped, low_mem, _tot = res
	return taxids2abs, multimapped, low_mem


def _map_parallel(args, infile, acc2info, tax2info, n_shards):
	idx_size = _idx_size(args.db)
	mmi = args.db + '.mmi'
	# build the shared single-part index ONCE so shards don't each rebuild it
	subprocess.run(['minimap2', '-x', 'sr', '-I', idx_size, '-d', mmi, args.db],
		stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
	shard_files = _split_reads(infile, args.input_type, n_shards, args.temp_dir)
	mm_threads = max(1, int(args.threads) // n_shards)
	partials = []
	try:
		with ProcessPoolExecutor(max_workers=n_shards, initializer=_worker_init,
				initargs=(args, acc2info, tax2info)) as pool:
			futs = [pool.submit(_map_shard, sf, mmi, idx_size, mm_threads) for sf in shard_files]
			for fut in as_completed(futs):
				partials.append(fut.result())
	finally:
		for sf in shard_files:
			try:
				os.remove(sf)
			except OSError:
				pass
		try:
			os.remove(mmi)
		except OSError:
			pass
	return _merge_partials(partials, tax2info)


# ---------------------------------------------------------------------------
#  F1 FAN-OUT: one minimap2 (all threads, single-part index) streams SAM to a
#  light dispatcher that groups lines by read and round-robins WHOLE reads to N
#  worker processes, each running map_and_process on its slice. No pre-split of
#  the reads and no duplicated index -- the single-threaded consumer (the real
#  bottleneck) is parallelized N-way while the mapping stays identical to the
#  serial path. Partials merge with the same exact reduction as the shard path.
#  Serial fallback on any error; force serial with METALIGN_PROFILE_MODE=serial.
# ---------------------------------------------------------------------------

def _fanout_worker(in_q, out_q):
	# Runs in a forked child: reads batches of raw SAM bytes (each batch holds
	# only WHOLE reads), feeds them to map_and_process, returns its partial.
	args, acc2info, tax2info = _W_ARGS, _W_ACC2INFO, _W_TAX2INFO
	def gen():
		while True:
			blob = in_q.get()
			if blob is None:  # sentinel: no more batches
				return
			for ln in blob.splitlines(keepends=True):
				yield ln
	try:
		out_q.put(map_and_process(args, gen(), acc2info, tax2info))
	except Exception as e:
		out_q.put(('__ERROR__', '%s: %s' % (type(e).__name__, e)))


def _fanout_plan(args):
	# Decide whether fan-out fits in RAM and how many consumers to run, so the
	# same code is safe on an 8 GB laptop and fast on a big node. Returns
	# (n_workers, mm_threads); n_workers <= 1 signals "fall back to serial" --
	# the single in-RAM minimap2 index is already tight and the extra worker
	# processes would tip a small machine into OOM.
	avail = _avail_mem_gb()
	try:
		ref_gb = os.path.getsize(args.db) / 1e9
	except OSError:
		ref_gb = 0.0
	est_index_gb = max(2.0, ref_gb * 7.0)  # single minimap2 in-RAM index peak
	if est_index_gb > 0.85 * avail:
		return 1, 0  # index alone is tight -> serial has the smallest footprint
	want = int(os.getenv('METALIGN_PROFILE_WORKERS') or 0)
	if want <= 0:
		want = max(2, min(int(args.threads) // 2, 16))
	# cap consumers so the index + ~1.5 GB/worker stays within 85% of RAM
	mem_cap = max(1, int((0.85 * avail - est_index_gb) / 1.5))
	n_workers = max(1, min(want, mem_cap, int(args.threads)))
	mm_threads = max(1, int(args.threads) - n_workers)
	return n_workers, mm_threads


def _map_fanout(args, infile, acc2info, tax2info, n_workers, mm_threads):
	import multiprocessing as mp
	# Map the reference FASTA directly (single in-RAM index, identical to the
	# serial path). Do NOT pre-build a .mmi: there is only ONE minimap2 here, so
	# a shared prebuilt index buys nothing, and its ~28 GB write+reread stalls
	# badly on a contended filesystem.
	idx_size = _idx_size(args.db)
	print(' -> [map_and_profile] fan-out: 1 minimap2 (-t %d) -> %d consumers'
		% (mm_threads, n_workers), flush=True)

	# Share args/acc2info/tax2info with children via fork (copy-on-write) rather
	# than pickling the big dbinfo dicts into every worker.
	_worker_init(args, acc2info, tax2info)
	ctx = mp.get_context('fork')
	in_qs = [ctx.Queue(maxsize=8) for _ in range(n_workers)]
	out_q = ctx.Queue()
	workers = [ctx.Process(target=_fanout_worker, args=(in_qs[i], out_q))
		for i in range(n_workers)]
	for w in workers:
		w.start()

	mapper = subprocess.Popen(['minimap2', '-ax', 'sr', '-I', idx_size,
		'-t', str(mm_threads), '-2', '-n1', '--secondary=yes', args.db, infile],
		stdout=subprocess.PIPE)
	BATCH_BYTES = 4 * 1024 * 1024
	bufs = [[] for _ in range(n_workers)]
	sizes = [0] * n_workers
	rr, cur_name, cur_worker = 0, None, 0
	partials = []
	try:
		readline = mapper.stdout.readline
		for line in iter(readline, b''):
			if line[:1] == b'@':  # SAM header -- map_and_process skips these anyway
				continue
			i = line.find(b'\t')
			name = line if i < 0 else line[:i]
			if name != cur_name:  # first line of a new read -> route the whole read
				cur_name = name
				cur_worker = rr % n_workers
				rr += 1
				# flush this worker's completed reads if its batch is large; cut
				# only at a read boundary so a read never splits across batches
				if sizes[cur_worker] >= BATCH_BYTES:
					in_qs[cur_worker].put(b''.join(bufs[cur_worker]))
					bufs[cur_worker] = []
					sizes[cur_worker] = 0
			bufs[cur_worker].append(line)
			sizes[cur_worker] += len(line)
		# final flush + one sentinel per worker
		for i in range(n_workers):
			if bufs[i]:
				in_qs[i].put(b''.join(bufs[i]))
			in_qs[i].put(None)
		mapper.stdout.close()
		rc = mapper.wait()
		if rc != 0:
			raise RuntimeError('minimap2 exited with code %d' % rc)
		# drain results BEFORE joining (a worker cannot exit until its queued
		# result is consumed -- joining first would deadlock)
		for _ in range(n_workers):
			r = out_q.get()
			if isinstance(r, tuple) and len(r) == 2 and r[0] == '__ERROR__':
				raise RuntimeError('fan-out worker failed: ' + r[1])
			partials.append(r)
		for w in workers:
			w.join()
	finally:
		for w in workers:
			if w.is_alive():
				w.terminate()
	return _merge_partials(partials, tax2info)


# Processes uniquely-mapped reads, then estimates abundances using
#  	uniquely-mapped abundances and multimapped read information
def compute_abundances(args, infile, acc2info, tax2info):
	_t_map = time.time()
	# Mapping strategy: 'fanout' (default, F1), 'shard' (pathway A), or 'serial'.
	# METALIGN_PROFILE_MODE=serial is the instant kill-switch / rollback path.
	mode = (os.getenv('METALIGN_PROFILE_MODE') or 'fanout').strip().lower()
	if args.input_type == 'sam' or int(args.threads) <= 1:
		mode = 'serial'
	fo_workers, fo_mm = 0, 0
	if mode == 'fanout':
		fo_workers, fo_mm = _fanout_plan(args)
		if fo_workers <= 1:  # not enough RAM for extra consumers -> serial
			print(' -> [map_and_profile] limited RAM (~%.0f GB) for this reference; '
				'using serial mapping.' % _avail_mem_gb(), flush=True)
			mode = 'serial'
	label = mode
	try:
		if mode == 'serial':
			taxids2abs, multimapped, low_mem_mmap = _map_serial(args, infile, acc2info, tax2info)
		elif mode == 'shard':
			n_sh = _decide_shards(args)
			if n_sh <= 1:
				label = 'serial'
				taxids2abs, multimapped, low_mem_mmap = _map_serial(args, infile, acc2info, tax2info)
			else:
				label = 'shard x%d' % n_sh
				taxids2abs, multimapped, low_mem_mmap = _map_parallel(args, infile, acc2info, tax2info, n_sh)
		else:  # 'fanout' (default) or any unrecognized value
			label = 'fanout'
			taxids2abs, multimapped, low_mem_mmap = _map_fanout(args, infile, acc2info, tax2info, fo_workers, fo_mm)
	except Exception as e:  # never let an accelerated path fail a run
		print(' -> [map_and_profile] %s path failed (%s: %s); falling back to serial.'
			% (label, type(e).__name__, e), flush=True)
		label = 'serial (fallback)'
		taxids2abs, multimapped, low_mem_mmap = _map_serial(args, infile, acc2info, tax2info)
	print(' -> [map_and_profile] minimap2 mapping + read processing [%s]: %.1fs'
		% (label, time.time() - _t_map), flush=True)

	_t_ab = time.time()
	if len(multimapped) > 0:
		multimapped = preprocess_multimapped(args, multimapped, taxids2abs)
	# filter out organisms below the read cutoff set by the user, if applicable
	taxids2abs = {k: v for k, v in taxids2abs.items() if v[0] > args.read_cutoff}
	if len(multimapped) > 0 or len(low_mem_mmap) > 0:
		taxids2abs = resolve_multi_prop(args, taxids2abs, multimapped, low_mem_mmap, tax2info)
	results = tree_results_cami(args, taxids2abs)
	print(' -> [map_and_profile] abundance estimation: %.1fs'
		% (time.time() - _t_ab), flush=True)
	return results


# Combines and averages results across all input files,
#  	and packs information into easy-to-write form
def gather_results(args, acc2info, taxid2info):
	results = {}
	for infile in args.infiles:
		echo('Computing abundances for input file: ' + infile, args.verbose)
		file_res = compute_abundances(args, infile, acc2info, taxid2info)
		for clade in file_res:
			if clade not in results:
				results[clade] = file_res[clade]
			else:
				results[clade][-1] += file_res[clade][-1]

	if 'Unmapped' in results:
		del results['Unmapped']
	echo('Compiling and writing results...', args.verbose)
	rank_results = {}
	for i in range(len(RANKS)):
		rank_results[i] = []
	for clade in results:
		results[clade][4] = results[clade][4] / len(args.infiles)  #avg of files
		rank = RANKS.index(results[clade][1])
		if rank == 7:  # strain; add extra CAMI genomeID and OTU fields
			taxid = results[clade][0]
			cami_genid, cami_otu = taxid, taxid.split('.')[0]
			results[clade].extend([cami_genid, cami_otu])
		rank_results[rank].append(results[clade])  # results per rank
	return rank_results


# Writes results out in CAMI format
def write_results(args, rank_results):
	with(open(args.output, 'w')) as outfile:
		# Print some CAMI format header lines
		if args.sampleID == 'NONE':
			outfile.write('@SampleID:' + ','.join(args.infiles) + '\n')
		else:
			outfile.write('@SampleID:' + args.sampleID + '\n')
		outfile.write('@Version:Metalign\n')
		outfile.write('@Ranks: ' +
			'superkingdom|phylum|class|order|family|genus|species|strain\n\n')
		outfile.write('@@TAXID\tRANK\tTAXPATH\tTAXPATHSN\t' +
			'PERCENTAGE\t_CAMI_genomeID\t_CAMI_OTU\n')

		for i in range(len(RANKS)):
			lines = rank_results[i]  # all lines to write for this tax level
			# now sort clades in rank by descending abundance
			lines.sort(key=lambda x: 100.0-x[4])
			if lines == None:
				continue
			for line in lines:
				if line[4] < args.min_abundance:
					continue
				if line[4] < 0.00001:
					line[4] = 0.00001
				else:
					line[4] = float('%.5f' % line[4])
				line = [str(i) for i in line]
				outfile.write('\t'.join(line)+'\n')


def map_main(args = None):
	if args == None:
		args = profile_parseargs()
	if args.pct_id > 1.0 or args.pct_id < 0.0:
		sys.exit('Error: --pct_id must be between 0.0 and 1.0, inclusive.')
	if args.db == 'NONE' and not args.infiles[0].endswith('sam'):
		sys.exit('Error: --db must be specified unless sam files are provided.')
	if not args.data.endswith('/'):
		args.data += '/'
	if args.dbinfo == 'AUTO':
		args.dbinfo = args.data + 'db_info.txt'
	if args.input_type == 'AUTO':
		splits = args.infiles[0].split('.')
		if splits[-1] == 'gz':  # gz doesn't help determine file type
			splits = splits[:-1]
		if splits[-1] in ['fq', 'fastq']:
			args.input_type = 'fastq'
		elif splits[-1] in ['fa', 'fna', 'fasta']:
			args.input_type = 'fasta'
		elif splits[-1] == 'sam':
			args.input_type = 'sam'
		else:
			sys.exit('Could not auto-determine file type. Use --input_type.')
	open(args.output, 'w').close()  # test to see if writeable

	# maps NCBI accession to length, taxid, name lineage, taxid lineage
	acc2info, taxid2info = get_acc2info(args)
	# gathers results for all infiles, combines, and organizes into tax levels
	rank_results = gather_results(args, acc2info, taxid2info)
	write_results(args, rank_results)


if __name__ == '__main__':
	args = profile_parseargs()
	map_main(args)
#
