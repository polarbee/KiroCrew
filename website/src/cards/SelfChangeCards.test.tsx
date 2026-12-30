/**
 * The app, skill and plugin cards, and what every finished card shows once its Undo
 * can no longer run: no Undo button after the thing changed since the Apply, the
 * page it is managed on instead, the reason a press cannot be taken back read before
 * the press, and an undone card's earlier value as the one that holds now.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import '../api/client'
import type { Card } from '../api/cards'
import { i18nT } from '../i18n/t'
import { store as reduxStore } from '../store'
import ChangeCard from './ChangeCard'

const NOW = Date.UTC(2026, 0, 15, 12)
const L = (k: string, v?: Record<string, unknown>) => i18nT(`components.changeCards.${k}`, v)

const card = (over: Partial<Card> = {}): Card => ({
  id: 'c1',
  slot_key: 'slot-A',
  kind: 'hook.create',
  revision: 1,
  status: 'applied',
  risk: 'normal',
  title: 'Add hook guard',
  changes: [],
  editable: [],
  params: { name: 'guard' },
  plan: { apply: [], undo: [{ method: 'DELETE', path: '/api/hooks/guard', body: null }] },
  created_at: 1_700_000_000,
  expires_at: NOW + 3_600_000,
  ...over,
})

function mount(c: Card) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={reduxStore}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <ChangeCard card={c} store={() => {}} refresh={() => {}} remove={() => {}} />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
})

afterEach(() => {
  vi.useRealTimers()
})

const changedSinceApply = { code: 'changed_since_apply', message: 'changed since the apply', step: 0, op: 'undo' as const }

describe('a finished card whose Undo was refused because the thing changed', () => {
  it.each([
    ['hook.create', { name: 'guard' }, '/hooks'],
    ['schedule.update', { name: 'daily' }, '/schedule'],
    ['workflow.save', { name: 'ship' }, '/capabilities?tab=workflows'],
    ['denied_command', { pattern: 'rm' }, '/settings/security/rules'],
    ['trust.app', { name: 'radar' }, '/settings/security/apps'],
    ['app.install', { name: 'radar' }, '/apps/detail/radar'],
    ['skill.install', { provider: 'p', skill_id: 's' }, '/capabilities?tab=skills'],
  ])('%s offers no Undo and links its page', (kind, params, href) => {
    mount(card({ kind: kind as Card['kind'], params, error: changedSinceApply }))
    expect(screen.queryByTestId('change-card-undo')).toBeNull()
    expect(screen.getByTestId('change-card-result-link').getAttribute('href')).toBe(href)
    const line = screen.getByTestId('change-card-undo-error')
    expect(line.textContent).toContain(L('refusal_changed_since_apply_linked'))
    expect(line.textContent).not.toContain(L('refusal_changed_since_apply'))
  })

  it('a kind with no page keeps the line that names its own page', () => {
    mount(card({ kind: 'setting.change', params: { path: 'chat.verbosity', value: 'brief' }, error: changedSinceApply }))
    expect(screen.queryByTestId('change-card-undo')).toBeNull()
    expect(screen.getByTestId('change-card-undo-error').textContent).toContain(L('refusal_changed_since_apply'))
  })

  it('an applied card that can still be undone keeps its Undo', () => {
    mount(card())
    expect(screen.getByTestId('change-card-undo')).toBeTruthy()
  })
})

describe('why a card cannot be undone', () => {
  it('a pending removal says so above its buttons', () => {
    mount(card({
      kind: 'skill.remove', status: 'pending', risk: 'tighten', params: { name: 'p/s' },
      undo_unavailable_reason: 'skill_files_not_kept',
      changes: [{ field: 'skill_state', label: 'Skill', before: 'installed', after: 'removed' }],
      plan: { apply: [{ method: 'DELETE', path: '/api/skills/p/s', body: null }], undo: null },
    }))
    expect(screen.getByTestId('change-card-no-undo').textContent).toBe(L('undo_unavailable_skill_files'))
  })

  it.each([
    ['skill_files_not_kept', 'undo_unavailable_skill_files'],
    ['registry_keeps_no_earlier_version', 'undo_unavailable_no_earlier_version'],
    ['not_from_a_registry', 'undo_unavailable_not_from_registry'],
  ])('a finished card gives %s its own line', (reason, key) => {
    mount(card({ kind: 'app.update', params: { name: 'radar' }, undo_unavailable_reason: reason, plan: { apply: [], undo: null } }))
    expect(screen.getByTestId('change-card-undo-unavailable').textContent).toBe(L(key))
  })
})

describe('the app and skill cards', () => {
  it('a skill install card names the skill and lists its files with what each is', () => {
    mount(card({
      kind: 'skill.install', status: 'pending', risk: 'code_exec', title: 'Install skill Fake Skill',
      params: { provider: 'skillsh', skill_id: 'owner/fake' },
      changes: [
        { field: 'skill_name', label: 'Skill', after: 'Fake Skill' },
        { field: 'description', label: 'Description', after: 'Does fake things' },
        { field: 'skill_from', label: 'Source', after: 'skills.sh: owner/fake' },
        { field: 'skill_file', label: 'scripts/a-very-long-folder-name/run.sh', after: 'added_runs_code' },
        { field: 'skill_file', label: 'SKILL.md', after: 'added' },
        { field: 'skill_more_files', label: 'More files', after: '3' },
      ],
      plan: { apply: [{ method: 'POST', path: '/api/skills/-/discover/install', body: {} }], undo: null },
    }))
    expect(screen.getByRole('heading').textContent).toBe(L('title_skill_install', { name: 'Fake Skill' }))
    const rows = screen.getByTestId('change-card-rows')
    expect(rows.textContent).toContain('Does fake things')
    expect(rows.textContent).toContain('skills.sh: owner/fake')
    const paths = within(screen.getByTestId('skill-card-file-list')).getAllByTestId('skill-card-file-path')
    expect(paths.map(p => p.textContent)).toEqual(['scripts/a-very-long-folder-name/run.sh', 'SKILL.md'])
    const tags = screen.getAllByTestId('skill-card-file-tag')
    expect(tags.map(t => t.textContent)).toEqual([L('file_added_runs_code'), L('file_added')])
    expect(tags[0].dataset.runsCode).toBe('')
    expect(screen.getByTestId('skill-card-more-files').textContent).toBe(L('skill_more_files', { formatted: '3' }))
    // The files are the body's, not rows of the shared list as well.
    expect(rows.textContent?.split('SKILL.md')).toHaveLength(2)
  })

  it('an app card that trusts the app says so, as its row does', () => {
    mount(card({
      kind: 'app.install', status: 'pending', risk: 'widen', params: { name: 'radar' },
      changes: [
        { field: 'app_state', label: 'App', before: 'not_installed', after: 'installed' },
        { field: 'app_trust', label: 'Trusted to run code', after: 'https://example.com/radar' },
      ],
      plan: { apply: [{ method: 'POST', path: '/api/apps/registry/install', body: { name: 'radar' } }], undo: null },
    }))
    expect(screen.getByTestId('change-card-risk').textContent).toContain(L('risk_widen_trust_app', { name: 'radar' }))
    expect(screen.getByTestId('change-card-risk').textContent).not.toContain(L('risk_widen'))
    const rows = screen.getByTestId('change-card-rows').textContent ?? ''
    expect(rows).toContain(L('field_app_trust'))
    expect(rows).toContain(L('value_not_installed'))
    expect(rows).toContain(L('value_installed'))
  })

  it('an uninstall card words its rows in the reader’s language and its result says what it did', () => {
    mount(card({
      kind: 'app.uninstall', params: { name: 'radar' },
      changes: [
        { field: 'app_state', label: 'App', before: 'installed', after: 'removed' },
        { field: 'app_data', label: 'Its data', after: 'kept' },
      ],
      plan: { apply: [], undo: null },
    }))
    expect(screen.getByTestId('change-card-result').textContent).toContain(L('result_app_uninstalled', { name: 'radar' }))
    fireEvent.click(screen.getByTestId('change-card-details'))
    const shown = screen.getByTestId('change-card-result-body').textContent ?? ''
    expect(shown).toContain(L('field_app_data'))
    expect(shown).toContain(L('value_kept'))
    expect(shown).toContain(L('value_removed'))
  })
})

describe('an undone card', () => {
  it('emphasises the value that holds again and strikes the one the card wrote', () => {
    mount(card({
      kind: 'schedule.update', status: 'undone', params: { name: 'daily' },
      changes: [{ field: 'message', label: 'Message', before: 'old words', after: 'new words' }],
      plan: { apply: [], undo: null },
    }))
    fireEvent.click(screen.getByTestId('change-card-details'))
    const before = screen.getByTestId('change-card-before')
    const after = screen.getByTestId('change-card-after')
    expect(before.textContent).toBe('old words')
    expect(before.className).toContain('font-medium')
    expect(before.className).not.toContain('text-muted')
    expect(after.className).toContain('line-through')
  })

  it('leaves a row with no earlier value as a plain fact, never struck', () => {
    mount(card({
      kind: 'app.uninstall', status: 'undone', params: { name: 'radar' },
      changes: [
        { field: 'app_state', label: 'App', before: 'installed', after: 'removed' },
        { field: 'app_data', label: 'Its data', after: 'kept' },
      ],
      plan: { apply: [], undo: null },
    }))
    fireEvent.click(screen.getByTestId('change-card-details'))
    const [state, data] = screen.getAllByTestId('change-card-after')
    expect(state.className).toContain('line-through')
    expect(data.textContent).toBe(L('value_kept'))
    expect(data.className).not.toContain('line-through')
    expect(data.className).not.toContain('text-muted')
  })

  it('an applied card still emphasises what it wrote', () => {
    mount(card({
      kind: 'schedule.update', params: { name: 'daily' },
      changes: [{ field: 'message', label: 'Message', before: 'old words', after: 'new words' }],
    }))
    fireEvent.click(screen.getByTestId('change-card-details'))
    expect(screen.getByTestId('change-card-before').className).toContain('text-muted')
    expect(screen.getByTestId('change-card-after').className).toContain('font-medium')
  })
})
