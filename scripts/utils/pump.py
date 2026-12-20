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
from typing import Any, Container, Iterable, Literal, Mapping, NotRequired, TypedDict, overload
from utils.core import *
from utils.manifest import *
from utils.toolchain import *
from utils.repo import *
from utils.package import *

#---
# Job Inputs
#---

# These mirror the data types of Pump.
# Key order matters: Pump derives the job ID from the serialized input.

class JobSource(TypedDict):
  type: Literal['github']
  owner: str
  repo: str

class AnalyzeGlobalInput(TypedDict):
  type: Literal['analyze_global']
  source: JobSource

class AnalyzeVersionInput(TypedDict):
  type: Literal['analyze_version']
  source: JobSource
  sha: str

class BuildVersionInput(TypedDict):
  type: Literal['build_version']
  source: JobSource
  sha: str
  override_toolchain: NotRequired[str]
  update: NotRequired[bool]
  build: NotRequired[bool]
  lint: NotRequired[bool]
  test: NotRequired[bool]

VersionJobInput = AnalyzeVersionInput | BuildVersionInput
JobInput = AnalyzeGlobalInput | VersionJobInput

class JobQuery(TypedDict):
  input: JobInput
  max_age_seconds: NotRequired[int]
  min_version: NotRequired[str]

# The oldest output version of each job type that the conversions below understand.
MIN_OUTPUT_VERSIONS = {
  'analyze_global': '0.0',
  'analyze_version': '0.0',
  'build_version': '0.2',
}

def github_source(owner: str, repo: str) -> JobSource:
  return {'type': 'github', 'owner': owner, 'repo': repo}

GITHUB_URL_PATTERN = re.compile(r'https://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?')

def source_of_git_url(url: str) -> JobSource | None:
  """Return the Pump source for a Git URL (or `None` if Pump cannot fetch it)."""
  match = GITHUB_URL_PATTERN.fullmatch(url)
  if match is None:
    return None
  return github_source(match.group(1), match.group(2))

def analyze_global_input(source: JobSource) -> AnalyzeGlobalInput:
  return {'type': 'analyze_global', 'source': source}

def analyze_version_input(source: JobSource, sha: str) -> AnalyzeVersionInput:
  return {'type': 'analyze_version', 'source': source, 'sha': sha}

def build_version_input(
    source: JobSource, sha: str,
    toolchain: str | None = None, update: bool = False,
    ) -> BuildVersionInput:
  input: BuildVersionInput = {'type': 'build_version', 'source': source, 'sha': sha}
  if toolchain is not None:
    input['override_toolchain'] = toolchain
  if update:
    input['update'] = True
  return input

def with_update(input: BuildVersionInput) -> BuildVersionInput:
  """Return the variant of a build input which runs `lake update` first."""
  toolchain = input.get('override_toolchain', None)
  return build_version_input(input['source'], input['sha'], toolchain, update=True)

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
# Job Outputs
#---

# These mirror the output formats of impeller.

class ToolchainInfo(TypedDict):
  declared: str | None
  active: str | None
  githash: str | None

class JobOutput(TypedDict):
  version: str
  app_version: str
  started: str
  finished: str

class GlobalGit(TypedDict):
  default_branch: str
  default_branch_sha: str
  version_tags: list[str]
  tag_shas: dict[str, str]

class GlobalLake(TypedDict):
  description: str
  do_index: bool
  homepage: str
  keywords: list[str]
  name: str
  version_tags: list[str]

class GlobalGitHub(TypedDict):
  name: str
  full_name: str
  owner: str
  description: str | None
  fork: bool
  html_url: str
  clone_url: str
  homepage: str | None
  forks_count: int
  stargazers_count: int
  subscribers_count: int
  default_branch: str
  topics: list[str]
  archived: bool
  disabled: bool
  pushed_at: str
  created_at: str
  updated_at: str
  license_spdx_id: str | None

class AnalyzeGlobalOutput(JobOutput):
  toolchain: ToolchainInfo
  git: GlobalGit
  lake: GlobalLake | None
  github: GlobalGitHub | None

class VersionLake(TypedDict):
  license: str | None
  license_files: list[str]
  platform_independent: bool | None
  readme_file: str | None
  version: str

