// Copyright (c) 2026 Lean FRO LLC. All rights reserved.
// Released under Apache 2.0 license as described in the file LICENSE.
// Author(s): Mac Malone, Claude Code

/** The toolchain information provided by the `toolchains` plugin. */
export function useToolchains(): ToolchainInfo {
  return useNuxtApp().$toolchains
}
