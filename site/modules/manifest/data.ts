// Copyright (c) 2026 Lean FRO LLC. All rights reserved.
// Released under Apache 2.0 license as described in the file LICENSE.
// Author(s): Mac Malone, Claude Code
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import type { PackageSummary } from '../../utils/manifest'

/** The bundle produced by `scripts/bundle.py --output-dir`. */
export const bundleDir = fileURLToPath(new URL('../../bundle', import.meta.url))

function readBundle<T>(path: string): T {
  try {
    return JSON.parse(readFileSync(`${bundleDir}/${path}`, 'utf-8')) as T
  } catch (cause) {
    throw new Error(`failed to read '${path}' of the bundle at ${bundleDir}`, { cause })
  }
}

let packages: PackageSummary[] | undefined
let aliases: Record<string, string> | undefined

/** Reads the summary of every package. For build-time (Node) code only. */
export function loadPackageSummaries(): PackageSummary[] {
  packages ??= readBundle<PackageSummary[]>('site/shared/search.json')
  return packages
}

/** Reads the package aliases. For build-time (Node) code only. */
export function loadAliases(): Record<string, string> {
  aliases ??= readBundle<{ data: Record<string, string> }>('index/aliases.json').data
  return aliases
}
