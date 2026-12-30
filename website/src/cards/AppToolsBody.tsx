/**
 * The body of an app card (`app.install`, `app.update`, ...): every agent tool the
 * press approves, every other grant the install itself approves, and every grant an
 * install never approves, which waits for the app's own page. The gateway builds the
 * rows from the registry row the install acts on (`change_card_app_plans.tool_rows` /
 * `grant_rows`); the press approves exactly the tools drawn here.
 * Text is the app publisher's: drawn as text, never as markup.
 */
import { i18nT } from '../i18n/t'
import type { Card, CardChange } from '../api/cards'
import { CardRow, type KindBodyProps } from './kindBodies'

/** The `field` of one agent tool row (`change_card_app_plans.TOOL_FIELD`). */
export const APP_TOOL_FIELD = 'app_agent_tool'
/** The `field` of one grant the install approves (`change_card_app_plans.INSTALL_GRANT_FIELD`). */
export const APP_INSTALL_GRANT_FIELD = 'app_grant_install'
/** The `field` of one grant left for the app's page (`change_card_app_plans.GRANT_FIELD`). */
export const APP_GRANT_FIELD = 'app_grant'

/** The rows this body draws, which the shared change list leaves out. */
export const APP_BODY_FIELDS: ReadonlySet<string> = new Set([APP_TOOL_FIELD, APP_INSTALL_GRANT_FIELD, APP_GRANT_FIELD])

const text = (v: unknown) => (typeof v === 'string' ? v : '')

function Rows({ rows, testId }: { rows: CardChange[]; testId: string }) {
  return (
    <ul className="m-0 list-none p-0" data-testid={testId}>
      {rows.map(row => (
        <li key={row.label} className="mb-1 last:mb-0 [overflow-wrap:anywhere]">
          <code className="text-[12px] font-medium">{row.label}</code>
          {text(row.after) && <div className="text-[12px] leading-4 text-muted">{text(row.after)}</div>}
        </li>
      ))}
    </ul>
  )
}

function rowsOf(card: Pick<Card, 'changes'>, field: string): CardChange[] {
  return card.changes.filter(c => c.field === field)
}

export function AppToolsBody({ card }: KindBodyProps) {
  const tools = rowsOf(card, APP_TOOL_FIELD)
  const installGrants = rowsOf(card, APP_INSTALL_GRANT_FIELD)
  const grants = rowsOf(card, APP_GRANT_FIELD)
  if (!tools.length && !installGrants.length && !grants.length) return null
  return (
    <>
      {tools.length > 0 && (
        <CardRow label={i18nT('components.appstore.trustAppModal.agent_tools_heading')} testId="app-card-tools">
          <Rows rows={tools} testId="app-card-tool-list" />
        </CardRow>
      )}
      {installGrants.length > 0 && (
        <CardRow label={i18nT('components.changeCards.app_install_grants_heading')} testId="app-card-install-grants">
          <Rows rows={installGrants} testId="app-card-install-grant-list" />
        </CardRow>
      )}
      {grants.length > 0 && (
        <CardRow label={i18nT('components.changeCards.app_grants_heading')} testId="app-card-grants">
          <Rows rows={grants} testId="app-card-grant-list" />
        </CardRow>
      )}
    </>
  )
}
