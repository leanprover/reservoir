// Copyright (c) 2026 Lean FRO LLC. All rights reserved.
// Released under Apache 2.0 license as described in the file LICENSE.
// Author(s): Mac Malone, Claude Code

// Toolchain information is needed synchronously by components on most pages
export default defineNuxtPlugin(async () => {
  const toolchains = await useManifestChunk(manifestChunks.toolchains)
  return { provide: { toolchains } }
})

declare module '#app' {
  interface NuxtApp {
    $toolchains: ToolchainInfo
  }
}
