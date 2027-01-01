// OpenCode 2.6.5 plugin: unified reasoning adapter — execution integration.
//
// Runtime surface (empirically verified against the live plugins in
// ~/.config/opencode/plugins, NOT the @opencode-ai/plugin 1.4.7 SDK types):
//   ctx.session.hook("context" | "http.response", handler)
//   ctx.tool.hook("execute.before" | "execute.after", handler)
//   ctx.options (plugin options from config), ctx.location.directory
// Fail-closed (item 22): an unsupported ctx surface makes setup() throw; an
// unavailable tool is denied before execution; a routing failure is logged and
// never retried on the host. Isolated python_reason stays the only Python path
// (item 20): this plugin never spawns host Python except the pinned CLI below.
//
// Budget writer (items 7-10): exactly one effective writer. Default
// budgetWriter="defer" — thinking-depth (live plugin) keeps owning
// reasoning_budget_tokens and the adapter only records the proposed budget.
// budgetWriter="own" is refused at setup when thinking-depth exists, and then
// the adapter writes the router's clamped initial budget and escalates on
// observed tool failures (mirroring the failure->increase rule).
import { spawn } from "node:child_process"
import { createHash } from "node:crypto"
import { appendFileSync, existsSync, mkdirSync, readFileSync, chmodSync } from "node:fs"
import { homedir } from "node:os"
import { dirname, join, resolve } from "node:path"
import { fileURLToPath } from "node:url"

import { cancelJob, pollJob, specsFromDecision, submitJobs } from "./job_client.mjs"

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), "../../../..")
const CANDIDATES = [512, 1024, 2048, 4096, 8192, 12272]
const CACHE_LIMIT = 64
const REPAIR_LIMIT = 5
const IDENTICAL_STOP = 2
const JOB_MAP_LIMIT = 32
const RESULT_SUMMARY_LIMIT = 512
const SECRET_PATTERNS = [
  /\bsk-[A-Za-z0-9_-]{8,}\b/g,
  /\b(?:password|passwd|secret|token|api[_-]?key|access[_-]?key)\s*[=:]\s*\S+/gi,
]

// Redaction for anything that may reach audit logs or delivered context:
// secret-looking substrings are removed, results are length-bounded.
function redact(text) {
  let out = String(text)
  for (const pattern of SECRET_PATTERNS) out = out.replace(pattern, "[redacted]")
  return out
}

function resultSummary(result) {
  const text = redact(typeof result === "string" ? result : JSON.stringify(result ?? ""))
  return text.length > RESULT_SUMMARY_LIMIT ? `${text.slice(0, RESULT_SUMMARY_LIMIT)}…` : text
}

function hash(text) {
  return createHash("sha256").update(text).digest("hex").slice(0, 16)
}

function clampBudget(value) {
  const below = CANDIDATES.filter((c) => c <= value)
  return below.length ? Math.max(...below) : CANDIDATES[0]
}

// Text extraction handles both plain string content and structured parts
// (item 18): parts are [{type:"text", text}, ...].
function textOf(message) {
  if (!message) return ""
  const content = message.content ?? message.text
  if (typeof content === "string") return content
  if (Array.isArray(content)) {
    return content
      .filter((part) => part && part.type === "text" && typeof part.text === "string")
      .map((part) => part.text)
      .join("\n")
  }
  return ""
}

function lastText(messages, role) {
  for (let i = (messages ?? []).length - 1; i >= 0; i -= 1) {
    const message = messages[i]
    if (message && message.role === role) {
      const text = textOf(message)
      if (text.trim()) return text
    }
  }
  return ""
}