class AnalyzeVersionOutput(JobOutput):
  sha: str
  toolchain: ToolchainInfo
  # The contents of `lake-manifest.json` verbatim
  manifest: Any | None
  lake: VersionLake | None
  check_build: bool | None
  check_test: bool | None
  check_lint: bool | None

class BuildStep(TypedDict):
  success: bool
  started: str
  finished: str
  # Added in output version 0.2
  timed_out: NotRequired[bool]

# A key named `update` cannot be declared with the class syntax
BuildUpdateOutput = TypedDict('BuildUpdateOutput', {
  # Added in output version 0.1
  'update': NotRequired[BuildStep | None],
})

class BuildVersionOutput(JobOutput, BuildUpdateOutput):
  sha: str
  toolchain: ToolchainInfo
  check_build: bool | None
  check_test: bool | None
  check_lint: bool | None
  build: BuildStep | None
  test: BuildStep | None
  lint: BuildStep | None
  # Added in output version 0.1
  updated_toolchain: NotRequired[ToolchainInfo | None]
  updated_manifest: NotRequired[Any | None]
  pack: NotRequired[BuildStep | None]
  pack_size: NotRequired[int | None]
  pack_sha256: NotRequired[str | None]

# The global analyses a testbed run is planned from (by job ID)
GlobalSnapshot = dict[str, AnalyzeGlobalOutput]

#---
# Job Results & Batches
#---

# The source of a line (Pump, stdout, or stderr), its time, and its text
LogLine = tuple[int, int, str]

class JobResultBase(TypedDict):
  id: str
  version: str
  app_version: str
  queued: str
  started: str
  finished: str
  exit_code: int
  log: list[LogLine] | None

class AnalyzeGlobalResult(JobResultBase):
  input: AnalyzeGlobalInput
  output: AnalyzeGlobalOutput | None

class AnalyzeVersionResult(JobResultBase):
  input: AnalyzeVersionInput
  output: AnalyzeVersionOutput | None

class BuildVersionResult(JobResultBase):
  input: BuildVersionInput
  output: BuildVersionOutput | None

class JobStatus(TypedDict):
  id: str
  input: JobInput
  queued: str | None
  started: str | None
  finished: str | None

class BatchRequest(TypedDict):
  jobs: list[JobQuery]
  callback_url: NotRequired[str]
  callback_headers: NotRequired[dict[str, str]]
  callback_compact: NotRequired[bool]

class BatchBase(TypedDict):
  id: str
  created: str
  running: bool
  # Pump hides the callback data from unauthenticated clients
  callback_url: str | None
  callback_headers: dict[str, str]
  callback_compact: bool

class Batch(BatchBase):
  jobs: dict[str, JobStatus]

class CompactBatch(BatchBase):
  job_ids_queued: list[str]
  job_ids_started: list[str]
  job_ids_finished: list[str]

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

  def request(self, method: str, endpoint: str, body: object = None) -> Any:
    """Return the JSON of a response (or `None` if nothing was found)."""
    resp = self.session.request(method, f"{self.url}/v1/{endpoint}", json=body, timeout=60)
    if resp.status_code == 404:
      return None
    if resp.status_code != 200:
      raise RuntimeError(f"Pump request failed ({resp.status_code}): {resp.text}")
    return resp.json()

  def post_batch(
      self, jobs: list[JobQuery],
      callback_url: str | None = None, callback_token: str | None = None,
      ) -> Batch:
    """
    Create a batch of jobs. Once it has stopped, Pump notifies the callback URL,
    authenticating itself with the callback token (if any).
    """
    body: BatchRequest = {'jobs': jobs}
    if callback_url is not None:
      body['callback_url'] = callback_url
      body['callback_compact'] = True
      if callback_token is not None:
        body['callback_headers'] = {'Authorization': f'Bearer {callback_token}'}
    return self.request('POST', 'batch', body)

  def get_batch(self, id: str) -> CompactBatch:
    """Return the compact representation of a batch."""
    batch = self.request('GET', f'batch/{id}?compact=true')
    if batch is None:
      raise RuntimeError(f"Pump batch not found: {id}")
    return batch

  def wait_batch(self, id: str, interval: float = 30, max_errors: int = 10) -> CompactBatch:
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

  @overload
  def get_job(self, input: AnalyzeGlobalInput) -> AnalyzeGlobalResult | None: ...

  @overload
  def get_job(self, input: AnalyzeVersionInput) -> AnalyzeVersionResult | None: ...

  @overload
  def get_job(self, input: BuildVersionInput) -> BuildVersionResult | None: ...

  def get_job(self, input: JobInput) -> Any | None:
    """Return the latest result of a job (or `None` if it has none)."""
    return self.request('GET', f'job/{job_id(input)}')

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
    if data is None:
      raise GitHubError(f"{owner}/{repo}: failed to query commits")
    repo_data = data.get('repository', None)
    if repo_data is None:
      logging.error(f"{owner}/{repo}: repository not found on GitHub")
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

