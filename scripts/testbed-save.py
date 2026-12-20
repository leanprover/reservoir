#!/usr/bin/env python3
import logging
import json
import argparse
import requests
from utils import *

def delete_registrations(api_url: str, keys: list[str]):
  url = f"{api_url.rstrip('/')}/api/v1/registrations"
  logging.debug(f"Deleting {len(keys)} package registrations using {url}")
  headers = {}
  token = os.getenv('RESERVOIR_AUTH_TOKEN')
  if token:
    headers['Authorization'] = f"Bearer {token}"
  try:
    resp = requests.delete(url, json=keys, headers=headers, timeout=30)
    if resp.status_code == 200:
      logging.info(f"Finished and removed {len(keys)} package registrations")
    else:
      logging.error(f"Failed to delete registrations ({resp.status_code}): {resp.text}")
  except requests.RequestException as e:
    logging.error(f"Failed to delete registrations: {e}")

def is_outdated(pkg: Package, result: PackageResult) -> bool:
  """
  Whether the index recorded an update of the package made after the result analyzed it.
  Must be checked before the package's `updatedAt` is changed.
  """
  return pkg['updatedAt'] > result['analyzedAt']

def add_result_data(pkg: Package, result: PackageResult, indexed: PackageMetadata | None = None):
  """
  Update a package with its testbed result.

  If the result is outdated, `indexed` is the metadata the package had in the index.
  That metadata is then kept and only the builds of the result are saved.
  """
  src = result if indexed is None else indexed
  pkg['name'] = name = ifnone(src['name'], pkg['name'])
  pkg['description'] = ifnone(src['description'], pkg['description'])
  pkg['homepage'] = ifnone(src['homepage'], pkg['homepage'])
  pkg['keywords'] = ifnone(src['keywords'], pkg['keywords'])
  pkg['fullName'] = f"{pkg['owner']}/{name}"
  if indexed is not None:
    logging.warning(f"[{pkg['fullName']}] Package has been updated by a newer run. Only the builds will be saved.")
    add_builds(pkg, [mk_build(ver, build) for ver in walk_versions(result) for build in ver['builds']])
    return
  # Version tags the result could not analyze keep their indexed data
  kept = [ver for ver in pkg['versions'][1:] if ver['tag'] in result['skippedTags']]
  vers = sorted(result['versions'] + kept, key=lambda v: (Version(v['version']), v['date']), reverse=True)
  pkg['versions'] = [result['headVersion']] + vers

if __name__ == "__main__":
  parser = argparse.ArgumentParser()
  parser.add_argument('results',
    help="JSON manifest of results")
  parser.add_argument('index',
    help='directory to output hierarchical index')
  parser.add_argument('-R', '--registrations-url', type=str, nargs='?',
    const='https://reservoir.lean-lang.org',
    help="delete processed registrations from the Reservoir API")
  parser.add_argument('--retries', type=int, default=GH_API_RETRIES,
    help='max consecutive retries of failed GitHub API requests')
  parser.add_argument('-q', '--quiet', dest="verbosity", action='store_const', const=0, default=1,
    help='print no logging information')
  parser.add_argument('-v', '--verbose', dest="verbosity", action='store_const', const=2,
    help='print verbose logging information')
  args = parser.parse_args()

  configure_logging(args.verbosity)
  configure_github_api(args.retries)

  # Load index
  pkgs, aliases = load_index(args.index)
  pkgs = {pkg['fullName']: pkg for pkg in pkgs}

  # Load results
  with open(args.results) as f:
    results: TestbedResults = json.load(f)

  # First update pass
  opt_outs = list[Package]()
  final_pkgs = list[Package]()
  repo_results = dict[str, TestbedResult]()
  for result in results:
    if result['repoId'] is not None:
      repo_results[result['repoId']] = result
    elif result['indexName'] is not None:
      # Update indexed package without repository with result
      pkg = pkgs[result['indexName']]
      outdated = is_outdated(pkg, result)
      if not result['doIndex'] and not outdated:
        opt_outs.append(pkg)
        continue
      add_result_data(pkg, result, package_metadata(pkg) if outdated else None)
      if not outdated:
        # Without a repository, the head is the only record of an update
        pkg['updatedAt'] = max(pkg['updatedAt'], result['headVersion']['date'])
      final_pkgs.append(pkg)
    else:
      logging.error(f"Testbed result without package or repository: {result['name']}")

  # Use GitHub repository data to update packages
  repo_pkgs = dict[str, Package]()
  repo_uses = {k: list[str]() for k in repo_results.keys()}
  repos = query_repos(repo_results.keys())
  for pkg in pkgs.values():
    id = github_repo_id(pkg)
    if id is None or id not in repo_results:
      continue
    # Unify multiple packages using the same repository
    repo_uses[id].append(pkg['fullName'])
    repo_pkg = repo_pkgs.get(id, None)
    if repo_pkg is not None:
      repo_pkg['renames'].append(mk_rename(pkg))
      continue
    repo_pkgs[id] = pkg
    # Update unified package using repository and result
    result = repo_results[id]
    outdated = is_outdated(pkg, result)
    if not result['doIndex'] and not outdated:
      opt_outs.append(pkg)
    repo = repos.get(id, None)
    if repo is None:
      logging.error(f"{pkg['fullName']}: Repository ID '{id}' not found on GitHub")
      continue
    indexed = package_metadata(pkg) if outdated else None
    add_repo_metadata(pkg, repo)
    add_result_data(pkg, result, indexed)
    final_pkgs.append(pkg)
  for id, uses in repo_uses.items():
    if len(uses) < 1: # new repo
      result = repo_results[id]
      if result['doIndex']:
        pkg = package_of_repo(repos[id])
        add_result_data(pkg, result)
        final_pkgs.append(pkg)
    elif len(uses) > 1:
      logging.warning(F"Repository reuse: '{repos[id]['nameWithOwner']}' for {uses}")

  # Save index
  write_index(args.index, final_pkgs, aliases)

  # Remove opt-outs
  for pkg in opt_outs:
    logging.info(f"Index opt-out: {pkg['fullName']}")
    shutil.rmtree(os.path.join(args.index, package_relpath(pkg)))

  # Consume processed registrations
  if args.registrations_url:
    consumed_keys = [r['registrationKey'] for r in results if r.get('registrationKey')]
    if consumed_keys:
      delete_registrations(args.registrations_url, consumed_keys)
