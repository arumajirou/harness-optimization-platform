// Non-blocking runtime integration acceptance (issue #53 final round).
// Frozen RED acceptance tests: each test is one required proof. Run:
//   node --test tests/node/*.test.mjs
// The ctx shim mirrors the empirically verified OpenCode 2.6.5 surface.
import assert from "node:assert/strict"
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { dirname, join, resolve } from "node:path"
import { test } from "node:test"
import { fileURLToPath } from "node:url"

const ADAPTER_DIR = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "../../src/optimizer_platform/integrations/harnesses/opencode_reasoning_adapter",
)
const PLUGIN = join(ADAPTER_DIR, "plugin.js")
const FAKE_PY = resolve(dirname(fileURLToPath(import.meta.url)), "fixtures/fake_router.py")

function makeHome({ thinkingDepth = false, pythonReason = true, shellAllow = true } = {}) {
  const home = mkdtempSync(join(tmpdir(), "nb-home-"))
  const cfg = join(home, ".config/opencode")
  mkdirSync(join(cfg, "plugins"), { recursive: true })
  const permissions = shellAllow ? [{ action: "shell", resource: "git *", effect: "allow" }] : []
  writeFileSync(join(cfg, "opencode.json"), JSON.stringify({ permissions }))
  if (thinkingDepth) mkdirSync(join(cfg, "plugins/thinking-depth"))
  if (pythonReason) mkdirSync(join(cfg, "plugins/python-reason"))
  return home
}

function makeCtx(options) {
  const hooks = { session: {}, tool: {} }
  const ctx = {
    options,
    location: { directory: process.cwd() },
    session: { hook: async (name, fn) => { hooks.session[name] = fn } },
    tool: { hook: async (name, fn) => { hooks.tool[name] = fn } },
  }
  return { ctx, hooks }
}

function auditLines(stateDir) {
  const path = join(stateDir, "audit.jsonl")
  if (!existsSync(path)) return []
  return readFileSync(path, "utf8").trim().split("\n").map((line) => JSON.parse(line))
}

async function loadPlugin() {
  return (await import(`${PLUGIN}?t=${Date.now()}`)).default
}

// Mock job service: tracks submits, allows controlling job completion.
function makeJobService() {
  const state = {
    submits: [],
    polls: [],
    jobs: new Map(), // jobId -> {state, result}
    nextId: 1,
  }
  const fetchImpl = async (url, init) => {
    const u = new URL(url)
    if (init.method === "POST") {
      const body = JSON.parse(init.body)
      const jobs = {}
      for (const spec of body.specs) {
        const jobId = `job-${state.nextId++}`
        jobs[spec.task_id] = jobId
        state.jobs.set(jobId, { state: "QUEUED", result: null, taskId: spec.task_id })
      }
      state.submits.push({ taskId: body.specs[0].task_id, jobs, at: Date.now() })
      return { ok: true, status: 200, json: async () => ({ jobs }) }
    }
    if (init.method === "DELETE") {
      const jobId = u.pathname.split("/").pop()
      const job = state.jobs.get(jobId)
      if (job && job.state !== "SUCCEEDED") {
        job.state = "CANCELLED"
        return { ok: true, status: 200, json: async () => ({ cancelled: true }) }
      }
      return { ok: true, status: 200, json: async () => ({ cancelled: false }) }
    }
    // GET poll
    const jobId = u.pathname.split("/").pop()
    state.polls.push({ jobId, at: Date.now() })
    const job = state.jobs.get(jobId)
    if (!job) return { ok: true, status: 200, json: async () => ({ state: "FAILED", error: "unknown" }) }
    return {
      ok: true,
      status: 200,
      json: async () => ({ state: job.state, result: job.result, error: job.error }),
    }
  }
  return { state, fetchImpl }
}

function completeJob(service, taskId, result) {
  for (const submit of service.state.submits) {
    const jobId = submit.jobs[taskId]
    if (jobId) service.state.jobs.set(jobId, { state: "SUCCEEDED", result, taskId })
  }
}

