#!/bin/bash
#SBATCH --job-name=clone_metalign          # Job name
#SBATCH --output=setup_data_job_%j.out          # Output file (%j expands to jobID)
#SBATCH --error=setup_data_job_%j.err           # Error file
#SBATCH --partition=qDEV              # Partition name (use: sinfo to list)
#SBATCH --nodes=1                    # Number of nodes
#SBATCH --ntasks=1                   # Number of tasks (usually = cores)
#SBATCH --cpus-per-task=64            # Number of CPU cores per task
#SBATCH --mem=128GB                     # Total memory for the job
#SBATCH --time=06:00:00              # Walltime (HH:MM:SS)
#SBATCH --mail-type=END,FAIL         # Email notifications (optional)
#SBATCH --mail-user=ryadav8@student.gsu.edu

echo "Job running on: $(hostname)"
echo "Job started at: $(date)"
ENV_DIR="/home/users/ryadav8/WA/condaenv/Metalign"

module load miniconda3

source $(conda info --base)/etc/profile.d/conda.sh

conda activate $ENV_DIR

sh /home/users/ryadav8/WA/metagenomics/metalign/Metalign/scripts/setup_data.sh

echo "SLURM JOB: Finished at $(date)"
