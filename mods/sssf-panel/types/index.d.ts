export type Run = {
  adw_id: string
  adw_name: string
  request: string
  status: string
  total_tokens: number
  archived: number
  alive: number
  phases: number
  passed: number
}
export type Phase = {
  seq: number
  name: string
  owner: string
  status: string
  attempt: number
  ended_at: string | null
}
export type Agent = {
  agent: string
  model: string
  context_tokens: number
  context_window: number
}
export type Dec = { id: string; adw_id: string; question: string; context: string }
export type Ev = { rid: number; type: string; name: string; started_at: string | null }

export type PanelData = {
  runs: Run[]
  phases: Phase[]
  agents: Agent[]
  events: Ev[]
  decisions: Dec[]
  error: string | null
  at: number
}
export type PanelView = {
  sel: string | null
  tab: 'fases' | 'contexto' | 'eventos' | 'decisiones' | 'catalogo'
  armed: 'stop' | null
}

declare module 'claude-code' {
  interface PluginState {
    'sssf-panel': { data: Shaped<PanelData>; view: Shaped<PanelView> }
  }
}
