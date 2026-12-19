#!/usr/bin/env python3
# Copyright (c) 2026 Lean FRO LLC. All rights reserved.
# Released under Apache 2.0 license as described in the file LICENSE.
# Author(s): Mac Malone, Claude Code
from utils import *
from typing import Any, Callable, TypedDict
from urllib.parse import quote
import argparse
import json
import os
import shutil

class Manifest(TypedDict):
  bundledAt: str
  toolchains: list[Toolchain]
  packages: list[SerialPackage]
  packageAliases: dict[str, str]

def mk_dependent(pkg: SerialPackage, dep: Dependency) -> Dependent:
  return {
    'type': dep['type'],
    'name': pkg['name'],
    'scope': pkg['owner'],
    'fullName': pkg['fullName'],
    'version': dep['version'],
    'transitive': dep.get('transitive', None),
    'rev': dep['rev'],
    'inputRev': dep.get('inputRev', None),
    'url': dep.get('url', None),
  }

def bundle_index(path: str) -> Manifest:
  # Query toolchains
  toolchains = query_toolchains()
  toolchain_sort_keys = dict((t['name'], toolchain_sort_key(t)) for t in toolchains)
  def build_sort_key(build: BuildMetadata):
    return toolchain_sort_keys.get(build['toolchain'], MIN_TOOLCHAIN_SORT_KEY)
  # Serialize index
  indexed_pkgs, aliases = load_index(path, include_builds=True)
  pkgs = list[SerialPackage]()
  pkg_map = dict[str, SerialPackage]()
  url_map = dict[str, SerialPackage]()
  for indexed_pkg in indexed_pkgs:
    pkg = serialize_package(indexed_pkg)
    pkg['builds'] = sorted(pkg['builds'], key=build_sort_key, reverse=True)
    pkg_map[pkg['fullName']] = pkg
    src = git_src(pkg)
    if src is not None:
      url = src['gitUrl'].removesuffix('.git')
      url_map[url] = pkg
    pkgs.append(pkg)
  # Compute package dependents
  for pkg in pkgs:
    vers = pkg['versions']
    if len(vers) == 0: continue
    to_add = True
    for ver in vers:
      deps = ver['dependencies']
      if deps is None: continue
      for dep in deps:
        dep_pkg = None
        scope = dep.get('scope', None)
        if scope is not None:
          dep_pkg = pkg_map.get(f"{dep['scope']}/{dep['name']}", None)
          if dep_pkg is not None:
            dep['fullName'] = dep_pkg['fullName']
        if dep_pkg is None:
          url = dep.get('url', None)
          if url is None: continue
          dep_pkg = url_map.get(url.removesuffix('.git'), None)
          if dep_pkg is None: continue
          dep['fullName'] = dep_pkg['fullName']
        if to_add:
          dep_pkg['dependents'].append(mk_dependent(pkg, dep))
      to_add = False
  # Return manifest
  return {
    'bundledAt': utc_iso_now(),
    'toolchains': toolchains,
    'packages': pkgs,
    'packageAliases': serialize_aliases(aliases),
  }

# The shapes of the site's chunks, which `site/utils/manifest.ts` declares for the site

class ToolchainInfo(TypedDict):
  latest: Toolchain
  latestStable: Toolchain
  recent: list[Toolchain]

class PackageSummary(TypedDict):
  name: str
  owner: str
  fullName: str
  description: str | None
  keywords: list[str] | None
  homepage: str | None
  license: str | None
  createdAt: str
  updatedAt: str
  stars: int
  version: str | None
  repoUrl: str | None
  build: SerialBuild | None

class HomeData(TypedDict):
  popular: list[PackageSummary]
  created: list[PackageSummary]
  updated: list[PackageSummary]

class DepSummary(TypedDict):
  name: str
  owner: str
  description: str | None
  tags: dict[str, str]

class PackageData(SerialPackage):
  related: dict[str, DepSummary]

SiteChunk = ToolchainInfo | list[PackageSummary] | HomeData | PackageData

