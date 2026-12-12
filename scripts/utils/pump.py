# Copyright (c) 2026 Lean FRO LLC. All rights reserved.
# Released under Apache 2.0 license as described in the file LICENSE.
# Author(s): Mac Malone, Claude Code
import os
import re
import json
import time
import hashlib
import logging
import requests
from datetime import datetime, timezone
from typing import Any, Container, Iterable, Mapping, TypedDict
from utils.core import *
from utils.manifest import *
from utils.toolchain import *
from utils.repo import *
from utils.package import *

#---
# Job Inputs
#---

# Mirrors the `JobInput` data type of Pump.
# Key order matters: Pump derives the job ID from the serialized input.
JobInput = dict[str, Any]

class JobQuery(TypedDict, total=False):
  input: JobInput
  max_age_seconds: int | None
  min_version: str

# The oldest output version of each job type that the conversions below understand.
MIN_OUTPUT_VERSIONS = {
  'analyze_global': '0.0',
  'analyze_version': '0.0',
  'build_version': '0.1',
}

def github_source(owner: str, repo: str) -> dict[str, str]:
  return {'type': 'github', 'owner': owner, 'repo': repo}

GITHUB_URL_PATTERN = re.compile(r'https://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?')

def source_of_git_url(url: str) -> dict[str, str] | None:
  """Return the Pump source for a Git URL (or `None` if Pump cannot fetch it)."""
  match = GITHUB_URL_PATTERN.fullmatch(url)
  if match is None:
    return None
  return github_source(match.group(1), match.group(2))

def analyze_global_input(source: dict[str, str]) -> JobInput:
  return {'type': 'analyze_global', 'source': source}

def analyze_version_input(source: dict[str, str], sha: str) -> JobInput:
  return {'type': 'analyze_version', 'source': source, 'sha': sha}

def build_version_input(
    source: dict[str, str], sha: str,
    toolchain: str | None = None, update: bool = False,
    ) -> JobInput:
  input: JobInput = {'type': 'build_version', 'source': source, 'sha': sha}
  if toolchain is not None:
    input['override_toolchain'] = toolchain
  if update:
    input['update'] = True
  return input

def with_update(input: JobInput) -> JobInput:
  """Return the variant of a `build_version` input which runs `lake update` first."""
  return build_version_input(input['source'], input['sha'], input.get('override_toolchain', None), update=True)

def job_id(input: JobInput) -> str:
  """Compute the ID Pump assigns to a job with this input."""
  data = json.dumps(input, separators=(',', ':'), ensure_ascii=False)
  return hashlib.sha256(data.encode()).hexdigest()

def mk_query(input: JobInput, max_age: int | None = None) -> JobQuery:
  query: JobQuery = {'input': input, 'min_version': MIN_OUTPUT_VERSIONS[input['type']]}
  if max_age is not None:
    query['max_age_seconds'] = max_age
  return query

#---
# Client
#---

PUMP_URL = (os.environ.get('PUMP_URL') or 'https://pump.lean-lang.org').rstrip('/')
# Credentials of the form `<user>:<password>`
PUMP_AUTH = os.environ.get('PUMP_AUTH', '')

