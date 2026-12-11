// Copyright (c) 2026 Lean FRO LLC. All rights reserved.
// Released under Apache 2.0 license as described in the file LICENSE.
// Author(s): Mac Malone, Claude Code

/** Redirects a package URL that differs from a prerendered one only by case. */
export default defineNuxtRouteMiddleware(async to => {
  if (import.meta.server) return
  const { prerendered } = await getAppManifest()
  const path = to.path.length > 1 ? to.path.replace(/\/$/, '') : to.path
  if (prerendered.includes(path)) return
  const lower = path.toLowerCase()
  const canonical = prerendered.find(route => route.toLowerCase() === lower)
  if (canonical) {
    return navigateTo({ path: canonical, query: to.query, hash: to.hash }, { replace: true })
  }
})