def declared_toolchain(info: ToolchainInfo | None) -> str | None:
  """Return the (normalized) toolchain a package declares (if any)."""
  toolchain = None if info is None else info['declared']
  # A `lean-toolchain` file may be empty
  if toolchain is None or toolchain.strip() == '':
    return None
  return normalize_toolchain(toolchain.strip())

def global_version_tags(output: AnalyzeGlobalOutput) -> dict[str, str]:
  """Return the version tags (and their revisions) from an `analyze_global` output."""
  git = output['git']
  lake = output['lake']
  if lake is not None:
    tags = lake['version_tags']
  else:
    tags = [tag for tag in git['version_tags'] if VERSION_TAG_PATTERN.match(tag) is not None]
  tag_shas = git['tag_shas']
  return {tag: tag_shas[tag] for tag in tags if tag in tag_shas}

def global_do_index(output: AnalyzeGlobalOutput) -> bool:
  lake = output['lake']
  return True if lake is None else lake['do_index']

def plan_version_jobs(
    source: JobSource, output: AnalyzeGlobalOutput,
    toolchains: Iterable[str | None], tag_pattern: re.Pattern[str] | None = None,
    known_shas: Container[str] = (),
    ) -> list[VersionJobInput]:
  """
  Determine the version-specific jobs to run for a package
  from its `analyze_global` output.

  A `None` toolchain builds on the toolchain of the package.
  Builds on any other toolchain run `lake update` first.
  Without a tag pattern, the head of the default branch is built.
  Otherwise, the version tags matching the pattern are.
  Revisions in `known_shas` are not analyzed again.
  """
  head = output['git']['default_branch_sha']
  head_toolchain = declared_toolchain(output['toolchain'])
  jobs: list[VersionJobInput] = [analyze_version_input(source, head)]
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

def build_succeeded(job: BuildVersionResult) -> bool:
  """Return whether a build job result records a successful build."""
  output = job['output']
  build = None if output is None else output['build']
  return build is not None and build['success']

def step_timed_out(step: BuildStep | None) -> bool:
  return step is not None and step.get('timed_out', False)

def build_failed(job: BuildVersionResult) -> bool:
  """
  Return whether a build job result records a build which failed on its own.
  A build which timed out (or whose `lake update` did) is not such a failure.
  """
  output = job['output']
  if output is None:
    return True
  build = output['build']
  if build is None or build['success']:
    return False
  return not (step_timed_out(build) or step_timed_out(output.get('update', None)))

def log_contains(log: list[LogLine] | None, text: str) -> bool:
  return any(text in line[2] for line in log or [])

def step_outcome(
    name: str, step: BuildStep | None, check: bool | None,
    log: list[LogLine] | None,
    ) -> bool | None:
  """
  Return whether a step of a build job succeeded,
  given the result of its `lake check-*` command and the log of the job.
  Returns `None` if the step did not run, timed out, or Lake lacks its command.
  """
  if step is None or step_timed_out(step):
    return None
  if step['success']:
    return True
  if check is None and log_contains(log, f"unknown command '{name}'"):
    return None
  return False