class PumpClient:
  def __init__(self, url: str = PUMP_URL, auth: str = PUMP_AUTH):
    self.url = url.rstrip('/')
    self.session = requests.Session()
    if auth != '':
      user, _, password = auth.partition(':')
      self.session.auth = (user, password)

  def request(self, method: str, endpoint: str, body: Any = None) -> Any:
    resp = self.session.request(method, f"{self.url}/v1/{endpoint}", json=body, timeout=60)
    if resp.status_code == 404:
      return None
    if resp.status_code != 200:
      raise RuntimeError(f"Pump request failed ({resp.status_code}): {resp.text}")
    return resp.json()

  def post_batch(self, jobs: list[JobQuery], callback_url: str | None = None) -> Any:
    body: dict[str, Any] = {'jobs': jobs}
    if callback_url is not None:
      body['callback_url'] = callback_url
      body['callback_compact'] = True
    return self.request('POST', 'batch', body)

  def get_batch(self, id: str) -> Any:
    """Return the compact representation of a batch."""
    batch = self.request('GET', f'batch/{id}?compact=true')
    if batch is None:
      raise RuntimeError(f"Pump batch not found: {id}")
    return batch

  def wait_batch(self, id: str, interval: float = 30, max_errors: int = 10) -> Any:
    """Poll a batch until it has stopped and return its final status."""
    errors = 0
    while True:
      try:
        batch = self.get_batch(id)
        errors = 0
      except (requests.RequestException, RuntimeError) as e:
        errors += 1
        if errors >= max_errors:
          raise
        logging.warning(f"Failed to poll batch ({errors}/{max_errors}): {e}")
      else:
        if not batch['running']:
          return batch
        num_finished = len(batch['job_ids_finished'])
        num_jobs = num_finished + len(batch['job_ids_started']) + len(batch['job_ids_queued'])
        logging.info(f"Waiting on batch: {num_finished}/{num_jobs} jobs finished")
      time.sleep(interval)

  def get_job(self, id: str) -> Any | None:
    """Return the full result of a job (or `None` if it has none)."""
    return self.request('GET', f'job/{id}')

  def job_url(self, id: str) -> str:
    return f"{self.url}/job/{id}"

  def download_pack(self, sha256: str, path: str) -> bool:
    """Download a build archive to a file. Returns whether Pump (still) has it."""
    with self.session.get(f"{self.url}/v1/pack/{sha256}", stream=True, timeout=60) as resp:
      if resp.status_code == 404:
        return False
      if resp.status_code != 200:
        raise RuntimeError(f"Pump request failed ({resp.status_code}): {resp.text}")
      with open(path, 'wb') as f:
        for chunk in resp.iter_content(chunk_size=1024*1024):
          f.write(chunk)
    return True

#---
# Commit Data
#---

class CommitInfo(TypedDict):
  date: str
  hasLicense: bool
  hasReadme: bool

COMMIT_FIELDS = """
  ... on Commit {
    committedDate
    license: file(path: "LICENSE") { oid }
    readme: file(path: "README.md") { oid }
  }
"""

def utc_iso_of_iso(iso: str) -> str:
  return fmt_utc_iso(datetime.fromisoformat(iso).astimezone(timezone.utc))

def query_commits(owner: str, repo: str, shas: Iterable[str]) -> dict[str, CommitInfo]:
  """Fetch the data on commits which Pump does not provide from GitHub."""
  commits = dict[str, CommitInfo]()
  for page in paginate(shas, 50):
    objects = '\n'.join(f'c{i}: object(oid: "{sha}") {{ {COMMIT_FIELDS} }}' for i, sha in enumerate(page))
    query = f'query($owner: String!, $repo: String!) {{ repository(owner: $owner, name: $repo) {{ {objects} }} }}'
    data = query_github_graphql(query, {'owner': owner, 'repo': repo}).get('data', None)
    repo_data = None if data is None else data.get('repository', None)
    if repo_data is None:
      logging.error(f"{owner}/{repo}: failed to query commits from GitHub")
      continue
    for i, sha in enumerate(page):
      commit = repo_data.get(f'c{i}', None)
      if commit is None or 'committedDate' not in commit:
        logging.error(f"{owner}/{repo}: commit {sha} not found on GitHub")
        continue
      commits[sha] = {
        'date': utc_iso_of_iso(commit['committedDate']),
        'hasLicense': commit['license'] is not None,
        'hasReadme': commit['readme'] is not None,
      }
  return commits

#---
# Planning
#---

VERSION_TAG_PATTERN = re.compile(r'v(\d+).*')

