// OpenCode 2.x plugin: deterministic reasoning-route adapter (7 modes).
// The live thinking-depth plugin remains the SINGLE effective thinking-budget
// controller: this adapter never writes the reasoning budget option. The
// router decision is persisted/logged only (auto_enabled=false); enabling any
// tool stays the caller's decision. Every failure keeps the original behaviour.
import { spawnSync } from "node:child_process"
import { realpathSync } from "node:fs"
import { dirname, resolve } from "node:path"
import { fileURLToPath } from "node:url"

// Resolve symlinks, so the plugin can be linked into an OpenCode plugin folder.
const SRC = resolve(dirname(realpathSync(fileURLToPath(import.meta.url))), "../../../..")

function lastUserText(messages) {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const m = messages[i]
    if (m && m.role === "user" && typeof m.content === "string" && m.content.trim()) {
      return m.content
    }
  }
  return ""
}

function route(text) {
  try {
    const child = spawnSync(
      "python3",
      ["-m", "optimizer_platform.interfaces.cli.reasoning_router", "--stdin"],
      {
        input: text,
        // PYTHONSAFEPATH: never import modules from the project being worked on.
        env: { ...process.env, PYTHONPATH: SRC, PYTHONSAFEPATH: "1" },
        timeout: 15_000,
        maxBuffer: 1 << 20,
      },
    )
    if (child.status !== 0 || !child.stdout.length) return null
    return JSON.parse(child.stdout.toString())
  } catch {
    return null
  }
}

export default {
  id: "reasoning-adapter",
  setup: async (ctx) => {
    await ctx.session.hook("context", (event) => {
      const decision = route(lastUserText(event.messages ?? []))
      if (!decision) return
      // Persisted/logged annotation only; the budget controller is untouched.
      console.error(`[reasoning-adapter] ${JSON.stringify(decision)}`)
    })
  },
}