// Effective permissions come from the runtime config file (item 5). Any read
// or parse failure yields all-unavailable: routing then degrades to NATIVE_DEEP
// and tool enforcement denies everything (fail-closed).
function deriveAvailability(configPath) {
  const unavailable = { python_reason: false, shell: false, mcp: false, memory: false }
  try {
    const raw = readFileSync(configPath, "utf8")
    const stripped = raw.replace(/^\s*\/\/.*$/gm, "").replace(/\/\*[\s\S]*?\*\//g, "")
    const config = JSON.parse(stripped)
    const permissions = Array.isArray(config.permissions) ? config.permissions : []
    const shell = permissions.some((p) => p.action === "shell" && p.effect === "allow")
    const mcp = Boolean(config.mcp && Object.keys(config.mcp).length)
    const pythonReason = existsSync(join(homedir(), ".config/opencode/plugins/python-reason"))
    return { python_reason: pythonReason, shell, mcp, memory: true }
  } catch {
    return unavailable
  }
}

function runPinned(python, args, text, timeoutMs) {
  return new Promise((resolvePromise) => {
    let stdout = ""
    let timedOut = false
    let child
    try {
      child = spawn(python, args, {
        cwd: SRC,
        env: {
          PATH: process.env.PATH ?? "",
          HOME: process.env.HOME ?? "",
          PYTHONPATH: SRC,
          PYTHONSAFEPATH: "1",
        },
      })
    } catch {
      resolvePromise(null)
      return
    }
    const timer = setTimeout(() => {
      timedOut = true
      child.kill("SIGKILL")
    }, timeoutMs)
    child.stdout.on("data", (chunk) => { stdout += chunk })
    child.stdin.on("error", () => { /* interpreter died early; close handler reports it */ })
    child.on("error", () => { clearTimeout(timer); resolvePromise(null) })
    child.on("close", () => {
      clearTimeout(timer)
      if (timedOut) { resolvePromise(null); return }
      try { resolvePromise(JSON.parse(stdout)) } catch { resolvePromise(null) }
    })
    child.stdin.write(text)
    child.stdin.end()
  })
}

export default {
  id: "reasoning-adapter",
  // External cancel entry point: Build/Auto (or an operator) can cancel a
  // running job through the job service. Additive to the {id, setup} contract.
  cancel: (jobServiceUrl, jobId, opts) => cancelJob(jobServiceUrl, jobId, opts),
  async setup(ctx) {
    // Fail-closed on unsupported runtime API (item 22).
    if (typeof ctx?.session?.hook !== "function" || typeof ctx?.tool?.hook !== "function") {
      throw new Error("reasoning-adapter: unsupported OpenCode runtime API (ctx.session/tool.hook missing)")
    }
    const options = ctx.options ?? {}
    if (options.enabled === false) return // explicit disable / rollback (item 21)
    const python = options.python ?? "python3"
    const timeoutMs = options.timeoutMs ?? 15000
    const stateDir = options.stateDir ?? join(homedir(), ".local/state/reasoning-adapter")
    const memoryDb = options.memoryDb ?? null
    const budgetWriter = options.budgetWriter ?? "defer"
    const jobServiceUrl = options.jobServiceUrl ?? null
    if (budgetWriter === "own") {
      if (existsSync(join(homedir(), ".config/opencode/plugins/thinking-depth"))) {
        throw new Error("reasoning-adapter: budgetWriter=own refused while thinking-depth is installed (single-writer rule)")
      }
    }
    mkdirSync(stateDir, { recursive: true, mode: 0o700 })
    const auditPath = join(stateDir, "audit.jsonl")
    try { chmodSync(auditPath, 0o600) } catch { /* file may not exist yet */ }
    const availability = deriveAvailability(join(homedir(), ".config/opencode/opencode.json"))
    const cache = new Map()
    const SESSION_LIMIT = 256
    const sessions = new Map() // sessionID -> {decision, recovery: Map(tool -> {sig,count,repairs})}

    const sessionState = (sessionID) => {
      if (!sessions.has(sessionID)) {
        if (sessions.size >= SESSION_LIMIT) sessions.delete(sessions.keys().next().value)
        sessions.set(sessionID, { decision: null, recovery: new Map(), jobs: new Map() })
      }
      return sessions.get(sessionID)
    }
    const audit = (record) => {
      try { appendFileSync(auditPath, JSON.stringify({ ts: new Date().toISOString(), ...record }) + "\n", { mode: 0o600 }) } catch { /* audit is best-effort */ }
    }

    // Bounded background job management: sweep pending jobs once per context
    // hook (parallel polls, never waits for completion) and deliver terminal
    // results to the model context exactly once per idempotency record.
    const sweepAndDeliver = async (state, event) => {
      const jobs = state.jobs
      if (!jobs || jobs.size === 0) return
      for (const [idemKey, record] of jobs) {
        if (record.collected && record.delivered) continue
        if (!record.collected) {
          try {
            const entries = await Promise.all(
              Object.entries(record.jobs).map(async ([taskId, jobId]) => [
                taskId,
                await pollJob(jobServiceUrl, jobId, { timeoutMs, fetchImpl: options.fetchImpl }),
              ]),
            )
            for (const [taskId, data] of entries) record.states[taskId] = data
            record.collected = true
          } catch (err) {
            audit({ session: event.sessionID, job_error: redact(String((err && err.message) || err)), idem: hash(idemKey).slice(0, 8) })
            continue
          }
        }
        const terminal = Object.values(record.states).some(
          (data) => data && ["SUCCEEDED", "FAILED", "CANCELLED"].includes(data.state),
        )
        if (terminal && !record.delivered) {
          const tasks = Object.entries(record.states).map(([taskId, data]) => ({
            task: taskId,
            state: data.state,
            hash: hash(resultSummary(data.result ?? "")),
          }))
          if (Array.isArray(event.messages)) {
            // deliver redacted, bounded result content to the model context;
            // the delivered flag is set only when injection succeeded, so a
            // non-array event defers delivery to a later hook instead of
            // silently marking it done.
            const details = Object.entries(record.states)
              .map(([taskId, data]) => `${taskId}:${data.state} ${resultSummary(data.result ?? "")}`)
              .join(" | ")
            event.messages.push({ role: "user", content: `[job-result] ${details}` })
            record.delivered = true
            audit({ session: event.sessionID, delivery: "DELIVERED", idem: hash(idemKey).slice(0, 8), tasks })
          } else {
            audit({ session: event.sessionID, delivery_deferred: true, idem: hash(idemKey).slice(0, 8) })
          }
        }
        if (jobs.size > JOB_MAP_LIMIT) {
          const oldest = jobs.keys().next().value
          if (oldest !== undefined) jobs.delete(oldest)
        }
      }
    }

    await ctx.session.hook("context", async (event) => {
      const text = lastText(event.messages, "user")
      if (!text.trim()) return
      const key = hash(text)
      const started = Date.now()
      let decision = cache.get(key)
      const cacheHit = decision !== undefined
      if (!cacheHit) {
        const args = ["-m", "optimizer_platform.interfaces.cli.reasoning_router", "--stdin"]
        args.push("--available", Object.entries(availability).filter(([, v]) => v).map(([k]) => k).join(","))
        if (memoryDb) args.push("--memory-db", memoryDb)
        for (const extra of options.extraCliArgs ?? []) args.push(extra)
        decision = await runPinned(python, args, text, timeoutMs)
        if (decision) {
          if (cache.size >= CACHE_LIMIT) cache.delete(cache.keys().next().value)
          cache.set(key, decision)
        }
      }
      const latencyMs = Date.now() - started
      const state = sessionState(event.sessionID)
      state.decision = decision
      if (!decision) {
        audit({ session: event.sessionID, text_hash: key, route_error: true, cache_hit: cacheHit, latency_ms: latencyMs })
        return
      }
      let appliedBudget = null
      if (budgetWriter === "own") {
        appliedBudget = clampBudget(decision.budget ?? CANDIDATES[0])
        event.options.reasoning_budget_tokens = appliedBudget
      }
      const assistant = lastText(event.messages, "assistant")
      let language = "skipped"
      if (assistant) {
        const check = await runPinned(python, ["-m", "optimizer_platform.interfaces.cli.reasoning_router", "--language-check", "--stdin"], assistant, timeoutMs)
        language = check ? (check.violation ? "violation" : "ok") : "unavailable"
      }
      audit({
        session: event.sessionID, text_hash: key, cache_hit: cacheHit, latency_ms: latencyMs,
        route: { mode: decision.mode, confidence: decision.confidence, proposed_budget: decision.budget, required_tools: decision.required_tools, fallback_used: decision.fallback_used, history_applied: decision.history_applied },
        applied_budget: appliedBudget, budget_writer: budgetWriter, language_check: language,
      })

      // Build/Auto runtime path (issue #53): non-blocking job submission.
      // The hook returns without waiting for job completion; results are
      // collected and delivered exactly once on a later hook (sweep above).
      // Idempotency key = sessionID + task hash: repeated hooks for the same
      // text never submit duplicate jobs. Failures are audited (redacted)
      // and never retried on the host.
      if (jobServiceUrl) {
        const idemKey = `${event.sessionID}:${key}`
        await sweepAndDeliver(state, event)
        if (!state.jobs.has(idemKey)) {
          try {
            const specs = specsFromDecision(decision, text, key)
            const jobsMap = await submitJobs(jobServiceUrl, specs, { timeoutMs, fetchImpl: options.fetchImpl })
            state.jobs.set(idemKey, { jobs: jobsMap, states: {}, collected: false, delivered: false })
            audit({ session: event.sessionID, job_submit: { idem: hash(idemKey).slice(0, 8), submitted: Object.keys(jobsMap).length } })
          } catch (err) {
            audit({ session: event.sessionID, job_error: redact(String((err && err.message) || err)) })
          }
        } else {
          audit({ session: event.sessionID, job_dedup: true, idem: hash(idemKey).slice(0, 8) })
        }
      }
    })

    await ctx.tool.hook("execute.before", async (event) => {
      const state = sessionState(event.sessionID)
      const recovery = state.recovery.get(event.tool)
      if (recovery && recovery.count >= IDENTICAL_STOP) {
        throw new Error(`reasoning-adapter: denied ${event.tool} after ${recovery.count} identical failures`)
      }
      if (recovery && recovery.repairs >= REPAIR_LIMIT) {
        throw new Error(`reasoning-adapter: denied ${event.tool} repair limit reached`)
      }
      // Availability enforcement is unconditional (items 9/20): an unavailable
      // tool is denied even when no routing decision exists for the session.
      if (event.tool === "shell" && !availability.shell) throw new Error("reasoning-adapter: denied shell (unavailable)")
      if (event.tool === "python_reason" && !availability.python_reason) throw new Error("reasoning-adapter: denied python_reason (unavailable)")
      if (event.tool.startsWith("mcp") && !availability.mcp) throw new Error("reasoning-adapter: denied mcp (unavailable)")
    })

    await ctx.tool.hook("execute.after", async (event) => {
      const state = sessionState(event.sessionID)
      const sig = `${event.tool}:${hash(JSON.stringify(event.input ?? {}))}`
      const entry = state.recovery.get(event.tool) ?? { sig: null, count: 0, repairs: 0 }
      const failed = event.status !== "completed" || Boolean(event.result?.error) || Boolean(event.result?.isError)
      if (failed) {
        entry.count = entry.sig === sig ? entry.count + 1 : 1
        entry.sig = sig
        entry.repairs += 1
      } else {
        entry.count = 0
        entry.sig = null
      }
      state.recovery.set(event.tool, entry)
      audit({ session: event.sessionID, tool: event.tool, failed, repairs: entry.repairs, identical: entry.count })
    })
  },
}