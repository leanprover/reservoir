# Copyright (c) 2026 Lean FRO LLC. All rights reserved.
# Released under Apache 2.0 license as described in the file LICENSE.
# Author(s): Mac Malone, Claude Code
import os
import json
import time
import logging
import requests
from typing import Container, Collection, TypedDict, Any
from utils.index import *
from utils.core import *

REPO_QUERY="""
query($repoIds: [ID!]!) {
  nodes(ids: $repoIds) {
    ... on Repository {
      id
      nameWithOwner
      description
      repositoryTopics(first:100) {
        nodes {
          topic {
            name
          }
        }
      }
      licenseInfo {
        spdxId
      }
      createdAt
      updatedAt
      pushedAt
      url
      homepageUrl
      stargazerCount
      defaultBranchRef {
        name
      }
    }
  }
  rateLimit {
    cost
  }
}
"""

class RepoDefaultBranchRef(TypedDict):
  name: str

class RepoLicense(TypedDict):
  spdxId: str

class RepoLakeManifest(TypedDict):
  text: str

class GitHubTopic(TypedDict):
  name: str

class RepoTopic(TypedDict):
  topic: GitHubTopic

class RepoTopics(TypedDict):
  nodes: list[RepoTopic]

class Repo(TypedDict):
  id: str
  nameWithOwner: str
  description: str
  repositoryTopics: RepoTopics
  licenseInfo: RepoLicense | None
  createdAt: str
  updatedAt: str
  pushedAt: str
  url: str
  homepageUrl: str
  stargazerCount: int
  defaultBranchRef: RepoDefaultBranchRef

GH_API_SESSION = requests.Session()
GH_API_HEADERS = {
  "User-Agent": "Reservoir",
  "Accept":"application/vnd.github+json",
  "X-GitHub-Api-Version": "2022-11-28",
  "X-Github-Next-Global-ID": "1",
}
GH_TOKEN = os.getenv('GH_TOKEN', None)
if GH_TOKEN is not None:
  GH_API_HEADERS['Authorization'] = f"Bearer {GH_TOKEN}"

GH_API_TIMEOUT = 60
GH_API_MAX_WAIT = 300
GH_API_RETRIES = 3
_gh_api_retries = GH_API_RETRIES
# the number of consecutive failed GitHub API requests
_gh_api_failures = 0

def configure_github_api(retries: int):
  """Set the number of consecutive failed GitHub API requests that are retried."""
  global _gh_api_retries
  _gh_api_retries = retries

class GitHubError(RuntimeError):
  pass

class GitHubRateLimitError(GitHubError):
  pass

def github_request(method: str, url: str, output: str | None = None, **kwargs: Any) -> requests.Response:
  """
  Send a GitHub API request and return its successful response.
  Transient failures and short rate limits are retried with a backoff
  until the configured number of requests have failed in a row (across calls).
  If `output` is set, the body of the response is written to that file.
  """
  global _gh_api_failures
  while True:
    malformed = False
    try:
      resp = GH_API_SESSION.request(method, url,
        headers=GH_API_HEADERS, timeout=GH_API_TIMEOUT, stream=output is not None, **kwargs)
      if output is not None and resp.status_code == 200:
        with open(output, 'wb') as f:
          for chunk in resp.iter_content(1024*1024):
            f.write(chunk)
    except requests.RequestException as e:
      failure = "GitHub API request failed"
      error = str(e)
      delay = 2 ** (_gh_api_failures + 1)
    else:
      # the target of a redirect (e.g., of a download) lacks the rate limit headers
      headers = (resp.history[0] if resp.history else resp).headers
      resource = headers.get('x-ratelimit-resource', '?')
      usage = f"{headers.get('x-ratelimit-used', '?')}/{headers.get('x-ratelimit-limit', '?')}"
      remaining = headers.get('x-ratelimit-remaining', None)
      reset = headers.get('x-ratelimit-reset', None)
      reset_time = '?' if reset is None else fmt_timestamp(int(reset))
      retry_after = headers.get('retry-after', None)
      logging.debug(
        f"GitHub API usage: {usage} of {resource} ({ifnone(remaining, '?')} remaining), "
        f"resets {reset_time}, retry after {ifnone(retry_after, '?')}")
      if resp.status_code == 200:
        _gh_api_failures = 0
        return resp
      failure = f"GitHub API request failed ({resp.status_code})"
      try:
        error = resp.json()['message']
      except (requests.exceptions.JSONDecodeError, KeyError, TypeError):
        error = "malformed response"
        malformed = True
      delay = None
      if resp.status_code in (500, 502, 503, 504):
        delay = 2 ** (_gh_api_failures + 1)
      elif resp.status_code in (403, 429):
        if retry_after is not None:
          delay = float(retry_after)
        elif remaining == '0' and reset is not None:
          delay = max(0, int(reset) - time.time()) + 1
        elif 'secondary rate limit' in error.lower():
          delay = 60
      if delay is None:
        if malformed:
          error = f"{error}: {resp.text}"
        raise GitHubError(f"{failure}: {error}")
      if delay > GH_API_MAX_WAIT:
        raise GitHubRateLimitError(f"GitHub API rate limit exceeded ({resp.status_code}): {error}")
    if _gh_api_failures >= _gh_api_retries:
      if malformed:
        error = f"{error}: {resp.text}"
      raise GitHubError(f"{failure} after {_gh_api_failures} retries: {error}")
    _gh_api_failures += 1
    logging.warning(f"{failure}. Retrying in {round(delay)}s ({_gh_api_failures}/{_gh_api_retries}): {error}")
    time.sleep(delay)

