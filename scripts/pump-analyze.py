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
  parser.add_argument('-o', '--output-id',
    help="file to output the ID of the created batch")
  parser.add_argument('-c', '--callback-url',
    help="URL for Pump to notify once the batch has stopped")
  parser.add_argument('-t', '--callback-token',
    help="token which authenticates the callback")
  parser.add_argument('--max-age', type=int, default=0,
    help="max age (in seconds) of a reusable analysis")
  parser.add_argument('-w', '--wait', action='store_true',
    help="wait for the batch to stop before exiting")
  parser.add_argument('--poll-interval', type=float, default=30,
    help="seconds between checks on the batch when waiting")
  parser.add_argument('-n', '--dry-run', action='store_true',
    help="output the jobs instead of submitting them")
  parser.add_argument('-q', '--quiet', dest="verbosity", action='store_const', const=0, default=1,
    help='print no logging information')
  parser.add_argument('-v', '--verbose', dest="verbosity", action='store_const', const=2,
    help='print verbose logging information')
  args = parser.parse_args()

  configure_logging(args.verbosity)

  with open(args.matrix, 'r') as f:
    entries = list(walk_entries(json.load(f)))
  logging.info(f"Testbed entries: {len(entries)}")

  client = PumpClient()
  queries = dict[str, JobQuery]()
  for entry in entries:
    source = source_of_git_url(entry['gitUrl'])
    if source is None:
      logging.error(f"[{entry['jobName']}] Pump cannot fetch {entry['gitUrl']}")
      continue
    input = analyze_global_input(source)
    queries.setdefault(job_id(input), mk_query(input, args.max_age))

  jobs = list(queries.values())
  logging.info(f"Pump jobs: {len(jobs)}")
  if args.dry_run:
    print(json.dumps(jobs))
  else:
    batch = client.post_batch(jobs, args.callback_url, args.callback_token)
    logging.info(f"Created batch {batch['id']}")
    if args.output_id is not None:
      with open(args.output_id, 'w') as f:
        f.write(batch['id'])
    if args.wait:
      client.wait_batch(batch['id'], args.poll_interval)
      logging.info(f"Batch {batch['id']} has stopped")
