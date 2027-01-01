// Job API client + plugin Build/Auto integration tests (mocked fetch).
// Run: node --test tests/node/
// Proves submit / poll / retrieve / cancel flow through the asynchronous
// Job API (issue #53 P0-4), not classification-only logging.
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
const CLIENT = join(ADAPTER_DIR, "job_client.mjs")

const {
  cancelJob,
  pollJob,
  retrieveJob,
  specsFromDecision,
  submitJobs,
  waitForTerminal,
} = await import(CLIENT)

function jsonResponse(obj, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => obj }
}

function makeHome({ thinkingDepth = false, pythonReason = true, shellAllow = true } = {}) {
  const home = mkdtempSync(join(tmpdir(), "job-home-"))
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

// ------------------------------------------------------------------ client
test("submitJobs posts specs to /v1/jobs", async () => {
  const calls = []
  const fetchImpl = async (url, init) => {
    calls.push({ url, method: init.method, body: JSON.parse(init.body) })
    return jsonResponse({ jobs: { t: "job-1" } })
  }
  const jobs = await submitJobs("http://svc:1234/", [{ task_id: "t" }], { fetchImpl })
  assert.deepEqual(jobs, { t: "job-1" })
  assert.equal(calls[0].url, "http://svc:1234/v1/jobs")
  assert.equal(calls[0].method, "POST")
  assert.deepEqual(calls[0].body, { specs: [{ task_id: "t" }] })
})

test("poll, retrieve and cancel use the documented endpoints", async () => {
  const calls = []
  const fetchImpl = async (url, init) => {
    calls.push({ url, method: init.method })
    if (init.method === "DELETE") return jsonResponse({ cancelled: true })
    return jsonResponse({ state: "SUCCEEDED", result: "r" })
  }
  const base = "http://svc:9"
  assert.deepEqual(await pollJob(base, "j1", { fetchImpl }), { state: "SUCCEEDED", result: "r" })
  assert.equal(await retrieveJob(base, "j1", { fetchImpl }), "r")
  assert.equal(await cancelJob(base, "j1", { fetchImpl }), true)
  assert.deepEqual(calls.map((c) => c.method), ["GET", "GET", "DELETE"])
  assert.ok(calls.every((c) => c.url === `${base}/v1/jobs/j1`))

  // retrieve refuses non-succeeded jobs
  const failing = async () => jsonResponse({ state: "FAILED", error: "boom" })
  await assert.rejects(() => retrieveJob(base, "j2", { fetchImpl: failing }), /not SUCCEEDED/)
})

test("waitForTerminal polls until a terminal state", async () => {
  let n = 0
  const fetchImpl = async () => {
    n += 1
    return n === 1 ? jsonResponse({ state: "RUNNING" }) : jsonResponse({ state: "SUCCEEDED", result: "done" })
  }
  const final = await waitForTerminal("http://svc:9", "j1", {
    fetchImpl,
    intervalMs: 1,
    timeoutMs: 5000,
  })
  assert.equal(final.result, "done")
  assert.equal(n, 2)
})

test("specsFromDecision builds the dependency-aware DAG", async () => {
  const hybrid = specsFromDecision(
    { mode: "HYBRID", budget: 2048, required_tools: ["python_reason", "shell"] },
    "text",
    "k",
  )
  assert.equal(hybrid.length, 3)
  const infer = hybrid[2]
  assert.equal(infer.kind, "inference")
  assert.equal(infer.resource_class, "gpu")
  assert.deepEqual(infer.deps, ["k:tool:0", "k:tool:1"])
  assert.equal(infer.payload.options.reasoning_budget_tokens, 2048)

  const native = specsFromDecision({ mode: "NATIVE_DEEP", budget: 512, required_tools: [] }, "t", "n")
  assert.equal(native.length, 1)
  assert.equal(native[0].kind, "inference")
  assert.deepEqual(native[0].deps, [])

  const python = specsFromDecision({ mode: "PYTHON", budget: 512, required_tools: ["python_reason"] }, "t", "p")
  assert.equal(python.length, 1)
  assert.equal(python[0].kind, "tool")
})

// ------------------------------------------------------------------ plugin
test("plugin submits routed work through the job API (non-blocking)", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "job-state-"))
    const calls = []
    const fetchImpl = async (url, init) => {
      calls.push({ url, method: init.method, body: init.body ? JSON.parse(init.body) : null })
      if (init.method === "POST") return jsonResponse({ jobs: { "k:tool:0": "job-1" } })
      return jsonResponse({ state: "SUCCEEDED", result: "tool-out" })
    }
    const { ctx, hooks } = makeCtx({
      stateDir,
      python: FAKE_PY,
      jobServiceUrl: "http://svc:9",
      fetchImpl,
    })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    const event = {
      sessionID: "ses-job",
      messages: [{ role: "user", content: "計算せよ" }],
      options: {},
    }
    await hooks.session.context(event)
    // first hook: submit only (no blocking poll for the just-submitted job)
    assert.equal(calls[0].method, "POST")
    assert.equal(calls[0].url, "http://svc:9/v1/jobs")
    assert.ok(Array.isArray(calls[0].body.specs))
    let lines = auditLines(stateDir)
    assert.ok(lines.at(-1).job_submit, "audit must record the submission")
    // budget stays a request payload option; session option untouched (defer)
    assert.equal(event.options.reasoning_budget_tokens, undefined)
    // second turn: bounded sweep collects the terminal job and delivers once
    await hooks.session.context({
      sessionID: "ses-job",
      messages: [{ role: "user", content: "次の質問" }],
      options: {},
    })
    lines = auditLines(stateDir)
    const deliveries = lines.filter((l) => l.delivery === "DELIVERED")
    assert.equal(deliveries.length, 1)
    assert.equal(deliveries[0].tasks[0].task, "k:tool:0")
    assert.equal(deliveries[0].tasks[0].state, "SUCCEEDED")
  } finally {
    process.env.HOME = prevHome
  }
})

