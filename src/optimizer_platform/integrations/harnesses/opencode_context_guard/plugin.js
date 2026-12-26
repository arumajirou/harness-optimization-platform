// OpenCode 2.x plugin: reduce shell output before it reaches the model.
// Every failure keeps the original output.
import { spawnSync } from "node:child_process"
import { realpathSync } from "node:fs"
import { dirname, resolve } from "node:path"
import { fileURLToPath } from "node:url"

// Resolve symlinks, so the plugin can be linked into an OpenCode plugin folder.
const SRC = resolve(dirname(realpathSync(fileURLToPath(import.meta.url))), "../../../..")

function reduce(text, command) {
  try {
    const child = spawnSync(
      "python3",
      ["-m", "optimizer_platform.interfaces.cli.context_guard", `--command=${command}`],
      {
        input: text,
        // PYTHONSAFEPATH: never import modules from the project being worked on.
        env: { ...process.env, PYTHONPATH: SRC, PYTHONSAFEPATH: "1" },
        timeout: 15_000,
        maxBuffer: 1 << 28,
      },
    )
    return child.status === 0 && child.stdout.length ? child.stdout.toString() : text
  } catch {
    return text
  }
}

export default {
  id: "context-guard",
  setup: async (ctx) => {
    await ctx.tool.hook("execute.after", (event) => {
      if (event.tool !== "shell" || event.status !== "completed") return
      // OpenCode's own cut text holds the only pointer to the complete file.
      if (event.result.output?.truncated) return
      const command = event.input?.command
      // Without the command, reading a saved original would be reduced again.
      if (typeof command !== "string") return
      const { content } = event.result
      event.result = {
        ...event.result,
        content: typeof content === "string"
          ? reduce(content, command)
          : content.map((part) => (part.type === "text" ? { ...part, text: reduce(part.text, command) } : part)),
      }
    })
  },
}
