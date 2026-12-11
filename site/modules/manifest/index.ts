// Copyright (c) 2026 Lean FRO LLC. All rights reserved.
// Released under Apache 2.0 license as described in the file LICENSE.
// Author(s): Mac Malone, Claude Code
import { join } from 'node:path'
import { defineNuxtModule } from 'nuxt/kit'
import { pkgLink } from '../../utils/manifest'
import { bundleDir, loadPackageSummaries } from './data'

/** The URL the shared chunks are published under. */
export const manifestBaseURL = '/_manifest'

/**
 * Provides the site chunks of the bundle to the site.
 *
 * Pages read chunks from `runtimeConfig.manifestDir` while prerendering.
 * The shared chunks are also published for the browser to fetch.
 */
export default defineNuxtModule({
  meta: {
    name: 'manifest'
  },
  setup(_options, nuxt) {
    const dir = join(bundleDir, 'site')
    nuxt.options.runtimeConfig.manifestDir = dir
    nuxt.options.nitro.publicAssets ||= []
    nuxt.options.nitro.publicAssets.push({ dir: join(dir, 'shared'), baseURL: manifestBaseURL, maxAge: 0 })

    nuxt.hook('prerender:routes', ({ routes }) => {
      for (const pkg of loadPackageSummaries()) {
        routes.add(pkgLink(pkg))
      }
    })
  }
})
