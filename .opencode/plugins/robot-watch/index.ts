/**
 * robot-watch — auto-listen/act hook for the Reachy Mini (OpenCode V2 plugin).
 *
 * Design source: out/hook-research/report.md (2026-12-25), verified by the
 * main agent (check_facts all_found 38/38, evidence grade matches).
 *
 * Two observation routes, per the report's recommendation:
 *
 *  1. FLAG-FREE (v1 primary): poll the Reachy daemon's /api/state/doa every
 *     POLL_MS. When `speech_detected` flips false -> true (edge-triggered,
 *     debounced), wake the project's agent session with ctx.session.prompt()
 *     instructing it to call the reachy MCP `listen` tool, transcribe, act.
 *     Trigger surface verified live 2026-12-25: /api/state/doa returns
 *     {"angle": <rad>, "speech_detected": <bool>}.
 *
 *  2. MCP EVENTS (feature-detected, best-effort): subscribe to
 *     `experimental.mcp.event` and LOG arrivals (type + payload shape).
 *     The event type exists in the v2.3.2 event union, but end-to-end
 *     delivery of fastmcp stdio notifications through it is UNVERIFIED
 *     (report Gaps 1/2/4: mcp_events flag, payload shape). This subscription
 *     is the runtime instrument that will settle those gaps; the wake path
 *     never hard-depends on it.
 *
 * Config (env on the OpenCode server process, or the project .env):
 *   REACHY_BASE_URL        daemon base URL   (default: from .env, then
 *                                             http://localhost:8000)
 *   ROBOT_WATCH_DISABLED=1  kill switch (polling + subscription off)
 *   ROBOT_WATCH_POLL_MS    poll interval     (default 2000, min 500)
 *   ROBOT_WATCH_DEBOUNCE_MS wake debounce   (default 10000)
 *
 * Plain-object export form (the pattern proven by workledger.ts); V2 reads
 * `id` + `setup()` from the default export.
 */

import { readFileSync } from "node:fs"

const DEFAULT_POLL_MS = 2000
const DEFAULT_DEBOUNCE_MS = 10_000

/** Minimal .env parse — single source of truth stays the project .env. */
function readEnvFile(dir: string): Record<string, string> {
  const out: Record<string, string> = {}
  try {
    const text = readFileSync(`${dir}/.env`, "utf8")
    for (const line of text.split("\n")) {
      const m = line.match(/^\s*([A-Z_][A-Z0-9_]*)\s*=\s*(.*)\s*$/i)
      if (m) out[m[1]] = m[2].replace(/^["']|["']$/g, "")
    }
  } catch {
    /* no .env — fine */
  }
  return out
}

function resolveDaemonUrl(dir: string): string {
  const env = readEnvFile(dir)
  return (
    process.env.REACHY_BASE_URL ||
    env.REACHY_BASE_URL ||
    "http://localhost:8000"
  ).replace(/\/$/, "")
}

/**
 * Find the session to wake: the most recent session in the plugin's project
 * directory. Shape-defensive because SessionPromptInput / list response
 * shapes were not documented on the API page (report Gap 5).
 */
async function pickTarget(ctx: any): Promise<string | undefined> {
  try {
    const page = await ctx.session.list({
      directory: ctx.location?.directory,
      limit: 20,
    })
    const list: any[] = page?.sessions ?? page?.items ?? []
    const first = list[0]
    const id = first?.id ?? first?.sessionID
    if (!id && list.length) {
      console.log(`[robot-watch] session list shape: ${JSON.stringify(first).slice(0, 200)}`)
    }
    return id
  } catch (err) {
    console.log(`[robot-watch] pickTarget failed: ${String(err)}`)
    return undefined
  }
}

export default {
  id: "robot-watch",
  async setup(ctx: any) {
    if (process.env.ROBOT_WATCH_DISABLED === "1") {
      console.log("[robot-watch] disabled via ROBOT_WATCH_DISABLED=1")
      return
    }

    const dir = ctx.location?.directory ?? process.cwd()
    const daemon = resolveDaemonUrl(dir)
    const pollMs = Math.max(500, Number(process.env.ROBOT_WATCH_POLL_MS) || DEFAULT_POLL_MS)
    const debounceMs = Math.max(1000, Number(process.env.ROBOT_WATCH_DEBOUNCE_MS) || DEFAULT_DEBOUNCE_MS)

    console.log(`[robot-watch] active: daemon=${daemon} poll=${pollMs}ms debounce=${debounceMs}ms dir=${dir}`)

    // --- Route 2: MCP events, feature-detected (log-only, never wakes) ---
    const ac = new AbortController()
    void (async () => {
      try {
        for await (const event of ctx.event.subscribe({
          types: ["experimental.mcp.event"],
          signal: ac.signal,
        })) {
          // Runtime evidence for report Gaps 2/4: does anything arrive, and
          // what shape does data carry?
          console.log(
            `[robot-watch] MCP event: ${event.type} data=${JSON.stringify(event.data ?? null).slice(0, 300)}`,
          )
        }
      } catch (err) {
        console.log(`[robot-watch] mcp-event subscription ended: ${String(err)}`)
      }
    })()

    // --- Route 1: flag-free daemon polling (v1 wake trigger) ---
    let prevSpeech = false
    let lastWakeAt = 0
    let pollErrors = 0

    const poll = setInterval(async () => {
      try {
        const resp = await fetch(`${daemon}/api/state/doa`, { signal: ac.signal })
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
        const state: any = await resp.json()
        const speech = Boolean(state?.speech_detected)
        const angle = Number(state?.angle)

        if (speech && !prevSpeech) {
          const now = Date.now()
          if (now - lastWakeAt >= debounceMs) {
            lastWakeAt = now
            const sessionID = await pickTarget(ctx)
            if (!sessionID) {
              console.log("[robot-watch] speech detected but no session to wake")
            } else {
              // Fixed instruction text; only a bounded number from the daemon
              // enters the prompt (report §6: robot input is untrusted).
              await ctx.session.prompt({
                sessionID,
                text:
                  `[robot-watch] Speech detected at the robot` +
                  (Number.isFinite(angle) ? ` (angle ${angle.toFixed(2)} rad)` : "") +
                  `. Call operate_robot with tool_name "listen" ` +
                  `(parameters {"duration": 6}) to transcribe what was said, ` +
                  `then act on it via the reachy tools (speak/move/express as fitting). ` +
                  `If nothing meaningful was said, do nothing.`,
              })
              console.log(`[robot-watch] woke session ${sessionID} for speech event`)
            }
          }
        }
        prevSpeech = speech
        pollErrors = 0
      } catch (err) {
        pollErrors += 1
        if (pollErrors % 30 === 1) {
          console.log(`[robot-watch] poll error (#${pollErrors}): ${String(err).slice(0, 150)}`)
        }
      }
    }, pollMs)

    // Cleanup discipline (report §6): abort the stream, clear the timer.
    return () => {
      ac.abort()
      clearInterval(poll)
      console.log("[robot-watch] unloaded")
    }
  },
}