test("plugin audits job_error when the service fails (no host fallback)", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "job-state-"))
    const fetchImpl = async () => {
      throw new Error("service down")
    }
    const { ctx, hooks } = makeCtx({
      stateDir,
      python: FAKE_PY,
      jobServiceUrl: "http://svc:9",
      fetchImpl,
    })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    await hooks.session.context({
      sessionID: "ses-err",
      messages: [{ role: "user", content: "計算せよ" }],
      options: {},
    })
    const lines = auditLines(stateDir)
    const jobLine = lines.at(-1)
    assert.ok(jobLine.job_error.includes("service down"))
  } finally {
    process.env.HOME = prevHome
  }
})

test("plugin without jobServiceUrl never touches the network", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "job-state-"))
    const fetchImpl = async () => {
      throw new Error("network must not be used")
    }
    const { ctx, hooks } = makeCtx({ stateDir, python: FAKE_PY, fetchImpl })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    await hooks.session.context({
      sessionID: "ses-net",
      messages: [{ role: "user", content: "計算せよ" }],
      options: {},
    })
    const lines = auditLines(stateDir)
    assert.equal(lines[0].job, undefined)
    assert.equal(lines[0].job_error, undefined)
  } finally {
    process.env.HOME = prevHome
  }
})

test("plugin.cancel routes DELETE through the job client", async () => {
  const plugin = await loadPlugin()
  const calls = []
  const fetchImpl = async (url, init) => {
    calls.push({ url, method: init.method })
    return jsonResponse({ cancelled: true })
  }
  assert.equal(await plugin.cancel("http://svc:9", "j1", { fetchImpl }), true)
  assert.deepEqual(calls, [{ url: "http://svc:9/v1/jobs/j1", method: "DELETE" }])
})