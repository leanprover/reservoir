#!/usr/bin/env python3
# Copyright (c) 2026 Lean FRO LLC. All rights reserved.
# Released under Apache 2.0 license as described in the file LICENSE.
# Author(s): Mac Malone, Claude Code
import json
import logging
import argparse
from utils import *

def walk_entries(matrix: TestbedMatrix) -> Iterable[TestbedEntry]:
  for layer in matrix:
    yield from layer['data']

if __name__ == "__main__":
  parser = argparse.ArgumentParser()
  parser.add_argument('matrix',
    help="file containing the JSON testbed matrix")
  parser.add_argument('batch',
    help="batch ID of Pump global analyses")
  parser.add_argument('-o', '--output', required=True,
    help="file to output the global analyses snapshot")
  parser.add_argument('-q', '--quiet', dest="verbosity", action='store_const', const=0, default=1,
    help='print no logging information')
  parser.add_argument('-v', '--verbose', dest="verbosity", action='store_const', const=2,
    help='print verbose logging information')
  args = parser.parse_args()

  configure_logging(args.verbosity)

  with open(args.matrix, 'r') as f:
    entries = list(walk_entries(json.load(f)))
  logging.info(f"Testbed entries: {len(entries)}")

  # Find the usable global analyses
  client = PumpClient()
  finished = set(client.get_batch(args.batch)['job_ids_finished'])
  logging.info(f"Finished jobs in batch: {len(finished)}")

  # The global analyses by job ID. Pump replaces them on each run,
  # so later stages must use this snapshot to plan the same jobs.
  global_outputs = GlobalSnapshot()
  for entry in entries:
    source = source_of_git_url(entry['gitUrl'])
    if source is None:
      logging.error(f"[{entry['jobName']}] Pump cannot fetch {entry['gitUrl']}")
      continue
    global_input = analyze_global_input(source)
    global_id = job_id(global_input)
    job = client.get_job(global_input) if global_id in finished else None
    output = None if job is None else job['output']
    if output is None:
      logging.error(f"[{entry['jobName']}] No global analysis found")
      continue
    global_outputs[global_id] = output

  logging.info(f"Global analyses: {len(global_outputs)} of {len(entries)}")
  with open(args.output, 'w') as f:
    f.write(json.dumps(global_outputs))
