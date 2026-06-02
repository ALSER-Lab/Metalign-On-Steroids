# Automated Metalign Pipeline

A robust, HPC-ready wrapper for [Metalign](https://github.com/nlapier2/Metalign).
This pipeline automates the end-to-end process of environment setup, database retraining, automated mock community validation, and high-throughput sequence profiling.

---

# Pre-requisite for this Pipeline

1. Operating System: Designed for Linux/Unix environments, specifically SLURM-based HPC clusters.

2. HPC Modules which should be available: Conda Module any one from miniconda3, anaconda3, miniconda, anaconda or miniconda and Java Module any one from jdk, java, openjdk, java/1.8.0 or default-jre.

---

# Directory Strucutre
```
Metalign_Auto/
├── bbmap/                      # Extracted BBMap toolkit (Auto-installed in Stage 1)
├── custom_data/                # Staging area for new genomes & database backups
│   ├── organism_files/         # Drop your new .fna.gz genomes here before Stage 2
│   └── last_trained_.../       # Automated backups of previous database states
├── input/                      # "Hot Folder" for Stage 3 sequence inputs
├── logs/                       # Timestamped logs for all pipeline stages
├── Metalign/                   # The core Metalign repository & production data
├── Metalign_Env/               # Isolated Conda environment (Auto-managed)
├── output/                     # Final profiling results (.csv)
├── temp/                       # Temporary execution directories (Auto-cleaned)
├── Create_ENV_Get_DB_File.sh   # Stage 1: Setup & Data Acquisition
├── Retrain_On_Custom_Data.sh   # Stage 2: Retrain & Automated Testing
├── Profiling.sh                # Stage 3: Automated Profiling
└── req_meta.yml                # Conda environment definition
```
---
# Running the Pipeline

The pipeline is split into three sequential stages. Each stage features automated timestamped logging, dynamic HPC module loading, and strict error handling.

---

## Stage 1: Setup
This stage creates the conda environment, extracts required tools, and downloads database file.

Run the following script for Stage 1

   ` Create_ENV_Get_DB_File.sh `

---

## Stage 2: Retrain & Automated Validation
This stage retrains the Metalign database using the genomes placed in the staging area, strictly validates the build, and migrapes it to production.

1. Place the organisms file on which Metalign needs to be retrained in ` custom_data/orgnism_files ` file should be in ` .fna.gz ` format
2. Run the following script to Retrain and Test Metalign

   ` Retrain_On_Custom_Data.sh `

> [!NOTE]
> Once retraining is complete. Organisms files will be transferred to ` custom_data/last_trained_organism_files_(TimeStamp). ` \
> For Testing the input file will be found in the ` input/Retrain_Testing_(TimeStamp) `. \
> The Testing results can be found in the ` output/Retrain_Testing_(TimeStamp) ` where the mock community present in input file can be seen in ` mock_reference.fa ` and profiling results from Metalign can be seen in ` results.csv `

---

## Stage 3: Profiling
This stage does profiling on the Retrained Metalign database.

1. Place the FASTQ file in the ` input/ ` directory
2. Run the following script to run Metalign profiling on the FASTQ file

   ` Profiling.sh `

> [!NOTE]
> Once profiling is complete FASTQ file will be transferred to ` input/Profiling_1_(TimeStamp) ` \
> The profiling results can be found in the ` output/Profiling_1_(TimeStamp)/results.csv `
> Auto-Trigger Feature: If you also place a CAMI Gold Standard .profile file in the input/ folder alongside your sequence file, Stage 3 will automatically detect it and instantly trigger Stage 4 to evaluate your results!

---

## Stage 4: OPAL Benchmarking & Evaluation
This stage uses the OPAL assessment tool to mathematically grade the accuracy of Metalign's predictions against a known **Gold Standard** answer key.

### Option A: Automated Event-Driven Execution

If a `.profile` answer key is present in the `input/` folder during **Stage 3**, Stage 4 runs entirely automatically.

You do not need to execute it manually.

---

### Option B: Manual / Standalone Execution

If you wish to grade a legacy run or evaluate external data, you can run Stage 4 as a standalone CLI tool:

```bash
./Run_OPAL.sh -m <path_to_metalign_results.tsv> -g <path_to_gold_standard.profile>
```
---

### Command Line Flags

| Flag | Description |
|---|---|
| `-m`, `--metalign` | Path to the raw Metalign prediction results. |
| `-g`, `--gold` | Path to the strict CAMI format answer key `.profile`. |
| `-h`, `--help` | Displays the usage menu. |

---

> [!NOTE]
> Upon successful completion, OPAL will generate a comprehensive benchmarking suite inside:
>
> ```text
> output/OPAL_Eval_(TimeStamp)/
> ```
>
> Navigate to this folder and open `results.html` in any web browser to view interactive taxonomic bar charts, Shannon diversity graphs, and raw metric data such as Recall, Precision, F1-Score, and more.

---