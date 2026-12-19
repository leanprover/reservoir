export interface GitSource {
  type: 'git'
  gitUrl: string
  defaultBranch?: string
  subDir?: string
}

export interface RepoSource {
  repoUrl: string
}

export interface GitHubSource extends GitSource, RepoSource {
  host: 'github'
  id: string
  fullName: string
  defaultBranch: string
}

export type Source = GitHubSource

export interface Build {
  url?: string | null
  runAt: string
  revision: string
  toolchain: string
  built: boolean | null
  tested: boolean | null
  linted?: boolean | null
  requiredUpdate?: boolean | null
  archiveSize?: number | null
  archiveHash?: string | null
}

export interface PackageDep {
  type: string
  name: string
  scope: string | null
  fullName?: string | null
  version: string
  transitive?: boolean | null
  rev: string | null
  inputRev?: string | null
  url?: string | null
}

export interface PackageDependent extends PackageDep {
  fullName: string
}


export interface PackageVer {
  version: string
  revision: string
  date: string
  tag: string | null
  toolchain: string | null
  dependencies: PackageDep[]
  license: string | null
  licenseFiles:  string[]
  readmeFile: string | null
}

export interface PackageId {
  name: string
  owner: string
}

/** The package metadata common to every view of a package. */
export interface PackageInfo extends PackageId {
  fullName: string
  description: string | null
  keywords: string[]
  homepage: string | null
  license: string | null
  createdAt: string
  updatedAt: string
  stars: number
}

export interface Package extends PackageInfo {
  sources: Source[]
  versions: PackageVer[]
  dependents: PackageDependent[]
  builds: Build[]
}

export interface Toolchain {
  name: string
  version: number | null
  tag: string
  date: string
  releaseUrl: string
  prerelease: boolean
}

/** A package as listed in search results and on the home page. */
export interface PackageSummary extends PackageInfo {
  /** The version of the package's latest revision. */
  version: string | null
  repoUrl: string | null
  /** The build that represents the package in listings. */
  build: Build | null
}

/**
 * What a package page shows of a dependency or dependent.
 * To show more, add it here and to `summarize_dep` in `scripts/bundle.py`.
 */
export interface DepSummary extends PackageId {
  description: string | null
  /** Tags of the revisions the package's dependencies refer to. */
  tags: Record<string, string>
}

/** A package together with the other packages its page refers to. */
export interface PackageData extends Package {
  related: Record<string, DepSummary>
}

export interface HomeData {
  popular: PackageSummary[]
  created: PackageSummary[]
  updated: PackageSummary[]
}

export interface ToolchainInfo {
  latest: Toolchain
  latestStable: Toolchain
  /** The toolchains at least as new as the latest stable version. */
  recent: Toolchain[]
}

export function rawPkgLink(owner: string, name: string) {
  return `/@${encodeURIComponent(owner)}/${encodeURIComponent(name)}`
}

export function pkgLink(pkg: PackageId) {
  return rawPkgLink(pkg.owner, pkg.name)
}

/**
 * The link for a package's homepage, whose author may have left out the scheme.
 * `undefined` if the homepage is not a web address the site can link to.
 */
export function homepageLink(homepage: string | null): string | undefined {
  if (!homepage) return undefined
  try {
    const url = new URL(homepage.includes('://') ? homepage : `https://${homepage}`)
    // the prerenderer and the link checker fail on a link that does not decode
    decodeURI(url.href)
    // with credentials, it is something else taken for an address, such as `mailto:me@example.com`
    return /^https?:$/.test(url.protocol) && !url.username ? url.href : undefined
  } catch {
    return undefined
  }
}

/** The location of a package's chunk within the split manifest. */
export function pkgChunk(owner: string, name: string) {
  return `packages/${encodeURIComponent(owner.toLowerCase())}/${encodeURIComponent(name.toLowerCase())}`
}

/** The URL the chunks of the split manifest are published under. */
export const manifestBaseURL = '/_manifest'

/** The URL a chunk of the split manifest is published at. */
export function chunkURL(path: string) {
  // the name of a chunk's file may itself contain escapes
  return `${manifestBaseURL}/${path.split('/').map(encodeURIComponent).join('/')}.json`
}
