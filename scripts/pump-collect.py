#!/usr/bin/env python3
# Copyright (c) 2026 Lean FRO LLC. All rights reserved.
# Released under Apache 2.0 license as described in the file LICENSE.
# Author(s): Mac Malone, Claude Code
import os
import re
import json
import logging
import argparse
import tempfile
import requests
from utils import *

def walk_entries(matrix: TestbedMatrix) -> Iterable[TestbedEntry]:
  for layer in matrix:
    yield from layer['data']

if __name__ == "__main__":
  parser = argparse.ArgumentParser()
  parser.add_argument('matrix',
    help="file containing the JSON testbed matrix")
  parser.add_argument('batch',
    help="batch ID of Pump results")
  parser.add_argument('-i', '--index',
    help="package index whose versions need not be analyzed again")
  parser.add_argument('-g', '--globals', required=True,
    help="file with the global analyses snapshot")
  parser.add_argument('-o', '--output', required=True,
    help='file to output the collected results')
  parser.add_argument('--prod-cache', action='store_true',
    help='upload build archives to the main build cache')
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
  known_vers = dict[str, dict[str, PackageVersionMetadata]]()
  if args.index is not None:
    for pkg in load_index(args.index)[0]:
      known_vers[pkg['fullName']] = {ver['revision']: version_metadata(ver) for ver in pkg['versions']}

  # Find the jobs with usable results
  client = PumpClient()
  finished = set(client.get_batch(args.batch)['job_ids_finished'])
  logging.info(f"Finished jobs in batch: {len(finished)}")
  def is_finished(input: JobInput) -> bool:
    return job_id(input) in finished

  # Pump replaces global analyses on each run,
  # so the jobs of the batch can only be found again from those which planned it.
  with open(args.globals, 'r') as f:
    global_outputs: GlobalSnapshot = json.load(f)
  def get_global_output(source: JobSource) -> AnalyzeGlobalOutput | None:
    return global_outputs.get(job_id(analyze_global_input(source)), None)

  if not S3_ENABLED:
    logging.warning("No cloud storage configured; will not retain build archives")

  def cache_archive(name: str, output: BuildVersionOutput, build: BuildResult):
    """Record the build's archive and upload it to cloud storage."""
    hash = output.get('pack_sha256', None)
    if hash is None:
      return
    build['archiveHash'] = hash
    if not S3_ENABLED:
      return
    with tempfile.TemporaryDirectory() as tmp:
      archive = os.path.join(tmp, f"{hash}.barrel")
      try:
        if not client.download_pack(hash, archive):
          # Pump only keeps archives for a while
          logging.warning(f"[{name}] Pump no longer has build archive {hash}")
          return
        elif filehash(archive) != hash:
          logging.error(f"[{name}] Build archive does not match its recorded hash")
        else:
          upload_build(archive, build['archiveSize'], hash, args.prod_cache)
          return
      except (requests.RequestException, RuntimeError) as e:
        logging.error(f"[{name}] Failed to cache build archive: {e}")
    build['archiveHash'] = None

  num_opt_outs = 0
  num_build_results = 0
  results: TestbedResults = list[TestbedResult]()
  for entry in entries:
    name = entry['jobName']
    source = source_of_git_url(entry['gitUrl'])
    if source is None:
      continue
    output = get_global_output(source)
    if output is None:
      logging.warning(f"[{name}] No global analysis found")
      continue
    version_tags = entry['versionTags']
    tag_pattern = None if version_tags == '' else re.compile(version_tags)
    toolchains = resolve_toolchains([entry['toolchains']])
    index_name = entry['indexName']
    known = dict[str, PackageVersionMetadata]() if index_name is None else known_vers.get(index_name, {})
    versions = dict[str, AnalyzeVersionOutput]()
    builds = dict[str, list[BuildResult]]()
    build_outputs = list[tuple[BuildVersionOutput, BuildResult]]()
    for input in plan_version_jobs(source, output, toolchains, tag_pattern, known):
      if not is_finished(input):
        logging.warning(f"[{name}] No result for {input['type']} of {input['sha']}")
        continue
      if input['type'] == 'analyze_version':
        job = client.get_job(input)
        if job is not None and job['output'] is not None:
          versions[input['sha']] = job['output']
        continue
      # The build may also have been run with `lake update`
      build_inputs = [input]
      if not input.get('update', False) and is_finished(with_update(input)):
        build_inputs.append(with_update(input))
      for build_input in build_inputs:
        job = client.get_job(build_input)
        build = None if job is None else mk_build_result(job, client.job_url(job['id']))
        if job is not None and job['output'] is not None and build is not None:
          builds.setdefault(input['sha'], []).append(build)
          build_outputs.append((job['output'], build))
          num_build_results += 1
    head = output['git']['default_branch_sha']
    new_shas = [sha for sha in global_version_tags(output).values() if sha not in known]
    commits = query_commits(source['owner'], source['repo'], dict.fromkeys([head] + new_shas))
    pkg_result = mk_package_result(output, versions, builds, commits, known)
    if pkg_result is None:
      logging.error(f"[{name}] No analysis or commit data for the package head")
      continue
    result = cast(TestbedResult, pkg_result)
    result['repoId'] = entry['repoId']
    result['indexName'] = entry['indexName']
    result['registrationKey'] = entry['registrationKey']
    results.append(result)
    if not result['doIndex']:
      logging.info(f"[{name}] Opted-out of Reservoir")
      num_opt_outs += 1
    elif entry['cacheBuilds']:
      for build_output, build in build_outputs:
        cache_archive(name, build_output, build)

  logging.info(f"Package results: {len(results)} ({num_opt_outs} opt-outs)")
  logging.info(f"Build results: {num_build_results}")
  with open(args.output, 'w') as f:
    f.write(json.dumps(results, indent=2))