def mk_build_result(job: BuildVersionResult, url: str | None = None) -> BuildResult | None:
  """Convert a build job result into a Reservoir build result."""
  output = job['output']
  if output is None:
    return None
  updated = output.get('update', None) is not None
  updated_toolchain = output.get('updated_toolchain', None)
  toolchain = job['input'].get('override_toolchain', None)
  if toolchain is None and updated_toolchain is not None:
    # `lake update` may change the toolchain
    toolchain = declared_toolchain(updated_toolchain)
  if toolchain is None:
    toolchain = declared_toolchain(output['toolchain'])
  if toolchain is None:
    return None
  log = job['log']
  build = output['build']
  built = step_outcome('build', build, output['check_build'], log)
  if step_timed_out(output.get('update', None)):
    # The build ran without its dependencies having been updated
    built = None
  # TODO: Pump runs tests and lints even if the build did not succeed
  unbuilt = build is not None and not build['success']
  tested = step_outcome('test', output['test'], output['check_test'], log)
  linted = step_outcome('lint', output['lint'], output['check_lint'], log)
  return {
    'built': built,
    'tested': None if unbuilt else tested,
    'linted': None if unbuilt else linted,
    'toolchain': normalize_toolchain(toolchain),
    'requiredUpdate': updated,
    'archiveSize': output.get('pack_size', None),
    # Set once the archive is known to be worth caching
    'archiveHash': None,
    'runAt': utc_iso_of_iso(output['started']),
    'url': url,
    'oldArchiveHashes': [],
  }

def mk_version(
    sha: str, tag: str | None, commit: CommitInfo,
    output: AnalyzeVersionOutput, builds: list[BuildResult], head: bool = False,
    ) -> PackageVersion:
  """Convert an `analyze_version` output into a Reservoir package version."""
  lake = output['lake']
  toolchain = declared_toolchain(output['toolchain'])
  manifest = Manifest(output['manifest'])
  ver: PackageVersion = {
    'date': commit['date'],
    'revision': sha,
    'tag': tag,
    'version': '0.0.0',
    'toolchain': toolchain,
    'dependencies': manifest.dependencies,
    'platformIndependent': None,
    'license': None,
    'licenseFiles': [],
    'readmeFile': None,
    'builds': builds,
  }
  if lake is not None:
    ver['version'] = lake['version']
    ver['platformIndependent'] = lake['platform_independent']
    license = lake['license']
    ver['license'] = filter_license(license) if head else filter_ws(license)
    ver['licenseFiles'] = lake['license_files']
    ver['readmeFile'] = lake['readme_file']
  elif not head:
    ver['licenseFiles'] = ['LICENSE'] if commit['hasLicense'] else []
    ver['readmeFile'] = 'README.md' if commit['hasReadme'] else None
  return ver

def mk_package_result(
    output: AnalyzeGlobalOutput,
    versions: Mapping[str, AnalyzeVersionOutput],
    builds: Mapping[str, list[BuildResult]],
    commits: Mapping[str, CommitInfo],
    known: Mapping[str, PackageVersionMetadata] = {},
    ) -> PackageResult | None:
  """
  Convert the Pump results for a package into a Reservoir package result.

  Takes the package's `analyze_global` output along with
  its `analyze_version` outputs, build results, and commit data by revision.
  Versions without an output reuse their metadata in `known`.
  Version tags with neither are listed in `skippedTags`.
  Returns `None` if there is no such data for the head of the default branch.
  """
  git = output['git']
  lake = output['lake']
  head = git['default_branch_sha']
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
    'analyzedAt': utc_iso_of_iso(output['started']),
    'name': None,
    'doIndex': True,
    'homepage': None,
    'description': None,
    'keywords': None,
    'headVersion': head_version,
    'versions': [],
    'skippedTags': [],
  }
  if lake is not None:
    result['name'] = unescape_name(lake['name'])
    result['doIndex'] = lake['do_index']
    result['homepage'] = filter_ws(lake['homepage'])
    result['description'] = filter_ws(lake['description'])
    result['keywords'] = lake['keywords']
  elif head_output is not None:
    result['name'] = Manifest(head_output['manifest']).name
  if result['doIndex']:
    for tag, sha in tags.items():
      ver_builds = builds.get(sha, [])
      if sha in known and sha not in versions:
        result['versions'].append({**known[sha], 'tag': tag, 'builds': ver_builds})
      elif sha in versions and sha in commits:
        result['versions'].append(mk_version(sha, tag, commits[sha], versions[sha], ver_builds))
      else:
        logging.error(f"Skipping version {tag}: no analysis or commit data for {sha}")
        result['skippedTags'].append(tag)
  return result