def toolchain_info(toolchains: list[Toolchain]) -> ToolchainInfo:
  """
  Returns the toolchains the site singles out: the latest, the latest stable,
  and the recent ones (those at least as new as the latest stable version).
  """
  latest = toolchains[0]
  latest_stable = next((t for t in toolchains if not t['prerelease']), latest)
  oldest_stable_ver = next(
    (t for t in reversed(toolchains) if t['version'] == latest_stable['version']), latest)
  cutoff = of_utc_iso(oldest_stable_ver['date'])
  return {
    'latest': latest,
    'latestStable': latest_stable,
    'recent': [t for t in toolchains if of_utc_iso(t['date']) >= cutoff],
  }

def listing_build(pkg: SerialPackage, latest_toolchain: str) -> SerialBuild | None:
  """Returns the build that represents the package in listings."""
  builds = pkg['builds']
  return (
    next((b for b in builds if b['built']), None) or
    next((b for b in builds if b['toolchain'] == latest_toolchain), None))

def summarize_package(pkg: SerialPackage, build: SerialBuild | None) -> PackageSummary:
  """Returns the package's listing entry: its metadata, latest version, and the given build."""
  vers = pkg['versions']
  return {
    'name': pkg['name'],
    'owner': pkg['owner'],
    'fullName': pkg['fullName'],
    'description': pkg['description'],
    'keywords': pkg['keywords'],
    'homepage': pkg['homepage'],
    'license': pkg['license'],
    'createdAt': pkg['createdAt'],
    'updatedAt': pkg['updatedAt'],
    'stars': pkg['stars'],
    'version': vers[0]['version'] if len(vers) > 0 else None,
    'repoUrl': next((url for src in pkg['sources'] if (url := src.get('repoUrl'))), None),
    'build': build,
  }

def summarize_dep(pkg: SerialPackage) -> DepSummary:
  """
  Returns what a package page shows of a dependency or dependent, with no tags as yet.

  To show more, add it here, to `DepSummary`, and to `DepSummary` in `site/utils/manifest.ts`.
  """
  return {
    'name': pkg['name'], 
    'owner': pkg['owner'], 
    'description': pkg['description'], 
    'tags': {}
  }

def displayed_builds(pkg: SerialPackage) -> list[SerialBuild]:
  """Returns the builds a package page displays: the first per toolchain and that of each version."""
  builds = pkg['builds']
  used = set[int]()
  toolchains = set[str]()
  for i, build in enumerate(builds):
    if build['toolchain'] not in toolchains:
      toolchains.add(build['toolchain'])
      used.add(i)
  for ver in pkg['versions']:
    for i, build in enumerate(builds):
      if build['toolchain'] == ver['toolchain'] and build['revision'] == ver['revision']:
        used.add(i)
        break
  return [build for i, build in enumerate(builds) if i in used]

# The characters JavaScript's `encodeURIComponent` leaves unescaped beyond those of `quote`
URI_COMPONENT_SAFE = "!'()*"

def package_chunk_relpath(pkg: SerialPackage) -> str:
  """Returns the case-insensitive path of the package's site chunk (without extension)."""
  return os.path.join('packages', quote(pkg['owner'].lower(), safe=URI_COMPONENT_SAFE), quote(pkg['name'].lower(), safe=URI_COMPONENT_SAFE))

