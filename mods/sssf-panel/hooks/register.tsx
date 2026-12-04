import { atom, read, update } from 'claude-code'
import type { Register } from 'claude-code'

import type { PanelData, PanelView } from '../types'

// Panel de SSSF. Solo lee adws/adw_data/sssf.db del directorio de trabajo.
// Escribe únicamente cuando pulsas «Revisado» (sessions.archived) y mata
// procesos únicamente cuando confirmas «Detener» con una segunda pulsación.
// No lanza workflows: eso sigue siendo /sssf-sdlc o la UI web.

const PANE = 'sssf-panel'
const DB = 'adws/adw_data/sssf.db'
const UI_CMD = 'uv run .claude/skills/sssf/apps/factory-ui/server.py'
const ID = /^[A-Za-z0-9_.-]{1,80}$/

const EMPTY: PanelData = { runs: [], phases: [], agents: [], events: [], decisions: [], error: null, at: 0 }
const data = atom({ plugin: 'sssf-panel', key: 'data' } as const, EMPTY, {
  shape: 'data-2',
})
const view = atom(
  { plugin: 'sssf-panel', key: 'view' } as const,
  { sel: null, tab: 'fases', armed: null } as PanelView,
  { shape: 'view-2' },
)

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type Dollar = any
let timer: { cancel: () => void } | undefined

async function sql($: Dollar, query: string, isWrite = false) {
  const argv = ['sqlite3', ...(isWrite ? [] : ['-readonly']), '-json', DB, query]
  const r = await $.process.run(argv, { timeoutMs: 8000 })
  if (r.exitCode !== 0) {
    throw new Error(r.stderr.trim().slice(0, 140) || 'sqlite3 falló')
  }
  return r.stdout.trim() ? JSON.parse(r.stdout) : []
}

async function refresh($: Dollar) {
  try {
    const runs = await sql(
      $,
      `select adw_id, adw_name, request, status, coalesce(total_tokens,0) total_tokens,
        coalesce(archived,0) archived,
        (select count(*) from processes p where p.adw_id=s.adw_id and p.ended_at is null) alive,
        (select count(*) from phases f where f.adw_id=s.adw_id) phases,
        (select count(*) from phases f where f.adw_id=s.adw_id and f.status in ('pass','success')) passed
       from sessions s order by started_at desc limit 8`,
    )
    const ui = await read($, view)
    const sel =
      ui.sel && runs.some((r: { adw_id: string }) => r.adw_id === ui.sel)
        ? ui.sel
        : (runs[0]?.adw_id ?? null)
    let phases = [],
      agents = [],
      events = []
    if (sel && ID.test(sel)) {
      phases = await sql(
        $,
        `select seq,name,owner,status,attempt,ended_at from phases where adw_id='${sel}' order by seq`,
      )
      agents = await sql(
        $,
        `select agent,model,coalesce(context_tokens,0) context_tokens,coalesce(context_window,0) context_window
         from agent_sessions where adw_id='${sel}'`,
      )
      events = await sql(
        $,
        `select rowid rid,type,name,started_at from events where adw_id='${sel}' order by rowid desc limit 14`,
      )
    }
    let decisions = []
    try {
      decisions = await sql(
        $,
        `select id, adw_id, question, substr(coalesce(context,''),1,400) context from decisions where status='pending' order by created_at`,
      )
    } catch {
      decisions = [] // an older database without the decisions table
    }
    const prev = await read($, data)
    for (const dcs of decisions as { id: string; question: string }[]) {
      if (!prev.decisions.some(p => p.id === dcs.id)) {
        void $.ui.toast(`SSSF espera tu decisión: ${dcs.question}`)
      }
    }
    for (const r of runs) {
      const was = prev.runs.find(p => p.adw_id === r.adw_id)
      if (was && was.alive && !r.alive) {
        void $.ui.toast(`SSSF: ${r.adw_name} terminó (${r.status}). Míralo en el panel.`)
      }
    }
    await update($, data, () => ({ runs, phases, agents, events, decisions, error: null, at: Date.now() }))
    if (sel !== ui.sel) await update($, view, v => ({ ...v, sel }))
    const live = runs.filter((r: { alive: number }) => r.alive).length
    const todo = runs.filter((r: { alive: number; archived: number }) => !r.alive && !r.archived).length
    const waiting = decisions.length
    void $.ui.status(
      waiting ? `SSSF ⏸ ${waiting} decisión(es) esperando` : live ? `SSSF ▶ ${live} en curso` : `SSSF · ${todo} por revisar`,
    )
  } catch (err) {
    let msg = err instanceof Error ? err.message : String(err)
    if (msg.includes('unable to open') || msg.includes('no such')) {
      // No database yet: tell an installed factory with no runs apart from no factory at all.
      const cfg = await $.process.run(['test', '-d', 'adws/adw_sssf_config'], { timeoutMs: 3000 })
      msg = cfg.exitCode === 0 ? 'NO_RUNS_YET' : 'NO_FACTORY'
    }
    await update($, data, d => ({ ...d, error: msg }))
  }
}

