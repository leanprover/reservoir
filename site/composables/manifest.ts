// Copyright (c) 2026 Lean FRO LLC. All rights reserved.
// Released under Apache 2.0 license as described in the file LICENSE.
// Author(s): Mac Malone, Claude Code

export function manifestChunkKey(path: string) {
  return `manifest:${path}`
}

/**
 * Loads a chunk of the bundle, from disk on the server and over HTTP in the browser.
 * Resolves to `undefined` if the bundle has no such chunk.
 * `dir` is the server's `runtimeConfig.manifestDir`.
 */
async function loadChunk<T>(path: string, dir?: string): Promise<T | undefined> {
  if (import.meta.server) {
    // not an `import`, which the client build would try to resolve
    const { readFile } = process.getBuiltinModule('node:fs/promises')
    try {
      return JSON.parse(await readFile(`${dir}/${path}.json`, 'utf-8'))
    } catch (e: any) {
      if (e?.code === 'ENOENT') return undefined
      throw e
    }
  }
  const url = chunkURL(path)
  const response = await fetch(url)
  if (response.status === 404) return undefined
  if (!response.ok) {
    throw new Error(`failed to fetch '${url}': ${response.status}`)
  }
  return response.json()
}

/** A chunk of the bundle that serves many pages. */
export interface SharedChunk<T> {
  name: string
  /** The key of the chunk in Nuxt's payload. */
  key: string
  /** Loads the chunk once. `dir` is the server's `runtimeConfig.manifestDir`. */
  load(dir?: string): Promise<T>
}

function sharedChunk<T>(name: string): SharedChunk<T> {
  const path = `shared/${name}`
  let chunk: Promise<T> | undefined
  function load(dir?: string) {
    if (!chunk) {
      chunk = loadChunk<T>(path, dir).then(data => {
        if (data === undefined) throw new Error(`the bundle has no chunk '${path}'`)
        return data
      })
      chunk.catch(() => chunk = undefined)
    }
    return chunk
  }
  return { name, key: manifestChunkKey(name), load }
}

export const manifestChunks = {
  toolchains: sharedChunk<ToolchainInfo>('toolchains'),
  home: sharedChunk<HomeData>('home'),
  search: sharedChunk<PackageSummary[]>('search'),
}

function chunkDir(): string | undefined {
  return import.meta.server ? useRuntimeConfig().manifestDir : undefined
}

/**
 * Provides the data under `key` to a page, from a payload if one has it and else with `load`.
 * What the server loads is carried in the payload of the page it renders.
 */
async function usePayloadData<T>(key: string, load: () => Promise<T>): Promise<T> {
  const nuxtApp = useNuxtApp()
  // the payload of the page being hydrated, or else of the page navigated to
  const data = nuxtApp.payload.data[key] ?? nuxtApp.static.data[key] ?? await load()
  if (data != null) nuxtApp.payload.data[key] = data
  return data
}

/** Provides a shared chunk to a page. */
export async function useManifestChunk<T>(chunk: SharedChunk<T>): Promise<T> {
  const dir = chunkDir()
  try {
    return await usePayloadData(chunk.key, () => chunk.load(dir))
  } catch (cause) {
    throw createError({
      statusCode: 500,
      statusMessage: `Failed to load manifest chunk '${chunk.name}'`,
      cause,
      fatal: true,
    })
  }
}

/** Provides the data of one package to its page. */
export async function usePackageData(owner: string, name: string): Promise<PackageData> {
  const dir = chunkDir()
  const path = pkgChunk(owner, name)
  let pkg: PackageData | undefined
  try {
    pkg = await usePayloadData(manifestChunkKey(path), () => loadChunk<PackageData>(path, dir))
  } catch (cause) {
    throw createError({
      statusCode: 500,
      statusMessage: `Failed to load package '${owner}/${name}'`,
      cause,
      fatal: true,
    })
  }
  if (!pkg) {
    throw createError({
      statusCode: 404,
      statusMessage: `Package '${owner}/${name}' not found`,
      fatal: true,
    })
  }
  return pkg
}
