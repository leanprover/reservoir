// Copyright (c) 2026 Lean FRO LLC. All rights reserved.
// Released under Apache 2.0 license as described in the file LICENSE.
// Author(s): Mac Malone, Claude Code
import { z } from "zod"
import { randomBytes } from 'crypto'
import { readBody } from 'h3'
import { getStore } from "@netlify/blobs"
import { mkJsonResponse, validateMethod, defineEventErrorHandler, InternalServerError, Unauthorized, checkToken, getBearerToken } from '../utils/error'
import { GitRev } from '../utils/zod'

/** The workflow which continues a testbed run once its Pump batch has stopped. */
const PUMP_WORKFLOW = 'pump.yml'

/** How long a callback may take to arrive (in milliseconds). */
const CALLBACK_MAX_AGE = 7 * 24 * 60 * 60 * 1000

/** The stage of a testbed run which a Pump callback is to dispatch. */
const PumpCallback = z.object({
  run: z.string().regex(/^\d+$/),
  ref: z.string().min(1),
  rev: GitRev,
  stage: z.enum(['versions', 'collect']),
  reportStatus: z.boolean().default(false),
})

type PumpCallback = z.infer<typeof PumpCallback>

interface PumpCallbackRecord extends PumpCallback {
  createdAt: number
  dispatchedAt?: number
}

function getCallbackStore() {
  // With strong consistency, a repeated callback sees that the first one has dispatched
  return getStore('pump-callbacks', {consistency: 'strong'})
}

/**
 * Registers the callback of a Pump batch which is about to be submitted.
 * Returns the nonce which authenticates that callback.
 */
export const pumpRunsHandler = defineEventErrorHandler(async event => {
  validateMethod(event.method, ["POST"])
  checkToken(event)
  const callback = PumpCallback.parse(await readBody(event))
  const callbacks = getCallbackStore()
  // Remove the callbacks which never arrived
  const now = Date.now()
  const {blobs} = await callbacks.list()
  await Promise.all(blobs.map(async ({key}) => {
    const old: PumpCallbackRecord | null = await callbacks.get(key, {type: 'json'})
    if (old == null || now - old.createdAt > CALLBACK_MAX_AGE) {
      await callbacks.delete(key)
    }
  }))
  const nonce = randomBytes(32).toString('hex')
  const record: PumpCallbackRecord = {...callback, createdAt: now}
  await callbacks.setJSON(nonce, record)
  return mkJsonResponse({nonce})
})

const CallbackNonce = z.string().regex(/^[0-9a-f]{64}$/)

// Pump sends the whole batch, but only its ID is needed
const CallbackBody = z.object({
  id: z.string().regex(/^[0-9a-f]{64}$/),
})

/**
 * Receives the callback of a Pump batch and
 * dispatches the stage of the testbed run registered for it.
 */
export const pumpCallbackHandler = defineEventErrorHandler(async event => {
  validateMethod(event.method, ["POST"])
  // Pump authenticates with the nonce registered for the callback
  const token = CallbackNonce.safeParse(getBearerToken(event))
  const callbacks = getCallbackStore()
  const record: PumpCallbackRecord | null =
    token.success ? await callbacks.get(token.data, {type: 'json'}) : null
  if (!token.success || record == null || Date.now() - record.createdAt > CALLBACK_MAX_AGE) {
    throw new Unauthorized("Operation not permitted")
  }
  const nonce = token.data
  // Pump repeats a callback whose response it did not receive
  if (record.dispatchedAt != undefined) {
    return mkJsonResponse(true)
  }
  const {id} = CallbackBody.parse(await readBody(event))
  const {run, ref, rev, stage} = record
  const reportStatus = String(record.reportStatus ?? false)
  const repo = process.env.ACTIONS_REPO || 'leanprover/reservoir'
  const url = `https://api.github.com/repos/${repo}/actions/workflows/${PUMP_WORKFLOW}/dispatches`
  console.log(`Dispatch ${stage} stage of run ${run} for batch ${id}`)
  let dispatched = false
  try {
    const res = await fetch(url, {
      method: 'POST',
      headers: {
        "Accept": "application/vnd.github+json",
        "Authorization": `Bearer ${process.env.ACTIONS_TOKEN}`,
        "Content-Type": "application/json",
        "User-Agent": "Reservoir",
        "X-GitHub-Api-Version": "2022-11-28",
      },
      body: JSON.stringify({ref, inputs: {stage, batch: id, 'origin-run': run, rev, 'report-status': reportStatus}}),
    })
    dispatched = res.ok
    if (!dispatched) {
      console.error(`Dispatch failed (${res.status}): ${await res.text()}`)
    }
  } catch (e) {
    console.error(`Dispatch failed: ${e}`)
  }
  if (!dispatched) {
    // Let Pump try again
    throw new InternalServerError("Failed to dispatch workflow")
  }
  // Marked only now, so a stage is not lost to a failed dispatch.
  // It may thus be dispatched twice if callbacks overlap or the mark fails.
  await callbacks.setJSON(nonce, {...record, dispatchedAt: Date.now()})
  return mkJsonResponse(true)
})