def global_version_tags(output: Any) -> dict[str, str]:
  """Return the version tags (and their revisions) from an `analyze_global` output."""
  git = output['git']
  lake = output.get('lake', None)
  if lake is not None:
    tags = lake['version_tags']
  else:
    tags = [tag for tag in git['version_tags'] if VERSION_TAG_PATTERN.match(tag) is not None]
  tag_shas: dict[str, str] = git['tag_shas']
  return {tag: tag_shas[tag] for tag in tags if tag in tag_shas}

def global_do_index(output: Any) -> bool:
  lake = output.get('lake', None)
  return True if lake is None else get_type(lake, 'do_index', bool, True)

def plan_version_jobs(
    source: dict[str, str], output: Any,
    toolchains: Iterable[str | None], tag_pattern: re.Pattern[str] | None = None,
    known_shas: Container[str] = (),
    ) -> list[JobInput]:
  """
  Determine the version-specific jobs to run for a package
  from its `analyze_global` output.

  A `None` toolchain builds on the toolchain of the package.
  Builds on any other toolchain run `lake update` first.
  Without a tag pattern, the head of the default branch is built.
  Otherwise, the version tags matching the pattern are.
  Revisions in `known_shas` are not analyzed again.
  """
  head: str = output['git']['default_branch_sha']
  head_toolchain: str | None = output['toolchain']['declared']
  if head_toolchain is not None:
    head_toolchain = normalize_toolchain(head_toolchain)
  jobs = [analyze_version_input(source, head)]
  if not global_do_index(output):
    return jobs
  build_shas = list[str]()
  if tag_pattern is None:
    build_shas.append(head)
  for tag, sha in global_version_tags(output).items():
    if sha != head and sha not in known_shas:
      jobs.append(analyze_version_input(source, sha))
    if tag_pattern is not None and tag_pattern.search(tag) is not None:
      build_shas.append(sha)
  for sha in dict.fromkeys(build_shas):
    for toolchain in toolchains:
      # Only the toolchain of the head is known at this point
      same_toolchain = toolchain is None or (sha == head and toolchain == head_toolchain)
      jobs.append(build_version_input(source, sha, toolchain, update=not same_toolchain))
  return list({job_id(job): job for job in jobs}.values())

#---
# Results
#---

def build_succeeded(job: Any) -> bool:
  """Return whether a `build_version` job result records a successful build."""
  output = job.get('output', None)
  build = None if output is None else output.get('build', None)
  return build is not None and build['success']

def log_contains(job: Any, text: str) -> bool:
  return any(text in line[2] for line in job.get('log', None) or [])

def step_outcome(job: Any, name: str) -> bool | None:
  """
  Return whether a step of a `build_version` job succeeded.
  Returns `None` if the step did not run or Lake lacks its command.
  """
  output = job['output']
  step = output.get(name, None)
  if step is None:
    return None
  if step['success']:
    return True
  if output.get(f'check_{name}', None) is None and log_contains(job, f"unknown command '{name}'"):
    return None
  return False

def mk_build_result(job: Any, url: str | None = None) -> BuildResult | None:
  """Convert a `build_version` job result into a Reservoir build result."""
  output = job.get('output', None)
  if output is None:
    return None
  updated = output.get('update', None) is not None
  toolchain = job['input'].get('override_toolchain', None)
  if toolchain is None and updated:
    # `lake update` may change the toolchain
    toolchain = (output.get('updated_toolchain', None) or {}).get('declared', None)
  if toolchain is None:
    toolchain = output['toolchain']['declared']
  if toolchain is None:
    return None
  built = step_outcome(job, 'build')
  # TODO: Pump runs tests and lints even if the build failed
  failed = built is False
  return {
    'built': built,
    'tested': None if failed else step_outcome(job, 'test'),
    'linted': None if failed else step_outcome(job, 'lint'),
    'toolchain': normalize_toolchain(toolchain),
    'requiredUpdate': updated,
    'archiveSize': output.get('pack_size', None),
    # Set once the archive is known to be worth caching
    'archiveHash': None,
    'runAt': utc_iso_of_iso(output['started']),
    'url': url,
  }

