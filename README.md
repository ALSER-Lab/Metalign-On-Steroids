# Automated Metalign Pipeline

A robust, HPC-ready wrapper for [Metalign](https://github.com/nlapier2/Metalign).
This pipeline automates the end-to-end process of environment setup, database retraining, automated mock community validation, and high-throughput sequence profiling.

---

## Table of Contents

- [Automated Metalign Pipeline](#automated-metalign-pipeline)
- [Pre-requisite for this Pipeline](#pre-requisite-for-this-pipeline)
- [Directory Structure](#directory-structure)
- [Running the Pipeline](#running-the-pipeline)
  - [Stage 1: Setup](#stage-1-setup)
  - [Stage 2: Retrain & Automated Validation](#stage-2-retrain--automated-validation)
  - [Stage 3: Profiling](#stage-3-profiling)
  - [Stage 4: OPAL Benchmarking & Evaluation](#stage-4-opal-benchmarking--evaluation)
    - [Option A: Automated Event-Driven Execution](#option-a-automated-event-driven-execution)
    - [Option B: Manual / Standalone Execution](#option-b-manual--standalone-execution)
    - [Command Line Flags](#command-line-flags)
- [Example Run](#example-run)


# Pre-requisite for this Pipeline

1. Operating System: Designed for Linux/Unix environments, specifically SLURM-based HPC clusters.

2. HPC Modules which should be available: Conda Module any one from miniconda3, anaconda3, miniconda or anaconda and Java Module any one from jdk, java, openjdk, java/1.8.0 or default-jre.

---

# Directory Structure
```
Metalign_Auto/
├── bbmap/                      # Extracted BBMap toolkit (Auto-installed in Stage 1)
├── custom_data/                # Staging area for new genomes & database backups
│   ├── organism_files/         # Drop your new .fna.gz genomes here before Stage 2
│   └── last_trained_<TS>.txt   # Per-run manifest: list of genomes trained in each run
├── example/                    # Example input data for an example run
│   ├── fna_files/              # Sample .fna.gz genome files for Stage 2 retraining
│   ├── example_gold_standard.profile      # Sample CAMI Gold Standard profile for Stage 4
│   └── example_mock_community.fq          # Sample FASTQ file for Stage 3 profiling
├── input/                      # "Hot Folder" for Stage 3 & 4 sequence inputs
├── logs/                       # Timestamped logs for all pipeline stages
├── Metalign/                   # The core Metalign repository & production data
├── Metalign_Env/               # Isolated Conda environment (Auto-managed)
├── output/                     # Final profiling results (.tsv)
├── temp/                       # Temporary execution directories (Auto-cleaned)
├── Create_ENV_Get_DB_File.sh   # Stage 1: Setup & Data Acquisition
├── Retrain_On_Custom_Data.sh   # Stage 2: Retrain & Automated Testing
├── Profiling.sh                # Stage 3: Automated Profiling
├── Run_OPAL.sh                 # Stage 4: OPAL Benchmarking & Evaluation
└── req_meta.yml                # Conda environment definition
```

---
# Running the Pipeline

The pipeline is split into four sequential stages. Each stage features automated timestamped logging, dynamic HPC module loading, and strict error handling.

---

## Stage 1: Setup
This stage creates the conda environment, extracts required tools, and downloads database file.

Run the following script for Stage 1

   ` Create_ENV_Get_DB_File.sh `

---

## Stage 2: Retrain & Automated Validation
This stage retrains the Metalign database using the genomes placed in the staging area, strictly validates the build, and migrates it to production.

1. Place the organisms file on which Metalign needs to be retrained in ` custom_data/organism_files ` file should be in ` .fna.gz ` format
2. Run the following script to Retrain and Test Metalign

   ` Retrain_On_Custom_Data.sh `

> [!NOTE]
> Once retraining is complete, a manifest listing the trained genomes is written to ` custom_data/last_trained_(TimeStamp).txt ` (the genome files themselves are deployed to production under ` Metalign/data/organism_files/ `, and ` Metalign/data/trained_manifest.txt ` records the current live set). \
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
> Upon successful completion, OPAL will generate a comprehensive benchmarking suite inside: ` output/OPAL_Eval_(TimeStamp)/ `
>
> Navigate to this folder and open ` results.html ` in any web browser to view interactive taxonomic bar charts, Shannon diversity graphs, and raw metric data such as Recall, Precision, F1-Score, and more.

---


# Example Run

The repository includes an `example/` directory that can be used to test the pipeline before running it on custom data.

```
example/
├── fna_files/                         # Example .fna.gz genome files
├── example_gold_standard.profile      # Sample CAMI Gold Standard profile
└── example_mock_community.fq          # Sample FASTQ file
```

The `example/fna_files/` directory contains sample genome files that can be copied into `custom_data/organism_files/` before running **Stage 2**.

```bash
cp example/fna_files/*.fna.gz custom_data/organism_files/
```

The example FASTQ and Gold Standard profile files can be copied into the `input/` directory before running **Stage 3**.

```bash
cp example/example_mock_community.fq input/
cp example/example_gold_standard.profile input/
```

When both files are present in `input/`, **Stage 3** will run profiling and automatically trigger **Stage 4** OPAL benchmarking.

---