function start($: Dollar) {
  if (!timer) timer = $.clock.every(2500, () => void refresh($))
  void refresh($)
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'sssf-panel',
      description: 'Abre el panel de observabilidad de SSSF (runs, fases, contexto)',
    })
    await $.command.register({
      name: 'sssf-panel-off',
      description: 'Cierra el panel de SSSF y detiene su sondeo',
    })
    return next(e)
  })

  on('command.run', { command: 'sssf-panel' }, async $ => {
    await $.ui.open({ id: PANE, title: 'SSSF', focus: true })
    start($)
    return {
      text: 'Panel SSSF abierto. Teclas con el panel enfocado: 1-8 elige run, f/c/e/d/k pestañas, y/n aprobar o rechazar la decisión, r revisado, x detener, u refrescar, w copiar comando de la UI web.',
    }
  })

  on('command.run', { command: 'sssf-panel-off' }, async $ => {
    timer?.cancel()
    timer = undefined
    await $.ui.close({ id: PANE })
    void $.ui.status(undefined)
    return { text: 'Panel SSSF cerrado y sondeo detenido.' }
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Text, Button } = $.ui.resolve(e)
    const d = await read($, data)
    const v = await read($, view)
    const run = d.runs.find(r => r.adw_id === v.sel)
    const rows = Math.max(4, (e.viewport?.rows ?? 30) - 18)
    const live = !!run?.alive

    const pick = (id: string) => async () => {
      await update($, view, x => ({ ...x, sel: id, armed: null }))
      await refresh($)
    }
    const tab = (id: PanelView['tab']) => async () => {
      await update($, view, x => ({ ...x, tab: id, armed: null }))
    }
    const mark = async () => {
      if (!run || !ID.test(run.adw_id)) return
      await sql($, `update sessions set archived=1 where adw_id='${run.adw_id}'`, true)
      void $.ui.toast('Marcado como revisado')
      await refresh($)
    }
    const stop = async () => {
      if (!run || !live || !ID.test(run.adw_id)) return
      if (v.armed !== 'stop') {
        await update($, view, x => ({ ...x, armed: 'stop' as const }))
        void $.ui.toast('Pulsa «Detener» otra vez para confirmar (SIGTERM a los procesos de este run)')
        return
      }
      const procs = await sql(
        $,
        `select pid from processes where adw_id='${run.adw_id}' and ended_at is null order by (kind='adw')`,
      )
      let n = 0
      for (const p of procs as { pid: number }[]) {
        const ps = await $.process.run(['ps', '-p', String(p.pid), '-o', 'args='])
        if (ps.exitCode === 0 && /adw_|claude/.test(ps.stdout)) {
          await $.process.run(['kill', '-TERM', String(p.pid)])
          n++
        }
      }
      await update($, view, x => ({ ...x, armed: null }))
      void $.ui.toast(n ? `SIGTERM enviado a ${n} proceso(s)` : 'No había procesos vivos de este run')
    }

    const answer = (id: string, status: 'approved' | 'rejected') => async () => {
      if (!ID.test(id)) return
      await sql(
        $,
        `update decisions set status='${status}', answer='${status}', answered_by='panel', answered_at=datetime('now') where id='${id}' and status='pending'`,
        true,
      )
      void $.ui.toast(status === 'approved' ? 'Aprobado' : 'Rechazado')
      await refresh($)
    }

    const bar = (t: number, w: number) => {
      if (!w) return `${Math.round(t / 1000)}k tokens · ventana desconocida`
      const pct = Math.min(100, Math.round((t / w) * 100))
      const full = Math.round(pct / 5)
      return `${'█'.repeat(full)}${'░'.repeat(20 - full)} ${pct}% (${Math.round(t / 1000)}k/${Math.round(w / 1000)}k)`
    }
    const colorOf = (t: number, w: number) => {
      const pct = w ? (t / w) * 100 : 0
      return pct >= 90 ? 'red' : pct >= 70 ? 'yellow' : 'green'
    }

    return (
      <Box flexDirection="column">
        <Text bold>SSSF · fábrica</Text>
        {d.error === 'NO_RUNS_YET' && (
          <Box flexDirection="column">
            <Text color="yellow">La fábrica está instalada, pero todavía no corrió ningún ADW.</Text>
            <Text dimColor>adws/adw_data/sssf.db se crea con el primer run. Por ejemplo:</Text>
            <Text>uv run adws/adw_scout.py "Lista los directorios de primer nivel. No cambies nada." --config adws/adw_sssf_config/sssf.claude.config.yaml</Text>
            <Text dimColor>El panel lo detecta solo en 2,5 s.</Text>
          </Box>
        )}
        {d.error === 'NO_FACTORY' && (
          <Text color="red">
            No hay fábrica en este directorio (falta adws/). Abre Claude en la raíz del repo o ejecuta /sssf-install.
          </Text>
        )}
        {d.error && d.error !== 'NO_RUNS_YET' && d.error !== 'NO_FACTORY' && <Text color="red">{d.error}</Text>}
        {!d.error && d.runs.length === 0 && <Text dimColor>Sin runs todavía.</Text>}

        {d.decisions.length > 0 && (
          <Button key="banner" variant="primary" onPress={tab('decisiones')}>
            {`⏸ ${d.decisions.length} decisión(es) esperando tu respuesta`}
          </Button>
        )}
        <Text dimColor>Runs (clic o 1-8)</Text>
        {d.runs.map((r, i) => (
          <Button key={r.adw_id} hotkey={String(i + 1)} onPress={pick(r.adw_id)}>
            {r.adw_id === v.sel ? '▶ ' : '  '}
            {r.alive ? '● ' : r.archived ? '✓ ' : '○ '}
            {r.adw_name} <Text dimColor>{r.adw_id.slice(0, 8)} {r.alive ? 'en curso' : r.status}</Text>
          </Button>
        ))}

        {!run && d.runs.length === 0 && d.decisions.length > 0 && (
          <Box flexDirection="column">
            {d.decisions.map(x => (
              <Text>{x.question}</Text>
            ))}
          </Box>
        )}
        {(run || d.decisions.length > 0) && (
          <Box flexDirection="column">
            <Text> </Text>
            {run && <Text bold>{run.request.slice(0, 90)}</Text>}
            {run && (
              <Text dimColor>
                {run.passed}/{run.phases} fases · {Math.round(run.total_tokens / 1000)}k tokens
              </Text>
            )}
            <Box>
              <Button key="t-f" hotkey="f" variant={v.tab === 'fases' ? 'primary' : 'secondary'} onPress={tab('fases')}>Fases</Button>
              <Button key="t-c" hotkey="c" variant={v.tab === 'contexto' ? 'primary' : 'secondary'} onPress={tab('contexto')}>Contexto</Button>
              <Button key="t-e" hotkey="e" variant={v.tab === 'eventos' ? 'primary' : 'secondary'} onPress={tab('eventos')}>Eventos</Button>
              <Button key="t-d" hotkey="d" variant={v.tab === 'decisiones' ? 'primary' : 'secondary'} onPress={tab('decisiones')}>{`Decisiones (${d.decisions.length})`}</Button>
              <Button key="t-k" hotkey="k" variant={v.tab === 'catalogo' ? 'primary' : 'secondary'} onPress={tab('catalogo')}>Catálogo</Button>
            </Box>

            {v.tab === 'fases' &&
              d.phases.map(p => {
                const running = p.status === 'running' || (live && p.status === 'fail' && !p.ended_at)
                const ok = p.status === 'pass' || p.status === 'success'
                const icon = running ? '◌' : ok ? '✓' : '✗'
                return (
                  <Text color={running ? 'yellow' : ok ? 'green' : 'red'}>
                    {icon} {p.seq}. {p.name} <Text dimColor>({p.owner}{p.attempt > 1 ? ` x${p.attempt}` : ''})</Text>
                  </Text>
                )
              })}

            {v.tab === 'contexto' &&
              (d.agents.length === 0 ? (
                <Text dimColor>Aún no hay agentes con contexto en este run.</Text>
              ) : (
                d.agents.map(a => (
                  <Box flexDirection="column">
                    <Text bold>{a.agent} <Text dimColor>{a.model}</Text></Text>
                    <Text color={colorOf(a.context_tokens, a.context_window)}>
                      {bar(a.context_tokens, a.context_window)}
                    </Text>
                  </Box>
                ))
              ))}

            {v.tab === 'eventos' &&
              d.events.slice(0, rows).map(ev => (
                <Text color={ev.type.includes('fail') || ev.type === 'error' ? 'red' : undefined}>
                  {(ev.started_at ?? '').slice(11, 19)} {ev.type} <Text dimColor>{ev.name.slice(0, 60)}</Text>
                </Text>
              ))}

            {v.tab === 'decisiones' &&
              (d.decisions.length === 0 ? (
                <Text dimColor>Nada esperando. Las cadenas con aprobación (crud, rag, hotfix, owner) preguntarán aquí.</Text>
              ) : (
                d.decisions.map(x => (
                  <Box flexDirection="column">
                    <Text bold>{x.question}</Text>
                    <Text dimColor>{x.context.slice(0, 220)}</Text>
                    <Box>
                      <Button key={`ok-${x.id}`} hotkey="y" variant="primary" onPress={answer(x.id, 'approved')}>Aprobar</Button>
                      <Button key={`no-${x.id}`} hotkey="n" onPress={answer(x.id, 'rejected')}>Rechazar</Button>
                    </Box>
                  </Box>
                ))
              ))}

            {v.tab === 'catalogo' && (
              <Box flexDirection="column">
                <Text bold>Fábricas especializadas</Text>
                <Text>crud: uv run adws/adw_crud.py "entidades y campos"</Text>
                <Text dimColor>  plan con manifiesto, cinco operaciones, tests, aprobación</Text>
                <Text>hotfix: uv run adws/adw_hotfix.py "el bug"</Text>
                <Text dimColor>  test que falla antes y pasa después, sin editar el test</Text>
                <Text>rag: uv run adws/adw_rag.py "qué indexar" --min-hit 0.7</Text>
                <Text dimColor>  mide hit@k con un conjunto de preguntas</Text>
                <Text bold>Dueño de la fábrica</Text>
                <Text>uv run adws/adw_owner_review.py "foco opcional"</Text>
                <Text dimColor>  propone un parche a los prompts; tú aprobaste, el código lo aplica</Text>
                <Text bold>Instalar lo que falta</Text>
                <Text dimColor>install.py --with crud,rag,hotfix  ·  metafactory.py upgrade .</Text>
              </Box>
            )}

            <Text> </Text>
            <Box>
              {run && <Button key="a-r" hotkey="r" variant="primary" onPress={mark}>Revisado</Button>}
              {run && <Button key="a-x" hotkey="x" onPress={stop}>{v.armed === 'stop' ? '¿Seguro? Detener' : 'Detener'}</Button>}
              <Button key="a-u" hotkey="u" onPress={() => refresh($)}>Refrescar</Button>
              <Button key="a-w" hotkey="w" onPress={press => $.ui.copy({ text: UI_CMD, surface: press.surface })}>Copiar cmd UI web</Button>
            </Box>
          </Box>
        )}
        <Text dimColor>Solo lectura salvo «Revisado», «Detener» y responder decisiones. /sssf-panel-off lo cierra.</Text>
      </Box>
    )
  })
}
