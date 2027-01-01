// Plugin-level integration tests for the reasoning adapter (mock runtime).
// Run: node --test tests/node/
// The ctx shim mirrors the empirically verified OpenCode 2.6.5 runtime surface
// (ctx.session.hook / ctx.tool.hook / ctx.options / ctx.location). The router
// is exercised both through a fake pinned interpreter (call counting, canned
// decisions, timeouts) and through the real Python CLI (end-to-end smoke).
import assert from "node:assert/strict"
import { spawnSync } from "node:child_process"
import { existsSync, mkdirSync, readFileSync, mkdtempSync, writeFileSync, chmodSync } from "node:fs"
import { tmpdir } from "node:os"
import { dirname, join, resolve } from "node:path"
import { test } from "node:test"
import { fileURLToPath } from "node:url"

const PLUGIN = resolve(
  dirname(fileURLToPath(import.meta.url)),
  "../../src/optimizer_platform/integrations/harnesses/opencode_reasoning_adapter/plugin.js",
)
const FAKE_PY = resolve(dirname(fileURLToPath(import.meta.url)), "fixtures/fake_router.py")

function makeHome({ thinkingDepth = false, pythonReason = true, shellAllow = true } = {}) {
  const home = mkdtempSync(join(tmpdir(), "adapter-home-"))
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

test("fail-closed on unsupported runtime API", async () => {
  const plugin = await loadPlugin()
  await assert.rejects(() => plugin.setup({}), /unsupported OpenCode runtime API/)
  await assert.rejects(() => plugin.setup({ session: {} }), /unsupported OpenCode runtime API/)
})

test("enabled=false registers nothing (rollback-safe)", async () => {
  const home = makeHome()
  const stateDir = mkdtempSync(join(tmpdir(), "adapter-state-"))
  const { ctx, hooks } = makeCtx({ enabled: false, stateDir, python: FAKE_PY })
  const plugin = await loadPlugin()
  await plugin.setup(ctx)
  assert.deepEqual(hooks.session, {})
  assert.deepEqual(hooks.tool, {})
})

test("defer mode never writes the budget; audit records proposal", async () => {
  const home = makeHome({ thinkingDepth: true })
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "adapter-state-"))
    const { ctx, hooks } = makeCtx({ stateDir, python: FAKE_PY })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    const event = {
      sessionID: "ses-1",
      messages: [{ role: "user", content: "合計を計算し、その結果の意味を説明せよ" }],
      options: {},
    }
    await hooks.session.context(event)
    assert.equal(event.options.reasoning_budget_tokens, undefined)
    const lines = auditLines(stateDir)
    assert.equal(lines.length, 1)
    assert.ok(lines[0].route.mode)
    assert.ok(typeof lines[0].route.proposed_budget === "number")
    assert.equal(lines[0].applied_budget, null)
    assert.equal(lines[0].cache_hit, false)
  } finally {
    process.env.HOME = prevHome
  }
})

test("own mode writes the clamped candidate budget", async () => {
  const home = makeHome({ thinkingDepth: false })
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "adapter-state-"))
    const { ctx, hooks } = makeCtx({ stateDir, python: FAKE_PY, budgetWriter: "own" })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    const event = {
      sessionID: "ses-2",
      messages: [{ role: "user", content: "計算せよ" }],
      options: {},
    }
    await hooks.session.context(event)
    // fake router answers budget 3000 -> clamped to candidate 2048
    assert.equal(event.options.reasoning_budget_tokens, 2048)
    const lines = auditLines(stateDir)
    assert.equal(lines[0].applied_budget, 2048)
    assert.equal(lines[0].budget_writer, "own")
  } finally {
    process.env.HOME = prevHome
  }
})

test("own mode refused while thinking-depth exists (single writer)", async () => {
  const home = makeHome({ thinkingDepth: true })
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "adapter-state-"))
    const { ctx } = makeCtx({ stateDir, python: FAKE_PY, budgetWriter: "own" })
    const plugin = await loadPlugin()
    await assert.rejects(() => plugin.setup(ctx), /single-writer rule/)
  } finally {
    process.env.HOME = prevHome
  }
})

test("unchanged task is classified once (cache)", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "adapter-state-"))
    const counter = join(stateDir, "calls.txt")
    const { ctx, hooks } = makeCtx({ stateDir, python: FAKE_PY, extraCliArgs: ["--cache-counter", counter] })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    const message = { role: "user", content: "設計の責務を説明せよ" }
    for (let i = 0; i < 3; i += 1) {
      await hooks.session.context({ sessionID: "ses-3", messages: [message], options: {} })
    }
    const calls = parseInt(readFileSync(counter, "utf8"), 10)
    assert.equal(calls, 1)
    const lines = auditLines(stateDir)
    assert.equal(lines.length, 3)
    assert.deepEqual(lines.map((l) => l.cache_hit), [false, true, true])
  } finally {
    process.env.HOME = prevHome
  }
})

