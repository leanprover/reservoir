#!/usr/bin/env python3
# Copyright (c) 2026 Lean FRO LLC. All rights reserved.
# Released under Apache 2.0 license as described in the file LICENSE.
# Author(s): Mac Malone, Claude Code
import re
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
  parser.add_argument('-g', '--globals',
    help="file to output the global analyses snapshot")
  parser.add_argument('-i', '--index',
    help="package index whose versions need not be analyzed again")
  parser.add_argument('-o', '--output-id',
    help="file to output the ID of the created batch")
  parser.add_argument('-c', '--callback-url',
    help="URL for Pump to notify once the batch has stopped")
  parser.add_argument('-t', '--callback-token',
    help="token which authenticates the callback")
  parser.add_argument('--max-age', type=int, default=None,
    help="max age (in seconds) of a reusable build (default: no limit)")
  parser.add_argument('--reuse-failed-builds', action='store_true',
    help="do not run builds again whose stored result is a failure")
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

  # Load the known versions of indexed packages
  known_shas = dict[str, set[str]]()
  if args.index is not None:
    for pkg in load_index(args.index)[0]:
      known_shas[pkg['fullName']] = set(ver['revision'] for ver in pkg['versions'])

  client = PumpClient()
  queries = dict[str, JobQuery]()
  def add_query(input: JobInput, max_age: int | None = None):
    queries.setdefault(job_id(input), mk_query(input, max_age))

  # TODO: Pump cannot be asked to reuse only successful results
  def add_build(input: BuildVersionInput):
    """
    Request a build and, if its last run failed, its variant with `lake update`.
    Failed builds are run again unless the other variant has succeeded.
    Builds which timed out are not.
    """
    job = client.get_job(input)
    if job is None or not build_failed(job):
      add_query(input, args.max_age)
      return
    if input.get('update', False):
      add_query(input, args.max_age if args.reuse_failed_builds else 0)
      return
    update_input = with_update(input)
    update_job = client.get_job(update_input)
    if args.reuse_failed_builds or (update_job is not None and build_succeeded(update_job)):
      add_query(input, args.max_age)
      add_query(update_input, args.max_age)
    else:
      add_query(input, 0)
      retry_update = update_job is not None and build_failed(update_job)
      add_query(update_input, 0 if retry_update else args.max_age)

  # Find the usable global analyses
  finished = set(client.get_batch(args.batch)['job_ids_finished'])
  logging.info(f"Finished jobs in batch: {len(finished)}")

  # The global analyses by job ID. Pump replaces them on each run,
  # so later stages must use this snapshot to plan the same jobs.
  global_outputs = GlobalSnapshot()
  num_failures = 0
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
    version_tags = entry['versionTags']
    tag_pattern = None if version_tags == '' else re.compile(version_tags)
    toolchains = resolve_toolchains([entry['toolchains']])
    index_name = entry['indexName']
    known = set[str]() if index_name is None else known_shas.get(index_name, set())
    # A problem with one package should not prevent the others from running
    try:
      for input in plan_version_jobs(source, output, toolchains, tag_pattern, known):
        if input['type'] == 'build_version':
          add_build(input)
        else:
          add_query(input)
    except Exception:
      logging.exception(f"[{entry['jobName']}] Failed to plan jobs")
      num_failures += 1

  if args.globals is not None:
    with open(args.globals, 'w') as f:
      f.write(json.dumps(global_outputs))

  if num_failures > 0:
    logging.error(f"Failed to plan the jobs of {num_failures} packages")

  jobs = list(queries.values())
  num_builds = sum(1 for job in jobs if job['input']['type'] == 'build_version')
  logging.info(f"Pump jobs: {len(jobs)} ({num_builds} builds)")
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
