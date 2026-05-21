# EcoSound-Agent

**EcoSound-Agent：面向森林鸟类声学监测的 AI 事件筛选与复核流水线**

EcoSound-Agent is an AI-assisted bird acoustic event filtering and manual review pipeline for forest biodiversity monitoring.

## Overview

EcoSound-Agent is designed for long-term passive acoustic monitoring projects. It processes large-scale bird sound recognition results from tools such as BirdNET, Raven Pro, or custom acoustic classifiers.

The pipeline standardizes detection tables, merges duplicated records, classifies acoustic events into automatic keep, manual review, and automatic reject groups, and exports final event tables for ecological analysis.

## Features

- Batch import BirdNET, Raven Pro, CSV, TSV, TXT, or Excel detection results
- Automatically standardize field names
- Merge duplicated detections within a fixed time window
- Classify events into:
  - `auto_keep`
  - `manual_review_priority`
  - `manual_review_freq_low`
  - `auto_reject`
- Support confidence, SNR, frequency-overlap, whitelist, and blacklist rules
- Export manual review tables
- Export Raven Pro Selection Table
- Support manual review feedback
- Generate final acoustic event table and summary report

## Repository Structure

```text
EcoSound-Agent/
├─ EcoSound_Agent_pipeline.py
├─ README.md
├─ requirements.txt
├─ .gitignore
├─ LICENSE
├─ UPLOAD_TO_GITHUB.md
├─ run_example_windows.bat
├─ run_example_mac_linux.sh
└─ examples/
   ├─ example_input_detections.csv
   ├─ species_whitelist.csv
   ├─ species_blacklist.csv
   └─ species_frequency_range.csv
```

## Installation

```bash
pip install -r requirements.txt
```

## Basic Usage

```bash
python EcoSound_Agent_pipeline.py --input ./birdnet_csv --output ./ecosound_output
```

## Run Example

```bash
python EcoSound_Agent_pipeline.py \
  --input ./examples/example_input_detections.csv \
  --output ./ecosound_output \
  --whitelist ./examples/species_whitelist.csv \
  --blacklist ./examples/species_blacklist.csv \
  --species-freq ./examples/species_frequency_range.csv
```

On Windows, double-click:

```text
run_example_windows.bat
```

## Usage with Manual Review Feedback

After the first run, open:

```text
ecosound_output/manual_review_all.csv
```

Fill the `review_decision` column with one of the following values:

```text
keep
reject
uncertain
```

Then run:

```bash
python EcoSound_Agent_pipeline.py \
  --input ./birdnet_csv \
  --output ./ecosound_output_reviewed \
  --review ./ecosound_output/manual_review_all.csv
```

On Windows PowerShell:

```powershell
python EcoSound_Agent_pipeline.py `
  --input ./birdnet_csv `
  --output ./ecosound_output_reviewed `
  --review ./ecosound_output/manual_review_all.csv
```

## Outputs

After running the pipeline, the output directory will contain:

```text
ecosound_classified_events.csv
auto_keep_events.csv
manual_review_all.csv
manual_review_sample.csv
auto_reject_events.csv
final_event_table.csv
uncertain_events.csv
raven_selection_table_manual_review.txt
ecosound_report.md
ecosound_config.json
```

## Example Input Format

EcoSound-Agent supports flexible column names. A typical input table may look like:

```csv
source_file,start_sec,end_sec,species,confidence,snr,fmin_hz,fmax_hz,frequency_overlap,site,date
DH01_20240518_063000.wav,12.4,15.8,Alcippe hueti,0.86,12.5,1800,7200,0.82,DH01,2024-05-18
```

## Notes

Raw audio files and unpublished datasets are not included in this repository.

Before making the repository public, please make sure that all sensitive data, exact coordinates, unpublished field records, and raw audio files have been removed or properly anonymized.
