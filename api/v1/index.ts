import { type Config } from "@netlify/functions"
import { createApp, createRouter, useBase } from "h3"
import { packageRouter } from './routes/package'
import { barrelHandler } from './routes/barrel'
import { artifactHandler, artifactsHandler, outputsHandler } from './routes/artifact'
import { toNetlifyHandler } from "./utils/netlify"
import { mkError } from './utils/error'
import { initReservoirContext } from "./utils/reservoir"
import { registrationRouter } from "./routes/registration"
import { pumpCallbackHandler, pumpRunsHandler } from "./routes/pump"

const app = createApp({
  onRequest: async event => {
    initReservoirContext(event)
  },
  onError: async (error, event) => {
    await event.respondWith(mkError(error.statusCode, error.statusMessage ?? '', event.headers))
  },
})

const v1 = createRouter()

v1.use("/packages", packageRouter.handler)
v1.use("/packages/**", packageRouter.handler)
v1.use("/registrations", registrationRouter.handler)
v1.use("/registrations/**", registrationRouter.handler)
v1.use("/pump/runs", pumpRunsHandler)
v1.use("/pump/callback", pumpCallbackHandler)
v1.use("/barrels/:barrel", barrelHandler)
v1.use("/repositories/:owner/:repo/artifacts", artifactsHandler)
v1.use("/repositories/:owner/:repo/artifacts/:artifact", artifactHandler)
v1.use("/repositories/:owner/:repo/build-outputs", outputsHandler)

app.use("/api/v1", useBase("/api/v1", v1.handler))
app.use("/api/v0", useBase("/api/v0", (event => {
  event.context.reservoir.dev = true
  return v1.handler(event)
})))

export const config: Config = {
  path: "/api/**"
}

export default toNetlifyHandler(app)
