import { describe, it, expect, afterEach } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import React from 'react'
import { i18next } from '../i18n/all'
import type { Card } from '../api/cards'
import { APP_GRANT_FIELD, APP_INSTALL_GRANT_FIELD, APP_TOOL_FIELD, AppToolsBody } from './AppToolsBody'
import { cardChanges, specFor } from './cardRegistry'

function card(changes: Card['changes'], kind = 'app.install'): Card {
  return { id: 'cc_1', kind, params: { name: 'notes' }, changes, status: 'pending' } as unknown as Card
}

const ROWS: Card['changes'] = [
  { label: 'App', after: 'notes' },
  { field: APP_TOOL_FIELD, label: 'notes_search', after: 'Search your notes.' },
  { field: APP_TOOL_FIELD, label: 'notes_add', after: '' },
  { field: APP_INSTALL_GRANT_FIELD, label: 'api', after: '/api/status' },
  { field: APP_GRANT_FIELD, label: 'network', after: 'api.example.invalid' },
]

describe('AppToolsBody', () => {
  afterEach(async () => { await i18next.changeLanguage('en') })

  it('lists every agent tool the press approves, by name and description', () => {
    render(<AppToolsBody card={card(ROWS)} disabled={false} />)
    const tools = screen.getByTestId('app-card-tool-list')
    expect(within(tools).getAllByRole('listitem').map(li => li.textContent)).toEqual([
      'notes_searchSearch your notes.',
      'notes_add',
    ])
    expect(screen.getByTestId('app-card-tools').textContent).toContain('Tools for your agents')
  })

  it('lists the other grants under the app page heading', () => {
    render(<AppToolsBody card={card(ROWS)} disabled={false} />)
    expect(screen.getByTestId('app-card-grants').textContent).toContain("Approve on the app's page")
    expect(within(screen.getByTestId('app-card-grant-list')).getByRole('listitem').textContent)
      .toBe('networkapi.example.invalid')
  })

  it('lists the grants the install approves apart, under their own heading', () => {
    render(<AppToolsBody card={card(ROWS)} disabled={false} />)
    expect(screen.getByTestId('app-card-install-grants').textContent).toContain('Installing also allows')
    expect(within(screen.getByTestId('app-card-install-grant-list')).getByRole('listitem').textContent)
      .toBe('api/api/status')
  })

  it('draws nothing for a card with no tool or grant rows', () => {
    const { container } = render(<AppToolsBody card={card([{ label: 'App', after: 'notes' }], 'app.enable')} disabled={false} />)
    expect(container.textContent).toBe('')
  })

  it('draws the tools of every app card kind whose press approves them', () => {
    // The shared change list leaves the tool rows out, so each of these kinds draws them.
    for (const kind of ['app.install', 'app.update', 'app.enable']) {
      expect(specFor(kind)?.Body).toBe(AppToolsBody)
    }
  })

  it('leaves the tool and grant rows out of the shared change list', () => {
    expect(cardChanges(card(ROWS))).toEqual([{ label: 'App', after: 'notes' }])
  })

  it('renders publisher text as text, never as markup', () => {
    const rows = [{ field: APP_TOOL_FIELD, label: 'x', after: '<img src=x onerror=alert(1)>' }]
    const { container } = render(<AppToolsBody card={card(rows)} disabled={false} />)
    expect(container.querySelector('img')).toBeNull()
    expect(container.textContent).toContain('<img src=x onerror=alert(1)>')
  })
})