def query_github_api(endpoint: str, fields: dict[str, Any] | None = None, method: str = "GET") -> Any:
  url=f"https://api.github.com/{endpoint}"
  if method == "GET":
    resp = github_request(method, url, params=fields)
  else:
    resp = github_request(method, url, data=json.dumps(fields))
  try:
    return resp.json()
  except requests.exceptions.JSONDecodeError:
    raise GitHubError(f"GitHub API request failed ({resp.status_code}); malformed response: {resp.text}")

def download_github_api(endpoint: str, output: str):
  """Download the body of a GitHub API response to a file."""
  github_request("GET", f"https://api.github.com/{endpoint}", output=output)

def query_github_graphql(query: str, variables: dict) -> Any:
  return query_github_api("graphql", {"query": query, "variables": variables}, "POST")

def query_github_results(limit: int, endpoint: str, params: dict[str, Any]) -> Iterable[Any]:
  params['page'] = 1
  params['per_page'] = 100
  while limit > 100:
    res = query_github_api(endpoint, params)
    yield from res['items']
    params['page'] += 1
    limit -= 100
  if limit != 0:
    params['per_page'] = limit
    res = query_github_api(endpoint, params)
    yield from res['items']

def query_github_list(endpoint: str, key: str) -> Iterable[Any]:
  """Return the items across all pages of a GitHub API list stored under `key`."""
  params = {'page': 1, 'per_page': 100}
  while True:
    items = query_github_api(endpoint, params)[key]
    yield from items
    if len(items) < 100:
      break
    params['page'] += 1

def query_repo_data(items: Iterable[str]) -> Iterable[Repo | None]:
  for page in paginate(items, 100):
    data = query_github_graphql(REPO_QUERY, {"repoIds": page})['data']
    logging.debug(f"GitHub GraphQL request cost: {data['rateLimit']['cost']}")
    yield from data['nodes']

def query_repos(ids: Iterable[str]) -> dict[str, Repo]:
  repos = dict[str, Repo]()
  for id, repo in zip(ids, query_repo_data(ids)):
    if repo is None:
      logging.error(f"Repository ID '{id}' not found on GitHub")
    else:
      repos[id] = repo
  return repos

def query_lake_repos(limit: int) -> list[str]:
  # NOTE: For some reason, the GitHub rate limit is currently (07-08-24) off by one.
  rate_limit = query_github_api("rate_limit")['resources']['code_search']
  if limit < 0:
    # NOTE: GitHub limits code searches to 10 requests/min, which is 1000 results.
    # Thus, the strategy used here will need to change when we hit that limit.
    limit = (rate_limit['limit']-1)*100
  gh_limit = (rate_limit['remaining']-1)*100
  if limit > gh_limit:
    reset = fmt_timestamp(int(rate_limit['reset']))
    logging.warning(f"Due to API rate limit, restricted results to a max of {gh_limit} instead of {limit}; resets {reset}")
    limit = gh_limit
  logging.debug(f"Querying at most {limit} repositories")
  query='filename:lake-manifest.json path:/'
  items = query_github_results(limit, "search/code", {"q": query})
  return [item['repository']['node_id'] for item in items]

class License(TypedDict):
  reference: str
  isDeprecatedLicenseId: bool
  detailsUrl: str
  referenceNumber: int
  name: str
  licenseId: str
  seeAlso: 'list[str]'
  isOsiApproved: bool