def mk_version(
    sha: str, tag: str | None, commit: CommitInfo,
    output: Any, builds: list[BuildResult], head: bool = False,
    ) -> PackageVersion:
  """Convert an `analyze_version` output into a Reservoir package version."""
  lake = output.get('lake', None)
  toolchain = output['toolchain']['declared']
  manifest = Manifest(output.get('manifest', None))
  ver: PackageVersion = {
    'date': commit['date'],
    'revision': sha,
    'tag': tag,
    'version': '0.0.0',
    'toolchain': None if toolchain is None else normalize_toolchain(toolchain),
    'dependencies': manifest.dependencies,
    'platformIndependent': None,
    'license': None,
    'licenseFiles': [],
    'readmeFile': None,
    'builds': builds,
  }
  if lake is not None:
    ver['version'] = get_type(lake, 'version', str, '0.0.0')
    ver['platformIndependent'] = get_type(lake, 'platform_independent', bool, None)
    license = get_type(lake, 'license', str)
    ver['license'] = filter_license(license) if head else filter_ws(license)
    ver['licenseFiles'] = list(get_type_values(lake, 'license_files', str))
    ver['readmeFile'] = get_type(lake, 'readme_file', str)
  elif not head:
    ver['licenseFiles'] = ['LICENSE'] if commit['hasLicense'] else []
    ver['readmeFile'] = 'README.md' if commit['hasReadme'] else None
  return ver

def mk_package_result(
    output: Any,
    versions: Mapping[str, Any],
    builds: Mapping[str, list[BuildResult]],
    commits: Mapping[str, CommitInfo],
    known: Mapping[str, PackageVersionMetadata] = {},
    ) -> PackageResult | None:
  """
  Convert the Pump results for a package into a Reservoir package result.

  Takes the package's `analyze_global` output along with
  its `analyze_version` outputs, build results, and commit data by revision.
  Versions without an output reuse their metadata in `known`.
  Returns `None` if there is no such data for the head of the default branch.
  """
  git = output['git']
  lake = output.get('lake', None)
  head: str = git['default_branch_sha']
  tags = global_version_tags(output)
  head_tag = next((tag for tag, sha in git['tag_shas'].items() if sha == head), None)
  head_output = versions.get(head, None)
  head_builds = builds.get(head, [])
  if head_output is not None and head in commits:
    head_version = mk_version(head, head_tag, commits[head], head_output, head_builds, head=True)
  elif head in known:
    head_version: PackageVersion = {**known[head], 'tag': head_tag, 'builds': head_builds}
  else:
    return None
  result: PackageResult = {
    'name': None,
    'doIndex': True,
    'homepage': None,
    'description': None,
    'keywords': None,
    'headVersion': head_version,
    'versions': [],
  }
  if lake is not None:
    name = get_type(lake, 'name', str)
    if name is not None:
      result['name'] = unescape_name(name)
    result['doIndex'] = get_type(lake, 'do_index', bool, True)
    result['homepage'] = filter_ws(get_type(lake, 'homepage', str))
    result['description'] = filter_ws(get_type(lake, 'description', str))
    result['keywords'] = list(get_type_values(lake, 'keywords', str))
  elif head_output is not None:
    result['name'] = Manifest(head_output.get('manifest', None)).name
  if result['doIndex']:
    for tag, sha in tags.items():
      ver_builds = builds.get(sha, [])
      if sha in known and sha not in versions:
        result['versions'].append({**known[sha], 'tag': tag, 'builds': ver_builds})
      elif sha in versions and sha in commits:
        result['versions'].append(mk_version(sha, tag, commits[sha], versions[sha], ver_builds))
      else:
        logging.error(f"Skipping version {tag}: no analysis or commit data for {sha}")
  return result
