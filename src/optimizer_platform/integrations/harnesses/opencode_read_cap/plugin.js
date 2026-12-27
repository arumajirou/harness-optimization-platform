// OpenCode 2.x plugin: cap long `read` output at whole lines and state the exact next offset.
// Any output whose continuation cannot be stated exactly, and every failure, keeps the original.
const DEFAULT_CAP_BYTES = 4096
const HEADER = /^(Read file .+, lines )(\d+)-(\d+)$/

const bytes = (text) => Buffer.byteLength(text, "utf8")

export function capRead(text, cap) {
  if (!(cap > 0) || bytes(text) <= cap) return text
  const [first, ...lines] = text.split("\n")
  const header = HEADER.exec(first)
  if (!header) return text
  const start = Number(header[2])
  const end = Number(header[3])
  // Exactly the lines the header names: no pointer or note from OpenCode or another plugin.
  if (lines.length !== end - start + 1) return text
  if (!lines.every((line, i) => line.startsWith(`${start + i}: `))) return text

  let kept
  let body = 0
  for (let i = 0; i < lines.length - 1; i++) {
    const last = start + i
    const left = end - last
    const head = `${header[1]}${start}-${last}`
    const notice =
      `[Read cap: showing lines ${start}-${last} of ${start}-${end}; ` +
      `${left} more ${left === 1 ? "line" : "lines"}. Continue reading with offset: ${last + 1}]`
    body += bytes(lines[i]) + 1
    if (bytes(head) + 1 + body + bytes(notice) > cap) break
    kept = { head, notice, count: i + 1 }
  }
  return kept ? [kept.head, ...lines.slice(0, kept.count), kept.notice].join("\n") : text
}

export default {
  id: "read-cap",
  setup: async (ctx) => {
    const cap = Number(process.env.OPENCODE_READ_CAP_BYTES ?? DEFAULT_CAP_BYTES)
    await ctx.tool.hook("execute.after", (event) => {
      try {
        // Code Mode scripts process the text themselves, so they get all of it.
        if (event.tool !== "read" || event.status !== "completed" || event.codemode) return
        // OpenCode already limited this output and does not say how many lines are left.
        if (event.result.metadata?.truncated || event.result.output?.truncated) return
        const { content } = event.result
        const capped = typeof content === "string"
          ? capRead(content, cap)
          : content.map((part) => (part.type === "text" ? { ...part, text: capRead(part.text, cap) } : part))
        event.result = { ...event.result, content: capped }
      } catch {
        // Keep the original output.
      }
    })
  },
}