test("structured content parts are extracted", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "adapter-state-"))
    const echo = join(stateDir, "echo.txt")
    const { ctx, hooks } = makeCtx({ stateDir, python: FAKE_PY, extraCliArgs: ["--echo-to", echo] })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    const messages = [{
      role: "user",
      content: [
        { type: "text", text: "_part_a" },
        { type: "image", data: "ignored" },
        { type: "text", text: "_part_b" },
      ],
    }]
    await hooks.session.context({ sessionID: "ses-4", messages, options: {} })
    assert.equal(readFileSync(echo, "utf8"), "_part_a\n_part_b")
  } finally {
    process.env.HOME = prevHome
  }
})

test("router timeout fails closed with audit record", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "adapter-state-"))
    const { ctx, hooks } = makeCtx({ stateDir, python: FAKE_PY, extraCliArgs: ["--sleep-ms", "3000"], timeoutMs: 150 })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    await hooks.session.context({
      sessionID: "ses-5",
      messages: [{ role: "user", content: "遅いタスク" }],
      options: {},
    })
    const lines = auditLines(stateDir)
    assert.equal(lines[0].route_error, true)
  } finally {
    process.env.HOME = prevHome
  }
})

test("unavailable shell tool is denied before execution", async () => {
  const home = makeHome({ shellAllow: false })
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "adapter-state-"))
    const { ctx, hooks } = makeCtx({ stateDir, python: FAKE_PY })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    await assert.rejects(
      () => hooks.tool["execute.before"]({ sessionID: "ses-6", tool: "shell" }),
      /denied shell/,
    )
  } finally {
    process.env.HOME = prevHome
  }
})

test("recovery limits: identical stop and repair budget", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "adapter-state-"))
    const { ctx, hooks } = makeCtx({ stateDir, python: FAKE_PY })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    const before = hooks.tool["execute.before"]
    const after = hooks.tool["execute.after"]
    const event = { sessionID: "ses-7", tool: "shell", input: { command: "same" } }
    await after({ ...event, status: "failed", result: { error: "boom" } })
    await after({ ...event, status: "failed", result: { error: "boom" } })
    await assert.rejects(() => before({ ...event }), /identical failures/)
    // distinct failures keep retrying until the repair limit
    for (let i = 0; i < 5; i += 1) {
      await after({
        sessionID: "ses-8",
        tool: "shell",
        input: { command: `cmd-${i}` },
        status: "failed",
        result: { error: `e${i}` },
      })
    }
    await assert.rejects(
      () => before({ sessionID: "ses-8", tool: "shell", input: { command: "cmd-5" } }),
      /repair limit/,
    )
  } finally {
    process.env.HOME = prevHome
  }
})

test("real python CLI end-to-end: routing decision reaches audit", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "adapter-state-"))
    const { ctx, hooks } = makeCtx({ stateDir })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    await hooks.session.context({
      sessionID: "ses-9",
      messages: [{ role: "user", content: "1から100までの素数を数えよ" }],
      options: {},
    })
    const lines = auditLines(stateDir)
    assert.equal(lines[0].route.mode, "PYTHON")
    assert.equal(lines[0].route.required_tools.includes("python_reason"), true)
  } finally {
    process.env.HOME = prevHome
  }
})

test("language check runs on assistant output (ja ok, zh violation)", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "adapter-state-"))
    const { ctx, hooks } = makeCtx({ stateDir, python: FAKE_PY })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    const base = { sessionID: "ses-lang", options: {} }
    await hooks.session.context({
      ...base,
      messages: [
        { role: "user", content: "説明せよ" },
        { role: "assistant", content: "これは日本語の回答です" },
      ],
    })
    await hooks.session.context({
      ...base,
      messages: [
        { role: "user", content: "説明せよ" },
        { role: "assistant", content: "这是一个中文回答" },
      ],
    })
    const lines = auditLines(stateDir)
    assert.equal(lines[0].language_check, "ok")
    assert.equal(lines[1].language_check, "violation")
  } finally {
    process.env.HOME = prevHome
  }
})

test("memory db path is passed through when configured", async () => {
  const home = makeHome()
  const prevHome = process.env.HOME
  process.env.HOME = home
  try {
    const stateDir = mkdtempSync(join(tmpdir(), "adapter-state-"))
    const db = join(stateDir, "routing.sqlite")
    const echo = join(stateDir, "args.txt")
    const { ctx, hooks } = makeCtx({ stateDir, python: FAKE_PY, extraCliArgs: ["--echo-args-to", echo], memoryDb: db })
    const plugin = await loadPlugin()
    await plugin.setup(ctx)
    await hooks.session.context({ sessionID: "ses-10", messages: [{ role: "user", content: "x" }], options: {} })
    const recorded = readFileSync(echo, "utf8")
    assert.ok(recorded.includes(db), "memory-db must be forwarded to the pinned CLI")
  } finally {
    process.env.HOME = prevHome
  }
})