// ---------------------------------------------------------------- proofs
test("proof 1: context hook returns before a background job finishes", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "nb-state-"))
    const service = makeJobService()
    const { ctx, hooks } = makeCtx({
      stateDir,
      python: FAKE_PY,
      jobServiceUrl: "http://svc:9",
      fetchImpl: service.fetchImpl,
      // job never completes during the test window
    })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    const started = Date.now()
    await hooks.session.context({
      sessionID: "ses-nb1",
      messages: [{ role: "user", content: "計算せよ" }],
      options: {},
    })
    const elapsed = Date.now() - started
    // hook returned without waiting for job completion (bounded, < 3s)
    assert.ok(elapsed < 3000, `hook blocked for ${elapsed}ms`)
    assert.equal(service.state.submits.length, 1)
    // job still pending; no blocking poll loop kept the hook open
    const job = [...service.state.jobs.values()][0]
    assert.equal(job.state, "QUEUED")
  } finally {
    process.env.HOME = prevHome
  }
})

test("proof 2: independent inference can start while a tool job is running", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "nb-state-"))
    const service = makeJobService()
    const { ctx, hooks } = makeCtx({
      stateDir,
      python: FAKE_PY,
      jobServiceUrl: "http://svc:9",
      fetchImpl: service.fetchImpl,
    })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    await hooks.session.context({
      sessionID: "ses-nb2",
      messages: [{ role: "user", content: "計算せよ" }],
      options: {},
    })
    // hook returned; job submitted. Now simulate the service running the
    // tool and starting an independent inference concurrently (scheduler
    // side proven in Python; here we prove the hook does not serialize).
    const submit = service.state.submits[0]
    assert.ok(submit)
    completeJob(service, submit.jobs ? Object.keys(submit.jobs)[0] : "", "tool-out")
    // a second independent context turn must not be blocked by the first job
    const started = Date.now()
    await hooks.session.context({
      sessionID: "ses-nb2",
      messages: [{ role: "user", content: "別のIndependent inferタスク" }],
      options: {},
    })
    assert.ok(Date.now() - started < 3000)
  } finally {
    process.env.HOME = prevHome
  }
})

test("proof 4: repeated context hooks cannot submit duplicate jobs", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "nb-state-"))
    const service = makeJobService()
    const { ctx, hooks } = makeCtx({
      stateDir,
      python: FAKE_PY,
      jobServiceUrl: "http://svc:9",
      fetchImpl: service.fetchImpl,
    })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    const message = { role: "user", content: "同じタスクを繰り返す" }
    for (let i = 0; i < 3; i += 1) {
      await hooks.session.context({ sessionID: "ses-dup", messages: [message], options: {} })
    }
    // idempotency key dedup: exactly one submission for the same text
    assert.equal(service.state.submits.length, 1, "duplicate job submission detected")
    const lines = auditLines(stateDir)
    const dedup = lines.filter((l) => l.job_dedup === true)
    assert.ok(dedup.length >= 2, "dedup must be audited")
  } finally {
    process.env.HOME = prevHome
  }
})

test("proof 5: completed tool result is delivered to model context exactly once", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "nb-state-"))
    const service = makeJobService()
    const { ctx, hooks } = makeCtx({
      stateDir,
      python: FAKE_PY,
      jobServiceUrl: "http://svc:9",
      fetchImpl: service.fetchImpl,
    })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    await hooks.session.context({
      sessionID: "ses-deliver",
      messages: [{ role: "user", content: "結果を回収せよ" }],
      options: {},
    })
    const submit = service.state.submits[0]
    const taskId = Object.keys(submit.jobs)[0]
    completeJob(service, taskId, "verified-result")
    // next turn: delivery happens (messages array is mutable in the shim)
    const event2 = {
      sessionID: "ses-deliver",
      messages: [{ role: "user", content: "次の質問" }],
      options: {},
    }
    await hooks.session.context(event2)
    const lines = auditLines(stateDir)
    const deliveries = lines.filter((l) => l.delivery === "DELIVERED")
    assert.equal(deliveries.length, 1, "result must be delivered exactly once")
    // third turn: no re-delivery
    const event3 = {
      sessionID: "ses-deliver",
      messages: [{ role: "user", content: "また次の質問" }],
      options: {},
    }
    await hooks.session.context(event3)
    const lines2 = auditLines(stateDir)
    assert.equal(lines2.filter((l) => l.delivery === "DELIVERED").length, 1)
  } finally {
    process.env.HOME = prevHome
  }
})

