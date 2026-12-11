// Copyright (c) 2026 Lean FRO LLC. All rights reserved.
// Released under Apache 2.0 license as described in the file LICENSE.
// Author(s): Mac Malone, Claude Code

export function manifestChunkKey(path: string) {
  return `manifest:${path}`
}

/** Reads a chunk of the bundle. Server only. */
async function readChunk<T>(dir: string, path: string): Promise<T> {
  // not an `import`, which the client build would try to resolve
  const { readFile } = process.getBuiltinModule('node:fs/promises')
  return JSON.parse(await readFile(`${dir}/${path}.json`, 'utf-8'))
}

/** Fetches a published chunk. Browser only. */
async function fetchChunk<T>(url: string): Promise<T> {
  const response = await fetch(url)
  if (!response.ok) {
    throw new Error(`failed to fetch '${url}': ${response.status}`)
  }
  return response.json()
}

/** A chunk of the bundle that is also published for the browser. */
export interface SharedChunk<T> {
  name: string
  /** The key of the chunk in Nuxt's payload. */
  key: string
  /**
   * Loads the chunk from disk on the server and over HTTP in the browser.
   * `dir` is the server's `runtimeConfig.manifestDir`.
   */
  load(dir?: string): Promise<T>
}

function sharedChunk<T>(name: string): SharedChunk<T> {
  let chunk: Promise<T> | undefined
  function load(dir?: string) {
    if (!chunk) {
      if (import.meta.server) {
        chunk = readChunk<T>(dir!, `shared/${name}`)
      } else {
        chunk = fetchChunk<T>(`/_manifest/${name}.json`)
      }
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

/** Provides a shared chunk to a page, carrying it in the page's payload. */
export async function useManifestChunk<T>(chunk: SharedChunk<T>): Promise<T> {
  const dir = chunkDir()
  const { data, error } = await useAsyncData(chunk.key, () => chunk.load(dir), { deep: false })
  if (error.value || !data.value) {
    throw createError({
      statusCode: 500,
      statusMessage: `Failed to load manifest chunk '${chunk.name}'`,
      cause: error.value,
      fatal: true,
    })
  }
  // a cast as Nuxt's type for `data` does not reduce while `T` is generic
  return data.value as T
}

/**
 * Provides the data of one package to its page.
 * Only prerendered pages have it, so anything else is a 404.
 */
export async function usePackageData(owner: string, name: string): Promise<PackageData> {
  const dir = chunkDir()
  const path = pkgChunk(owner, name)
  const notFound = () => createError({
    statusCode: 404,
    statusMessage: `Package '${owner}/${name}' not found`,
  })
  const { data, error } = await useAsyncData(manifestChunkKey(path), async () => {
    if (import.meta.server) {
      try {
        return await readChunk<PackageData>(dir!, path)
      } catch (e: any) {
        if (e?.code !== 'ENOENT') throw e
      }
    }
    throw notFound()
  }, { deep: false })
  if (error.value || !data.value) {
    const status = error.value?.statusCode ?? 500
    throw createError({
      statusCode: status,
      statusMessage: status == 404 ? notFound().statusMessage : `Failed to load package '${owner}/${name}'`,
      cause: error.value,
      fatal: true,
    })
  }
  return data.value
}
