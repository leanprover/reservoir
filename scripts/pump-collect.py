#!/usr/bin/env python3
# Copyright (c) 2026 Lean FRO LLC. All rights reserved.
# Released under Apache 2.0 license as described in the file LICENSE.
# Author(s): Mac Malone, Claude Code
import os
import re
import sys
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
  parser.add_argument('globals',
    help="file with the global analyses snapshot")
  parser.add_argument('batch',
    help="batch ID of Pump results")
  parser.add_argument('-i', '--index',
    help="package index whose versions need not be analyzed again")
  parser.add_argument('-o', '--output', required=True,
    help='file to output the collected results')
  parser.add_argument('--retries', type=int, default=GH_API_RETRIES,
    help='max consecutive retries of failed GitHub API requests')
  parser.add_argument('--prod-cache', action='store_true',
    help='upload build archives to the main build cache')
  parser.add_argument('-q', '--quiet', dest="verbosity", action='store_const', const=0, default=1,
    help='print no logging information')
  parser.add_argument('-v', '--verbose', dest="verbosity", action='store_const', const=2,
    help='print verbose logging information')
  args = parser.parse_args()

  configure_logging(args.verbosity)
  configure_github_api(args.retries)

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

  def cache_archive(name: str, output: BuildVersionOutput, build: BuildResult) -> bool:
    """
    Record the build's archive and upload it to cloud storage.
    Returns whether this did not fail.
    """
    hash = output.get('pack_sha256', None)
    if hash is None:
      return True
    build['archiveHash'] = hash
    if not S3_ENABLED:
      return True
    with tempfile.TemporaryDirectory() as tmp:
      archive = os.path.join(tmp, f"{hash}.barrel")
      try:
        if not client.download_pack(hash, archive):
          # Pump only keeps archives for a while
          logging.warning(f"[{name}] Pump no longer has build archive {hash}")
          return True
        elif filehash(archive) != hash:
          logging.error(f"[{name}] Build archive does not match its recorded hash")
        else:
          upload_build(archive, build['archiveSize'], hash, args.prod_cache)
          return True
      except (requests.RequestException, RuntimeError) as e:
        logging.error(f"[{name}] Failed to cache build archive: {e}")
    return False

  def collect_package(name: str, entry: TestbedEntry, source: JobSource, output: AnalyzeGlobalOutput) -> int:
    """
    Collect the results of a package from the batch.
    Returns the number of results which were missing or could not be handled.
    """
    global num_opt_outs, num_build_results
    num_failures = 0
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
        logging.error(f"[{name}] No result for {input['type']} of {input['sha']}")
        num_failures += 1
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
      logging.warning(f"[{name}] No analysis or commit data for the package head")
      return num_failures
    result = cast(TestbedResult, pkg_result)
    result['repoId'] = entry['repoId']
    result['indexName'] = entry['indexName']
    result['registrationKey'] = entry['registrationKey']
    results.append(result)
    if not result['doIndex']:
      logging.info(f"[{name}] Opted-out of Reservoir")
      num_opt_outs += 1
    elif entry['cacheBuilds']:
      # Builds of a version which was skipped are not part of the result
      saved = set(id(build) for build in walk_builds(result))
      for build_output, build in build_outputs:
        if id(build) in saved and not cache_archive(name, build_output, build):
          num_failures += 1
    return num_failures

  # Collect results
  num_failures = 0
  num_opt_outs = 0
  num_build_results = 0
  results: TestbedResults = list[TestbedResult]()
  for entry in entries:
    name = entry['jobName']
    source = source_of_git_url(entry['gitUrl'])
    if source is None:
      logging.warning(f"[{name}] Pump cannot fetch {entry['gitUrl']}")
      continue
    output = get_global_output(source)
    if output is None:
      logging.warning(f"[{name}] No global analysis found")
      continue
    # A problem with one package should not prevent the others from being collected
    try:
      num_failures += collect_package(name, entry, source, output)
    except Exception:
      logging.exception(f"[{name}] Failed to collect results")
      num_failures += 1

  logging.info(f"Package results: {len(results)} of {len(entries)} ({num_opt_outs} opt-outs)")
  logging.info(f"Build results: {num_build_results}")
  with open(args.output, 'w') as f:
    f.write(json.dumps(results, indent=2))

  if num_failures > 0:
    logging.error(f"Failed to collect {num_failures} results")
    sys.exit(1)
