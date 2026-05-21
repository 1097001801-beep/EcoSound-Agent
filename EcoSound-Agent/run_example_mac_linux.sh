#!/usr/bin/env bash

echo "Running EcoSound-Agent example..."

python EcoSound_Agent_pipeline.py \
  --input ./examples/example_input_detections.csv \
  --output ./ecosound_output \
  --whitelist ./examples/species_whitelist.csv \
  --blacklist ./examples/species_blacklist.csv \
  --species-freq ./examples/species_frequency_range.csv

echo "Finished. Check the ecosound_output folder."