def site_chunks(manifest: Manifest) -> dict[str, SiteChunk]:
  """
  Returns the chunks the site renders from, keyed by path without the `.json` extension.

  The site declares the shapes of these chunks in `site/utils/manifest.ts`.
  """
  toolchains = toolchain_info(manifest['toolchains'])
  pkgs = manifest['packages']
  latest = toolchains['latest']['name']
  # The search index: one summary per package
  search = [summarize_package(pkg, listing_build(pkg, latest)) for pkg in pkgs]
  # The home page lists: the top packages by some key, each shown with a build if it has any
  def highlight(key: Callable[[SerialPackage], Any]) -> list[PackageSummary]:
    top = sorted(pkgs, key=key, reverse=True)[:10]
    def build(pkg: SerialPackage):
      return listing_build(pkg, latest) or (pkg['builds'][0] if len(pkg['builds']) > 0 else None)
    return [summarize_package(pkg, build(pkg)) for pkg in top]
  # Dates are compared as strings, as in the package list these lists link to
  home: HomeData = {
    'popular': highlight(lambda pkg: pkg['stars']),
    'created': highlight(lambda pkg: pkg['createdAt']),
    'updated': highlight(lambda pkg: pkg['updatedAt']),
  }
  # Chunks under `shared` each serve many pages
  chunks: dict[str, SiteChunk] = {
    'shared/toolchains': toolchains,
    'shared/search': search,
    'shared/home': home,
  }
  # Lookups used to describe the packages a package page refers to
  by_name = dict((pkg['fullName'], pkg) for pkg in pkgs)
  tag_maps = dict[str, dict[str, str]]()
  def tag_of(pkg: SerialPackage, rev: str) -> str | None:
    tags = tag_maps.get(pkg['fullName'], None)
    if tags is None:
      tags = dict[str, str]()
      for ver in pkg['versions']:
        if ver['tag'] and ver['revision'] not in tags:
          tags[ver['revision']] = ver['tag']
      tag_maps[pkg['fullName']] = tags
    return tags.get(rev, None)
  # One chunk per package: its data plus a summary of each dependency and dependent
  pkg_chunks = dict[str, PackageData]()
  for pkg in pkgs:
    related = dict[str, DepSummary]()
    # Records a related package and, for a dependency, the tag of the revision depended on
    def relate(full_name: str | None, rev: str | None):
      rel_pkg = by_name.get(full_name, None) if full_name else None
      if rel_pkg is None: return
      rel = related.setdefault(rel_pkg['fullName'], summarize_dep(rel_pkg))
      tag = tag_of(rel_pkg, rev) if rev else None
      if rev and tag: rel['tags'][rev] = tag
    for ver in pkg['versions']:
      for dep in ver['dependencies'] or []:
        relate(dep.get('fullName', None), dep['rev'])
    for dep in pkg['dependents']:
      relate(dep['fullName'], None)
    # Package pages are looked up case-insensitively, so chunk paths must not collide
    path = package_chunk_relpath(pkg)
    if path in pkg_chunks:
      raise RuntimeError(f"packages '{pkg_chunks[path]['fullName']}' and '{pkg['fullName']}' differ only by case")
    pkg_chunks[path] = {**pkg, 'builds': displayed_builds(pkg), 'related': related}
  return {**chunks, **pkg_chunks}

def write_json(path: str, data: Any, indent: int | None = None):
  """Writes `data` to `path` as JSON, creating parent directories. Output is compact unless `indent` is set."""
  os.makedirs(os.path.dirname(path), exist_ok=True)
  with open(path, 'w') as f:
    json.dump(data, f, indent=indent, separators=None if indent else (',', ':'))

def write_bundle(bundle_dir: str, manifest: Manifest):
  """
  Writes the manifest as a directory with two parts.

  * `index`: files published alongside the index for downstream consumers
  * `site`: the chunks the site is built from and serves to the browser
  """
  if os.path.exists(bundle_dir):
    shutil.rmtree(bundle_dir)
  index_dir = os.path.join(bundle_dir, 'index')
  write_json(os.path.join(index_dir, 'manifest.json'), manifest, indent=2)
  write_json(os.path.join(index_dir, f'toolchains.json'), {
    'schemaVersion': INDEX_SCHEMA_VERSION_STR, 
    'data': manifest['toolchains'],
  }, indent=2)
  write_json(os.path.join(index_dir, f'aliases.json'), {
    'schemaVersion': INDEX_SCHEMA_VERSION_STR, 
    'data': manifest['packageAliases'],
  }, indent=2)
  for path, chunk in site_chunks(manifest).items():
    write_json(os.path.join(bundle_dir, 'site', f'{path}.json'), chunk)

if __name__ == "__main__":
  parser = argparse.ArgumentParser()
  parser.add_argument('index',
    help="package index (directory or manifest)")
  parser.add_argument('-o', '--output',
    help='file to output the bundle manifest')
  parser.add_argument('-d', '--output-dir',
    help='directory to output the split bundle (index files and site chunks)')
  parser.add_argument('-q', '--quiet', dest="verbosity", action='store_const', const=0, default=1,
    help='print no logging information')
  parser.add_argument('-v', '--verbose', dest="verbosity", action='store_const', const=2,
    help='print verbose logging information')
  args = parser.parse_args()
  if args.output_dir == '':
    parser.error("the output directory must not be empty")

  configure_logging(args.verbosity)
  data = bundle_index(args.index)
  if args.output_dir is not None:
    write_bundle(args.output_dir, data)
  if args.output is not None:
    with open(args.output, 'w') as f:
      f.write(json.dumps(data, indent=2))
  elif args.output_dir is None:
    print(json.dumps(data, indent=2))
