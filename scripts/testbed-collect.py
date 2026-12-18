#!/usr/bin/env python3
from utils import *
from typing import TypedDict
import json
import argparse
import shutil
import zipfile
import sys
import os

class Job(TypedDict):
  id: int
  name: str

TESTBED_REPO = "leanprover/reservoir"
def query_jobs(repo: str, run_id: int, run_attempt: int = 1) -> 'list[Job]':
  endpoint = f"repos/{repo}/actions/runs/{run_id}/attempts/{run_attempt}/jobs"
  return list(query_github_list(endpoint, 'jobs'))

def query_artifacts(repo: str, run_id: int) -> dict[str, int]:
  """Return the IDs of the (latest, unexpired) artifacts of a run by name."""
  artifacts = query_github_list(f"repos/{repo}/actions/runs/{run_id}/artifacts", 'artifacts')
  artifacts = sorted(artifacts, key=lambda a: a['created_at'])
  return {a['name']: a['id'] for a in artifacts if not a['expired']}

def download_artifact(repo: str, id: int, dir: str):
  os.makedirs(dir, exist_ok=True)
  archive = os.path.join(dir, f"{id}.zip")
  download_github_api(f"repos/{repo}/actions/artifacts/{id}/zip", archive)
  with zipfile.ZipFile(archive) as f:
    f.extractall(dir)
  os.remove(archive)

def walk_entries(matrix: TestbedMatrix) -> Iterable[TestbedEntry]:
  for layer in matrix:
    yield from layer['data']

def mk_testbed_result(entry: TestbedEntry, pkg_result: PackageResult) -> TestbedResult:
  result = cast(TestbedResult, pkg_result)
  result['repoId'] = entry['repoId']
  result['indexName'] = entry['indexName']
  result['registrationKey'] = entry['registrationKey']
  return result

if __name__ == "__main__":
  parser = argparse.ArgumentParser()
  parser.add_argument('results',
    help="directory to store testbed results")
  parser.add_argument('run_id', type=int,
    help="testbed run ID")
  parser.add_argument('run_attempt', nargs='?', type=int, default=1,
    help="testbed run attempt")
  parser.add_argument('-m', '--matrix',
    help="file containing the JSON build matrix")
  parser.add_argument('-o', '--output',
    help='file to output the collected results')
  parser.add_argument('-R', '--repo', default=TESTBED_REPO,
    help='repository with testbed jobs')
  parser.add_argument('--prod-cache', action='store_true',
    help='upload builds to main build cache')
  parser.add_argument('--retries', type=int, default=GH_API_RETRIES,
    help='max consecutive retries of failed GitHub API requests')
  parser.add_argument('-q', '--quiet', dest="verbosity", action='store_const', const=0, default=1,
    help='print no logging information')
  parser.add_argument('-v', '--verbose', dest="verbosity", action='store_const', const=2,
    help='print verbose logging information')
  args = parser.parse_args()

  configure_logging(args.verbosity)
  configure_github_api(args.retries)

  if not S3_ENABLED:
    logging.warning("No cloud storage configured. Build archives will not be saved.")

  jobs = query_jobs(args.repo, args.run_id, args.run_attempt)
  def find_testbed_job_id(name: str) -> int | None:
    return next((job['id'] for job in jobs if job['name'].split(' / ')[-1] == name), None)
  artifacts = query_artifacts(args.repo, args.run_id)

  # Load testbed matrix
  matrix_file = args.matrix
  if matrix_file is None:
    matrix_file = os.path.join(args.results, 'matrix.json')
    if not os.path.exists(matrix_file):
      matrix_id = artifacts.get('matrix', None)
      if matrix_id is None:
        raise RuntimeError("Matrix artifact not found")
      download_artifact(args.repo, matrix_id, args.results)
  with open(matrix_file, 'r') as f:
    matrix: TestbedMatrix = json.load(f)
  entries = list(walk_entries(matrix))
  logging.info(f"Testbed entries: {len(entries)}")

  # Collect results
  num_failures = 0
  rate_limited = False
  num_opt_outs = 0
  num_build_results = 0
  results: TestbedResults = list[TestbedResult]()
  archive_sizes = list[int]()
  for entry in entries:
    logging.debug(f"[{entry['jobName']}] Collecting results...")
    jobId = find_testbed_job_id(entry['jobName'])
    if jobId is None:
      logging.error(f"[{entry['jobName']}] Job ID not found")
      continue
    url = f"https://github.com/{TESTBED_REPO}/actions/runs/{args.run_id}/job/{jobId}#step:4:1"
    artifact_dir = os.path.join(args.results, entry['artifact'])
    artifact_id = artifacts.get(entry['artifact'], None)
    if artifact_id is None:
      logging.warning(f"[{entry['jobName']}] No artifact found")
      continue
    if rate_limited:
      num_failures += 1
      continue
    try:
      download_artifact(args.repo, artifact_id, artifact_dir)
    except (GitHubError, zipfile.BadZipFile) as e:
      logging.error(f"[{entry['jobName']}] Failed to download artifact: {e}")
      shutil.rmtree(artifact_dir, ignore_errors=True)
      rate_limited = isinstance(e, GitHubRateLimitError)
      num_failures += 1
      continue
    result_file = os.path.join(artifact_dir, 'result.json')
    try:
      with open(result_file, 'r') as f:
        result: TestbedResult = mk_testbed_result(entry, json.load(f))
    except (FileNotFoundError, json.JSONDecodeError):
      logging.warning(f"[{entry['jobName']}] No result found")
      shutil.rmtree(artifact_dir)
      continue
    results.append(result)
    if not result['doIndex']:
      logging.info(f"[{entry['jobName']}] Opted-out of Reservoir")
      num_opt_outs +=1
    for build in walk_builds(result):
      build['url'] = url
      num_build_results += 1
      archive_size = build.get('archiveSize', None)
      if archive_size is not None:
        archive_sizes.append(archive_size)
      archive_hash = build.get('archiveHash', None)
      if archive_hash is None:
        continue
      archive = os.path.join(artifact_dir, f"{archive_hash}.barrel")
      if not os.path.exists(archive):
        logging.error(f"[{entry['jobName']}] Hash recorded for build archive, but file not found")
        continue
      content_hash = filehash(archive)
      if content_hash != archive_hash:
        logging.error(f"[{entry['jobName']}] Build archive hash does not matched recorded hash")
        continue
      if result['doIndex'] and S3_ENABLED:
        upload_build(archive, archive_size, archive_hash, args.prod_cache)
    shutil.rmtree(artifact_dir)

  # Print stats
  logging.info(f"Package results: {len(results)} ({num_opt_outs} opt-outs)")
  num_archives = len(archive_sizes)
  logging.info(f"Build results: {num_build_results} ({num_archives} with archives)")
  total_size = sum(archive_sizes)
  logging.info(f'Total size of build archives: {fmt_bytes(total_size)} ({total_size} bytes)')
  avg = 0 if num_archives == 0 else round(total_size/num_archives)
  logging.info(f'Average build archive size: {fmt_bytes(avg)} ({avg} bytes)')

  # Output results
  result_file = ifnone(args.output, os.path.join(args.results, 'results.json'))
  with open(result_file, 'w') as f:
    f.write(json.dumps(results, indent=2))

  if num_failures > 0:
    logging.error(f"Failed to download {num_failures} artifacts")
    sys.exit(1)