SPDX_DATA_URL = "https://raw.githubusercontent.com/spdx/license-list-data/main/json/licenses.json"
def query_licenses(url: str = SPDX_DATA_URL):
  logging.debug(f"Fetching SPDX license data from {url}")
  response = requests.get(url, allow_redirects=True)
  if response.status_code != 200:
    raise RuntimeError(f"Failed to fetch SPDX license data ({response.status_code})")
  license_list: list[License] = json.loads(response.content.decode())['licenses']
  licenses = dict[str, License]()
  for license in license_list:
    licenses[license['licenseId']] = license
  return licenses

def filter_license(license: str | None) -> str | None:
  if filter_ws(license) is None: return None
  if license in ['NONE', 'NOASSERTION']: return None
  return license

def license_id(license: RepoLicense | None) -> str | None:
  if license is None: return None
  if license['spdxId'] in ['NONE', 'NOASSERTION']: return None
  return license['spdxId']

def filter_repo_ids(repos: 'Iterable[Repo]', ids: 'Iterable[str]') -> 'Iterable[Repo]':
  """Filter repositories with `ids` from `repos`"""
  repo_map = dict((repo['id'], repo) for repo in repos)
  new_ids = set(repo_map.keys()).difference(ids)
  return map(repo_map.__getitem__, new_ids)

def src_of_repo(repo: Repo) -> GitHubSrc:
  return {
    'type': 'git',
    'host': 'github',
    'id': repo['id'],
    'fullName': repo['nameWithOwner'],
    'repoUrl': repo['url'],
    'gitUrl': repo['url'],
    'defaultBranch': repo['defaultBranchRef']['name'],
  }

def metadata_of_repo(repo: Repo) -> PackageMetadata:
  owner, name = repo['nameWithOwner'].split('/')
  keywords = (node['topic']['name'] for node in repo['repositoryTopics']['nodes'])
  keywords = [k for k in keywords if k not in ['lean', 'lean4']]
  return {
    'name': name,
    'owner': owner,
    'fullName': repo['nameWithOwner'],
    'description': filter_ws(repo['description']),
    "keywords": keywords,
    'homepage': filter_ws(repo['homepageUrl']),
    'license': license_id(repo['licenseInfo']),
    'createdAt': repo['createdAt'],
    'updatedAt': max(repo['updatedAt'], repo['pushedAt']),
    'stars': repo['stargazerCount'],
    'sources': [cast(PackageSrc, src_of_repo(repo))],
  }

def package_of_repo(repo: Repo) -> Package:
  return package_of_metadata(metadata_of_repo(repo))

def curate_repos(repos: Iterable[Repo], excluded_pkgs: Container[str] = set(), check_stars: bool = True) -> Iterable[Repo]:
  licenses = query_licenses()
  deprecated_ids = set[str]()
  def curate(repo: Repo):
    if repo['nameWithOwner'] in excluded_pkgs:
      return False
    if check_stars and repo['stargazerCount'] <= 1:
      return False
    spdxId = license_id(repo['licenseInfo'])
    if spdxId is not None:
      license = licenses[spdxId]
      if license is None:
        logging.error(f"GitHub is using unknown SPDX ID '{spdxId}'")
        return False
      if license.get('isDeprecatedLicenseId', False) and spdxId not in deprecated_ids:
        logging.warning(f"GitHub is using deprecated SPDX ID '{spdxId}'")
        deprecated_ids.add(spdxId)
      return license.get('isOsiApproved', False)
    return False
  return filter(curate, repos)

def add_repo_metadata(pkg: Package, repo: Repo):
  pkg.update(cast(Any, metadata_of_repo(repo)))

def query_new_repos(limit: int, indexed_repos: Collection[str], exclusions: Container[str] = set()) -> list[Repo]:
  if limit == 0: return []
  logging.info(f"Searching for new Lean/Lake repositories")
  repo_ids = query_lake_repos(limit)
  logging.info(f"{len(repo_ids)} candidate repositories with root Lake manifests")
  repos = filter(None, query_repo_data(repo_ids))
  if len(indexed_repos) != 0:
    repos = [repo for repo in repos if repo['id'] not in indexed_repos]
    logging.info(f"{len(repos)} candidate repositories not in index")
  repos = list(curate_repos(repos, exclusions))
  note = 'notable new' if len(indexed_repos) != 0 else 'notable'
  logging.info(f"{len(repos)} {note} OSI-licensed repositories")
  return repos