test("proof 7: denied tools cannot execute through the job path", async () => {
  const home = makeHome({ shellAllow: false })
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "nb-state-"))
    const service = makeJobService()
    const { ctx, hooks } = makeCtx({
      stateDir,
      python: FAKE_PY,
      jobServiceUrl: "http://svc:9",
      fetchImpl: service.fetchImpl,
    })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    // native path denial still works
    await assert.rejects(
      () => hooks.tool["execute.before"]({ sessionID: "ses-deny", tool: "shell" }),
      /denied shell/,
    )
    // job path: service refuses (403) -> plugin audits, no execution record
    const fetch403 = async (url, init) => {
      if (init.method === "POST") {
        return { ok: false, status: 403, json: async () => ({ error: "tool denied" }) }
      }
      return service.fetchImpl(url, init)
    }
    const { ctx: ctx2, hooks: hooks2 } = makeCtx({
      stateDir,
      python: FAKE_PY,
      jobServiceUrl: "http://svc:9",
      fetchImpl: fetch403,
    })
    const plugin2 = await loadPlugin()
    await plugin2.setup(ctx2)
    await hooks2.session.context({
      sessionID: "ses-deny2",
      messages: [{ role: "user", content: "shellで実行せよ" }],
      options: {},
    })
    const lines = auditLines(stateDir)
    assert.ok(lines.some((l) => l.job_error), "403 must be audited as job_error")
  } finally {
    process.env.HOME = prevHome
  }
})

test("proof 8: secrets and raw results never enter audit logs", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "nb-state-"))
    const service = makeJobService()
    const { ctx, hooks } = makeCtx({
      stateDir,
      python: FAKE_PY,
      jobServiceUrl: "http://svc:9",
      fetchImpl: service.fetchImpl,
    })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    await hooks.session.context({
      sessionID: "ses-secret",
      messages: [{ role: "user", content: "秘密を含む結果" }],
      options: {},
    })
    const submit = service.state.submits[0]
    const taskId = Object.keys(submit.jobs)[0]
    completeJob(service, taskId, "sk-SECRET-TOKEN-12345 password=hunter2")
    // trigger delivery audit
    await hooks.session.context({
      sessionID: "ses-secret",
      messages: [{ role: "user", content: "回収" }],
      options: {},
    })
    const raw = readFileSync(join(stateDir, "audit.jsonl"), "utf8")
    assert.ok(!raw.includes("sk-SECRET-TOKEN-12345"), "raw secret leaked into audit")
    assert.ok(!raw.includes("hunter2"), "raw password leaked into audit")
  } finally {
    process.env.HOME = prevHome
  }
})

test("proof 9: cancellation reaches the job service and is audited", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "nb-state-"))
    const service = makeJobService()
    const { ctx, hooks } = makeCtx({
      stateDir,
      python: FAKE_PY,
      jobServiceUrl: "http://svc:9",
      fetchImpl: service.fetchImpl,
    })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    await hooks.session.context({
      sessionID: "ses-cancel",
      messages: [{ role: "user", content: "キャンセル対象" }],
      options: {},
    })
    const submit = service.state.submits[0]
    const jobId = Object.values(submit.jobs)[0]
    const cancelled = await plugin.cancel("http://svc:9", jobId, { fetchImpl: service.fetchImpl })
    assert.equal(cancelled, true)
    assert.equal(service.state.jobs.get(jobId).state, "CANCELLED")
  } finally {
    process.env.HOME = prevHome
  }
})

test("proof 10: disabling the adapter preserves the original workflow", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "nb-state-"))
    const service = makeJobService()
    const { ctx, hooks } = makeCtx({
      enabled: false,
      stateDir,
      python: FAKE_PY,
      jobServiceUrl: "http://svc:9",
      fetchImpl: service.fetchImpl,
    })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    assert.deepEqual(hooks.session, {})
    assert.deepEqual(hooks.tool, {})
    assert.equal(service.state.submits.length, 0)
  } finally {
    process.env.HOME = prevHome
  }
})