// Async Job API client for OpenCode plugins (Build/Auto runtime path).
// Drives the job service HTTP API: submit / poll / retrieve / cancel.
// This is the integration that makes tool + inference execution flow through
// the asynchronous DAG scheduler instead of classification-only plugins.

const TERMINAL = new Set(["SUCCEEDED", "FAILED", "CANCELLED"])

async function request(baseUrl, path, { method = "GET", body, timeoutMs = 15000, fetchImpl } = {}) {
  const fetchFn = fetchImpl ?? globalThis.fetch
  const url = `${String(baseUrl).replace(/\/$/, "")}${path}`
  const init = {
    method,
    signal: AbortSignal.timeout(timeoutMs),
  }
  if (body !== undefined) {
    init.headers = { "Content-Type": "application/json" }
    init.body = JSON.stringify(body)
  }
  return fetchFn(url, init)
}

export async function submitJobs(baseUrl, specs, opts = {}) {
  const res = await request(baseUrl, "/v1/jobs", { method: "POST", body: { specs }, ...opts })
  if (!res.ok) throw new Error(`job submit failed: HTTP ${res.status}`)
  const data = await res.json()
  return data.jobs
}

export async function pollJob(baseUrl, jobId, opts = {}) {
  const res = await request(baseUrl, `/v1/jobs/${encodeURIComponent(jobId)}`, opts)
  if (!res.ok) throw new Error(`job poll failed: HTTP ${res.status}`)
  return res.json()
}

export async function retrieveJob(baseUrl, jobId, opts = {}) {
  const data = await pollJob(baseUrl, jobId, opts)
  if (data.state !== "SUCCEEDED") {
    throw new Error(`job ${jobId} is ${data.state}, not SUCCEEDED`)
  }
  return data.result
}

export async function cancelJob(baseUrl, jobId, opts = {}) {
  const res = await request(baseUrl, `/v1/jobs/${encodeURIComponent(jobId)}`, {
    method: "DELETE",
    ...opts,
  })
  if (!res.ok) throw new Error(`job cancel failed: HTTP ${res.status}`)
  return (await res.json()).cancelled
}

export async function waitForTerminal(baseUrl, jobId, { timeoutMs = 30000, intervalMs = 50, ...opts } = {}) {
  const deadline = Date.now() + timeoutMs
  for (;;) {
    const data = await pollJob(baseUrl, jobId, opts)
    if (TERMINAL.has(data.state)) return data
    if (Date.now() > deadline) {
      throw new Error(`job ${jobId} not terminal within ${timeoutMs}ms`)
    }
    await new Promise((resolvePromise) => setTimeout(resolvePromise, intervalMs))
  }
}

// Routing decision -> job service specs. Tool modes keep every required tool
// as its own task; NATIVE_* and HYBRID add a final inference task that
// depends on all tool tasks (dependency-aware DAG, issue #53 P1-6).
export function specsFromDecision(decision, text, taskKey) {
  const options = { reasoning_budget_tokens: decision.budget }
  const tools = (decision.required_tools ?? []).map((tool, index) => ({
    task_id: `${taskKey}:tool:${index}`,
    kind: "tool",
    resource_class: "cpu",
    tool,
    payload: { mode: decision.mode, prompt: text, options },
  }))
  const specs = [...tools]
  const mode = decision.mode
  if (mode === "NATIVE_SIMPLE" || mode === "NATIVE_DEEP" || mode === "HYBRID") {
    specs.push({
      task_id: `${taskKey}:infer`,
      kind: "inference",
      resource_class: "gpu",
      deps: tools.map((tool) => tool.task_id),
      payload: { mode, prompt: text, options },
    })
  }
  return specs
}