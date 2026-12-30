/**
 * The two chat rows that drive a KAS workflow turn which sends the model no
 * prompt of its own (`kas_workflows/router.py`), read back from a message:
 *
 *   Reconnect workflow runs (reconnect <token>)                after a restart
 *   [Workflow `name` completed] Kiro Agent's reply follows (observe <token>)
 *
 * `KasTurnMarker.tsx` draws them; the pinned prompt (`utils/pinnedPrompt.ts`)
 * leaves them out, since a person did not type them. This module imports no
 * part, so both can read a row before any workflow code has loaded.
 */
import type { ChatMessage } from '../../../types'

const RECONNECT_RE = /^Reconnect workflow runs \(reconnect [0-9a-f]{32}\)\s*$/
const OBSERVE_RE = /^\[Workflow `([^`\n]*)` ([a-z]+)\] .* \(observe [0-9a-f]{32}\)\s*$/

/** A gateway-written workflow turn row, by kind. */
export type KasTurnMarker =
  | { kind: 'reconnect' }
  | { kind: 'observe'; name: string; status: string }

/** Whether the gateway wrote this `user` row, rather than a person, an app, a
 *  cron job or another session whose text has a marker's shape. The gateway marks
 *  the row of every marker it sends (`meta.kas_marker`, `KAS_MARKER_META_KEY` in
 *  `chat_utils_injected_rows.py`), and no client can: `/api/chat` drops the key. No
 *  other mark counts, since a client can send some of them and any row a person did
 *  not type carries others. A marker row saved before the gateway marked them shows
 *  its text. A row that says it holds a person's words (`human`) is not one. */
function writtenByGateway(meta: ChatMessage['meta']): boolean {
  return meta?.kas_marker === true && meta.human !== true
}

/** The workflow turn row `message` is, or null for any other message. */
export function parseKasTurnMarker(message: Pick<ChatMessage, 'role' | 'content' | 'meta'>): KasTurnMarker | null {
  if (message.role !== 'user' || typeof message.content !== 'string' || !writtenByGateway(message.meta)) return null
  const text = message.content
  const m = OBSERVE_RE.exec(text)
  if (m) return { kind: 'observe', name: m[1] || 'workflow', status: m[2] }
  if (RECONNECT_RE.test(text)) return { kind: 'reconnect' }
  return null
}
