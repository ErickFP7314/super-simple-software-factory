// @ts-nocheck: the engine test kit is loosely typed for fakes
import { expect, test } from 'claude-code/testing'

const PANE = {
  plugin: 'sssf-panel',
  component: 'Pane',
  requestId: 'sssf-panel',
  props: {
    title: 'SSSF',
    isFocused: true,
    bodyColumns: 60,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 40 },
    view: {},
  },
} as const

// A fake sqlite3: answers by the table the query names, and records writes.
function fakeDb(writes: string[]) {
  return (_: unknown, e: { argv: readonly string[] }) => {
    const query = String(e.argv[e.argv.length - 1])
    const isWrite = !e.argv.includes('-readonly')
    if (isWrite) {
      writes.push(query)
      return { value: { exitCode: 0, stdout: '', stderr: '' } }
    }
    let rows: unknown[] = []
    if (query.includes('from sessions s'))
      rows = [{ adw_id: 'abc12345', adw_name: 'adw_crud', request: 'make tasks', status: 'running',
                total_tokens: 5000, archived: 0, alive: 1, phases: 3, passed: 1 }]
    else if (query.includes('from phases'))
      rows = [{ seq: 1, name: 'plan', owner: 'planner', status: 'success', attempt: 1, ended_at: 'x' }]
    else if (query.includes('from agent_sessions'))
      rows = [{ agent: 'planner', model: 'opus', context_tokens: 150000, context_window: 200000 }]
    else if (query.includes('from decisions'))
      rows = [{ id: 'abc12345-d1', adw_id: 'abc12345', question: 'Commit this CRUD slice?', context: 'diff' }]
    return { value: { exitCode: 0, stdout: JSON.stringify(rows), stderr: '' } }
  }
}

test('the panel shows runs, a waiting decision, and answers it with a button', async ($, on) => {
  const writes: string[] = []
  on('command.register', () => ({ value: { command: 'sssf-panel' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('process.run', fakeDb(writes))
  on('clock.every', () => ({ value: undefined }))
  on('ui.toast', () => ({ value: undefined }))
  on('ui.status', () => ({ value: undefined }))
  on('ui.copy', () => ({ value: undefined }))

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await $.command.run({ command: 'sssf-panel' })

  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect(await ui.find({ type: 'Text', text: /SSSF/ })).toBeTruthy()
  expect(await ui.find({ type: 'Button', text: /adw_crud/ })).toBeTruthy()
  expect(await ui.find({ type: 'Button', text: /esperando tu respuesta/ })).toBeTruthy()

  await ui.press({ key: 't-d' })
  expect(await ui.find({ type: 'Text', text: /Commit this CRUD slice/ })).toBeTruthy()

  await ui.press({ key: 'ok-abc12345-d1' })
  expect(writes.some(q => q.includes("status='approved'") && q.includes("answered_by='panel'"))).toBe(true)
  await ui.unmount()
})

test('a decision id with an injection is never written', async ($, on) => {
  const writes: string[] = []
  on('command.register', () => ({ value: { command: 'sssf-panel' } }))
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('clock.every', () => ({ value: undefined }))
  on('ui.toast', () => ({ value: undefined }))
  on('ui.status', () => ({ value: undefined }))
  on('process.run', (_, e) => {
    const query = String(e.argv[e.argv.length - 1])
    if (!e.argv.includes('-readonly')) {
      writes.push(query)
      return { value: { exitCode: 0, stdout: '', stderr: '' } }
    }
    const rows = query.includes('from decisions')
      ? [{ id: "x'; drop table decisions; --", adw_id: 'a', question: 'q', context: '' }]
      : []
    return { value: { exitCode: 0, stdout: JSON.stringify(rows), stderr: '' } }
  })

  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await $.command.run({ command: 'sssf-panel' })
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 't-d' }).catch(() => undefined)
  await ui.press({ key: "ok-x'; drop table decisions; --" }).catch(() => undefined)
  expect(writes.length).toBe(0)
  await ui.unmount()
})

for (const [installed, words] of [[true, /todavía no corrió ningún ADW/], [false, /No hay fábrica en este directorio/]] as const) {
  test(`with no database, the panel says why (factory installed: ${installed})`, async ($, on) => {
    on('command.register', () => ({ value: { command: 'sssf-panel' } }))
    on('ui.open', () => ({ value: { isPlaced: true } }))
    on('session.start', (_, e) => ({ cwd: e.cwd }))
    on('clock.every', () => ({ value: undefined }))
    on('ui.toast', () => ({ value: undefined }))
    on('ui.status', () => ({ value: undefined }))
    on('process.run', (_, e) => {
      if (e.argv[0] === 'test') return { value: { exitCode: installed ? 0 : 1, stdout: '', stderr: '' } }
      return { value: { exitCode: 1, stdout: '', stderr: 'Error: unable to open database "adws/adw_data/sssf.db"' } }
    })
    await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
    await $.command.run({ command: 'sssf-panel' })
    const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
    // the first refresh runs unawaited after the command: give it a few ticks
    let found
    for (let i = 0; i < 50 && !found; i++) {
      found = await ui.find({ type: 'Text', text: words })
      if (!found) await new Promise(r => setTimeout(r, 10))
    }
    expect(found).toBeTruthy()
    await ui.unmount()
  })
}
