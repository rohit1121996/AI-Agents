import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'

type ActionType = 'form.submit' | 'approval.request' | 'approval.decision' | 'ack.request' | 'ack.record'
type Draft = {
  id: string
  parent_draft_id?: string | null
  action_type: ActionType
  instruction: string
  title: string
  summary: string
  fields: { key: string; label: string; value: string; source?: 'user' | 'user_edit' | 'model_suggestion' }[]
  missing_fields: string[]
  status: 'needs_input' | 'ready_for_review'
  created_at: string
  root_draft_id?: string | null
  version?: number
  generation_method?: 'rules' | 'local_llm'
  evidence?: { source_id: string; chunk_id?: string; section?: string; title: string; version: number; excerpt: string; retrieval?: string[] }[]
}
type SourceDocument = { id: string; title: string; content: string; version: number; created_at: string }
type Evidence = { source_id: string; chunk_id?: string; section?: string; title: string; version: number; excerpt: string; retrieval?: string[] }
type SourceGraph = { source_id: string; title: string; nodes: { id: string; label: string; kind: string }[]; edges: { from: string; to: string; relation: string; chunk_id: string }[] }
type IndexStats = { chunks: number; embedded_chunks: number }
type Preference = { id: string; text: string; created_at: string }
type Message = { id: number; role: 'user' | 'assistant'; text: string; actionType?: ActionType; draft?: Draft; preview?: boolean }
type Connection = 'checking' | 'ready' | 'runtime_offline' | 'model_missing' | 'offline'

const actionTypes: { value: ActionType; label: string; short: string }[] = [
  { value: 'form.submit', label: 'Form', short: 'Form' },
  { value: 'approval.request', label: 'Approval request', short: 'Request approval' },
  { value: 'approval.decision', label: 'Approval decision', short: 'Review approval' },
  { value: 'ack.request', label: 'Acknowledgement request', short: 'Request ack' },
  { value: 'ack.record', label: 'Acknowledgement response', short: 'Record ack' },
]

const examples: { title: string; description: string; prompt: string; actionType: ActionType }[] = [
  { title: 'Prepare a form', description: 'Turn a request into fields to review.', prompt: 'Prepare a leave request for 4–6 January for a family event.', actionType: 'form.submit' },
  { title: 'Request approval', description: 'Summarize the request and its reason.', prompt: 'Prepare an approval request for a new laptop for the design team.', actionType: 'approval.request' },
  { title: 'Request an acknowledgement', description: 'Identify what someone needs to acknowledge.', prompt: 'Prepare an acknowledgement request for the updated remote work policy.', actionType: 'ack.request' },
]

const sampleDraft: Draft = {
  id: 'sample-preview',
  action_type: 'form.submit',
  instruction: examples[0].prompt,
  title: 'Leave request',
  summary: 'A draft leave request for a family event. Check the dates and add any required details before using it.',
  fields: [
    { key: 'start_date', label: 'Start date', value: '4 January' },
    { key: 'end_date', label: 'End date', value: '6 January' },
    { key: 'reason', label: 'Reason', value: 'Family event' },
  ],
  missing_fields: ['Year of the leave dates', 'Employee or request ID'],
  status: 'needs_input',
  created_at: new Date().toISOString(),
}

function actionLabel(value: ActionType) {
  return actionTypes.find(type => type.value === value)?.label ?? value
}

function visibleMissing(draft: Draft) {
  const tokens = (value: string) => new Set((value.toLowerCase().match(/[a-z0-9]+/g) ?? []).filter(word => !['of', 'for', 'the', 'a', 'an'].includes(word)))
  const filled = draft.fields.filter(field => field.value.trim())
  const names = filled.flatMap(field => [tokens(field.key), tokens(field.label)])
  const dateFields = filled.filter(field => tokens(`${field.key} ${field.label}`).has('date'))
  const datesHaveYear = dateFields.length > 0 && dateFields.every(field => /\b\d{4}\b/.test(field.value))
  const hasYear = filled.some(field => (tokens(field.key).size === 1 && tokens(field.key).has('year')) || (tokens(field.label).size === 1 && tokens(field.label).has('year')))
  return draft.missing_fields.filter(item => {
    const words = tokens(item)
    const genericYear = words.has('year') && [...words].every(word => ['year', 'leave', 'date', 'dates'].includes(word))
    return !names.some(name => name.size > 0 && name.size === words.size && [...name].every(word => words.has(word))) && !(genericYear && (hasYear || datesHaveYear))
  })
}

function draftResponse(draft: Draft) {
  const verb = draft.parent_draft_id ? 'updated' : 'prepared'
  return visibleMissing(draft).length
    ? `I ${verb} the draft. A few details still need your input.`
    : `I ${verb} a draft for you to review. Check each suggested value before using it.`
}

function DraftCard({ draft, preview = false, onSave }: { draft: Draft; preview?: boolean; onSave?: (draft: Draft, values: Record<string, string>) => Promise<void> }) {
  const missing = visibleMissing(draft)
  const needsInput = missing.length > 0
  const [editing, setEditing] = useState(false)
  const [values, setValues] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState(false)
  const [editError, setEditError] = useState('')
  const [history, setHistory] = useState<Draft[] | null>(null)

  async function saveFields(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!onSave || saving) return
    setSaving(true)
    setEditError('')
    try {
      await onSave(draft, values)
      setEditing(false)
    } catch (cause) {
      setEditError(cause instanceof Error ? cause.message : 'Could not save changes')
    } finally {
      setSaving(false)
    }
  }

  async function showHistory() {
    if (history) { setHistory(null); return }
    try {
      const response = await fetch(`http://127.0.0.1:8000/drafts/${draft.id}/versions`)
      if (!response.ok) throw new Error('Could not load history')
      setHistory(await response.json() as Draft[])
    } catch (cause) {
      setEditError(cause instanceof Error ? cause.message : 'Could not load history')
    }
  }
  return (
    <article className="draft-card" aria-label="Prepared action draft">
      <div className="draft-card-top">
        <div className="draft-icon" aria-hidden="true">▤</div>
        <div>
          <p className="kicker">{preview ? 'Example preview' : `${actionLabel(draft.action_type)} · Version ${draft.version ?? 1} · ${draft.generation_method === 'rules' ? 'Exact extraction' : 'Local model'}`}</p>
          <h3>{draft.title}</h3>
        </div>
        <span className={`status-pill ${needsInput ? 'needs-input' : ''}`}>
          {needsInput ? 'Needs input' : 'Ready to review'}
        </span>
      </div>
      <p className="draft-summary">{draft.summary}</p>
      {draft.fields.length > 0 && <div className="draft-section">
        <h4>Suggested fields <span>{draft.fields.length}</span></h4>
        <dl className="field-list">
          {draft.fields.map(field => <div className="field-row" key={field.key}>
            <dt>{field.label}</dt>
            <dd>{field.value || <span className="empty-value">Not provided</span>}<small className="field-source">{field.source === 'user_edit' ? 'Your edit' : field.source === 'user' ? 'Your request' : 'Model suggestion'}</small></dd>
          </div>)}
        </dl>
      </div>}
      {onSave && <div className="review-actions">
        <button type="button" onClick={() => { setValues(Object.fromEntries(draft.fields.map(field => [field.key, field.value]))); setEditing(!editing); setEditError('') }}>{editing ? 'Cancel editing' : 'Edit fields'}</button>
        <button type="button" onClick={showHistory}>{history ? 'Hide history' : 'Version history'}</button>
      </div>}
      {editing && onSave && <form className="edit-fields" onSubmit={saveFields}>
        <p>Review and change the suggested values. Saving creates a new version.</p>
        {draft.fields.map(field => <label key={field.key}>{field.label}<input value={values[field.key] ?? field.value} maxLength={2000} onChange={event => setValues(current => ({ ...current, [field.key]: event.target.value }))} /></label>)}
        <button type="submit" disabled={saving}>{saving ? 'Saving…' : 'Save new version'}</button>
      </form>}
      {history && <div className="version-history"><h4>Version history</h4><ol>{history.map(item => <li key={item.id}>Version {item.version ?? 1} · {new Date(item.created_at).toLocaleString()} · {item.status === 'needs_input' ? 'Needs input' : 'Ready to review'}</li>)}</ol></div>}
      {draft.evidence && draft.evidence.length > 0 && <div className="evidence-list"><h4>Reference excerpts</h4><p>From your local source library. Check the current document before relying on a policy.</p>{draft.evidence.map(item => <blockquote key={item.chunk_id ?? item.source_id}><strong>{item.title} · {item.section ?? 'Document'} · v{item.version}</strong><span>{item.excerpt}</span><small>Found by {(item.retrieval ?? ['keyword']).join(', ')}</small></blockquote>)}</div>}
      {editError && <p className="edit-error" role="alert">{editError}</p>}
      {needsInput && <div className="missing-box">
        <div className="missing-icon" aria-hidden="true">!</div>
        <div><h4>Still needed</h4><ul>{missing.map(item => <li key={item}>{item}</li>)}</ul></div>
      </div>}
      <div className="draft-footer"><span>Suggested values need your review</span><span>No action taken</span></div>
    </article>
  )
}

export default function App() {
  const [actionType, setActionType] = useState<ActionType>('form.submit')
  const [instruction, setInstruction] = useState('')
  const [messages, setMessages] = useState<Message[]>([])
  const [lastDraft, setLastDraft] = useState<Draft | null>(null)
  const [pending, setPending] = useState<{ text: string; actionType: ActionType } | null>(null)
  const [error, setError] = useState('')
  const [connection, setConnection] = useState<Connection>('checking')
  const [loading, setLoading] = useState(false)
  const [sourcesOpen, setSourcesOpen] = useState(false)
  const [sources, setSources] = useState<SourceDocument[]>([])
  const [sourceTitle, setSourceTitle] = useState('')
  const [sourceContent, setSourceContent] = useState('')
  const [sourceError, setSourceError] = useState('')
  const [sourceBusy, setSourceBusy] = useState(false)
  const [embeddingReady, setEmbeddingReady] = useState(false)
  const [indexStats, setIndexStats] = useState<Record<string, IndexStats>>({})
  const [searchQuery, setSearchQuery] = useState('')
  const [searchResults, setSearchResults] = useState<Evidence[] | null>(null)
  const [searchBusy, setSearchBusy] = useState(false)
  const [openGraph, setOpenGraph] = useState<string | null>(null)
  const [graph, setGraph] = useState<SourceGraph | null>(null)
  const [reindexBusy, setReindexBusy] = useState<string | null>(null)
  const [preferences, setPreferences] = useState<Preference[]>([])
  const [preferenceText, setPreferenceText] = useState('')
  const [usePreferences, setUsePreferences] = useState(false)
  const inputRef = useRef<HTMLTextAreaElement>(null)
  const endRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const controller = new AbortController()
    function checkStatus() {
      fetch('http://127.0.0.1:8000/status', { signal: controller.signal })
        .then(response => response.ok ? response.json() : Promise.reject())
        .then(data => { setConnection(data.llm_ready ? 'ready' : data.runtime_ready ? 'model_missing' : 'runtime_offline'); setEmbeddingReady(Boolean(data.embedding_ready)) })
        .catch(() => { if (!controller.signal.aborted) setConnection('offline') })
    }
    checkStatus()
    const timer = window.setInterval(checkStatus, 5000)
    return () => { window.clearInterval(timer); controller.abort() }
  }, [])

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }) }, [messages, pending])

  useEffect(() => {
    const rootId = window.localStorage.getItem('actions-preparer-current-draft')
    if (!rootId) return
    let active = true
    fetch(`http://127.0.0.1:8000/drafts/${rootId}/versions`)
      .then(response => response.ok ? response.json() : Promise.reject())
      .then((versions: Draft[]) => {
        if (!active || window.localStorage.getItem('actions-preparer-current-draft') !== rootId || versions.length === 0) return
        const latest = versions[versions.length - 1]
        setLastDraft(latest)
        setActionType(latest.action_type)
        setMessages(versions.flatMap((draft, index) => [
          { id: index * 2 + 1, role: 'user' as const, text: draft.instruction, actionType: draft.action_type },
          { id: index * 2 + 2, role: 'assistant' as const, text: draftResponse(draft), draft },
        ]))
      })
      .catch(() => {})
    return () => { active = false }
  }, [])

  useEffect(() => {
    fetch('http://127.0.0.1:8000/preferences')
      .then(response => response.ok ? response.json() : [])
      .then(data => setPreferences(data as Preference[]))
      .catch(() => {})
  }, [])

  function chooseExample(example: typeof examples[number]) {
    setActionType(example.actionType)
    setInstruction(example.prompt)
    inputRef.current?.focus()
  }

  function newDraft() {
    window.localStorage.removeItem('actions-preparer-current-draft')
    setSourcesOpen(false)
    setMessages([])
    setLastDraft(null)
    setInstruction('')
    setActionType('form.submit')
    setError('')
    inputRef.current?.focus()
  }

  async function openSources() {
    setSourcesOpen(true)
    setSourceError('')
    setSearchResults(null)
    try {
      const [sourceResponse, preferenceResponse] = await Promise.all([
        fetch('http://127.0.0.1:8000/sources'), fetch('http://127.0.0.1:8000/preferences'),
      ])
      if (!sourceResponse.ok || !preferenceResponse.ok) throw new Error('Could not load local sources and preferences')
      const listed = await sourceResponse.json() as SourceDocument[]
      setSources(listed)
      setPreferences(await preferenceResponse.json() as Preference[])
      const stats = await Promise.all(listed.map(async source => {
        const response = await fetch(`http://127.0.0.1:8000/sources/${source.id}/index`)
        return [source.id, response.ok ? await response.json() as IndexStats : { chunks: 0, embedded_chunks: 0 }] as const
      }))
      setIndexStats(Object.fromEntries(stats))
    } catch (cause) {
      setSourceError(cause instanceof Error ? cause.message : 'Could not load local sources')
    }
  }

  async function addSource(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!sourceTitle.trim() || !sourceContent.trim() || sourceBusy) return
    setSourceBusy(true)
    setSourceError('')
    try {
      const response = await fetch('http://127.0.0.1:8000/sources', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: sourceTitle.trim(), content: sourceContent.trim() }),
      })
      if (!response.ok) throw new Error('Could not add source')
      const source = await response.json() as SourceDocument
      await showAddedSource(source)
      setSourceTitle('')
      setSourceContent('')
    } catch (cause) {
      setSourceError(cause instanceof Error ? cause.message : 'Could not add source')
    } finally {
      setSourceBusy(false)
    }
  }

  async function showAddedSource(source: SourceDocument) {
    setSources(current => [source, ...current])
    setSearchResults(null)
    const response = await fetch(`http://127.0.0.1:8000/sources/${source.id}/index`)
    if (response.ok) {
      const stats = await response.json() as IndexStats
      setIndexStats(current => ({ ...current, [source.id]: stats }))
    }
  }

  async function removeSource(id: string) {
    setSourceError('')
    try {
      const response = await fetch(`http://127.0.0.1:8000/sources/${id}`, { method: 'DELETE' })
      if (!response.ok) throw new Error('Could not remove source')
      setSources(current => current.filter(source => source.id !== id))
      setSearchResults(null)
      setIndexStats(current => { const next = { ...current }; delete next[id]; return next })
      if (openGraph === id) { setOpenGraph(null); setGraph(null) }
    } catch (cause) {
      setSourceError(cause instanceof Error ? cause.message : 'Could not remove source')
    }
  }

  async function uploadSourceFile(file?: File) {
    if (!file || sourceBusy) return
    if (!/\.(txt|md|csv|json|pdf|docx)$/i.test(file.name)) { setSourceError('Choose a text, Markdown, CSV, JSON, PDF, or Word file'); return }
    if (file.size > 4_000_000) { setSourceError('File must be 4 MB or smaller'); return }
    setSourceBusy(true)
    setSourceError('')
    try {
      const response = await fetch(`http://127.0.0.1:8000/sources/upload?filename=${encodeURIComponent(file.name)}`, {
        method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file,
      })
      const data = await response.json()
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Could not upload source')
      await showAddedSource(data as SourceDocument)
    } catch (cause) {
      setSourceError(cause instanceof Error ? cause.message : 'Could not upload source')
    } finally {
      setSourceBusy(false)
    }
  }

  async function searchKnowledge(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (searchQuery.trim().length < 2) return
    setSearchBusy(true)
    setSourceError('')
    try {
      const response = await fetch(`http://127.0.0.1:8000/search?q=${encodeURIComponent(searchQuery.trim())}`)
      if (!response.ok) throw new Error('Search failed')
      setSearchResults(await response.json() as Evidence[])
    } catch (cause) {
      setSourceError(cause instanceof Error ? cause.message : 'Search failed')
    } finally {
      setSearchBusy(false)
    }
  }

  async function inspectGraph(id: string) {
    if (openGraph === id) { setOpenGraph(null); setGraph(null); return }
    setSourceError('')
    try {
      const response = await fetch(`http://127.0.0.1:8000/sources/${id}/graph`)
      if (!response.ok) throw new Error('Could not load the knowledge graph')
      setGraph(await response.json() as SourceGraph)
      setOpenGraph(id)
    } catch (cause) {
      setSourceError(cause instanceof Error ? cause.message : 'Could not load the knowledge graph')
    }
  }

  async function reindexKnowledge(id: string) {
    if (reindexBusy) return
    setReindexBusy(id)
    setSourceError('')
    try {
      const response = await fetch(`http://127.0.0.1:8000/sources/${id}/reindex`, { method: 'POST' })
      if (!response.ok) throw new Error('Could not reindex source')
      const stats = await response.json() as IndexStats
      setIndexStats(current => ({ ...current, [id]: stats }))
      setSearchResults(null)
      if (openGraph === id) { setOpenGraph(null); setGraph(null) }
    } catch (cause) {
      setSourceError(cause instanceof Error ? cause.message : 'Could not reindex source')
    } finally {
      setReindexBusy(null)
    }
  }

  async function addPreference(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!preferenceText.trim()) return
    setSourceError('')
    try {
      const response = await fetch('http://127.0.0.1:8000/preferences', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: preferenceText.trim() }),
      })
      const data = await response.json()
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Could not add preference')
      setPreferences(current => [...current, data as Preference])
      setPreferenceText('')
    } catch (cause) {
      setSourceError(cause instanceof Error ? cause.message : 'Could not add preference')
    }
  }

  async function removePreference(id: string) {
    setSourceError('')
    try {
      const response = await fetch(`http://127.0.0.1:8000/preferences/${id}`, { method: 'DELETE' })
      if (!response.ok) throw new Error('Could not remove preference')
      setPreferences(current => current.filter(item => item.id !== id))
    } catch (cause) {
      setSourceError(cause instanceof Error ? cause.message : 'Could not remove preference')
    }
  }

  function previewExample() {
    setLastDraft(null)
    setMessages([
      { id: Date.now(), role: 'user', text: examples[0].prompt, actionType: 'form.submit' },
      { id: Date.now() + 1, role: 'assistant', text: 'Here is an example of how a prepared draft will appear. This sample did not use the model.', draft: sampleDraft, preview: true },
    ])
    setError('')
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const text = instruction.trim()
    if (loading || !text || connection === 'offline' || connection === 'checking') return
    const parentDraft = lastDraft?.action_type === actionType ? lastDraft : null
    setLoading(true)
    setPending({ text, actionType })
    setError('')
    try {
      const response = await fetch('http://127.0.0.1:8000/drafts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action_type: actionType, instruction: text, parent_draft_id: parentDraft?.id, use_preferences: usePreferences }),
      })
      const data = await response.json()
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Could not prepare the draft')
      const draft = data as Draft
      window.localStorage.setItem('actions-preparer-current-draft', draft.root_draft_id ?? draft.id)
      setLastDraft(draft)
      setMessages(previous => [
        ...previous,
        { id: Date.now(), role: 'user', text, actionType },
        { id: Date.now() + 1, role: 'assistant', text: draftResponse(draft), draft },
      ])
      setInstruction('')
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : 'Could not prepare the draft')
    } finally {
      setPending(null)
      setLoading(false)
    }
  }

  async function saveEdit(draft: Draft, values: Record<string, string>) {
    const response = await fetch(`http://127.0.0.1:8000/drafts/${draft.id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ version: draft.version ?? 1, fields: draft.fields.map(field => ({ ...field, value: values[field.key] ?? field.value })) }),
    })
    const data = await response.json()
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Could not save changes')
    const next = data as Draft
    window.localStorage.setItem('actions-preparer-current-draft', next.root_draft_id ?? next.id)
    setLastDraft(next)
    setMessages(previous => [
      ...previous,
      { id: Date.now(), role: 'user', text: 'Edited draft fields', actionType: draft.action_type },
      { id: Date.now() + 1, role: 'assistant', text: draftResponse(next), draft: next },
    ])
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      event.currentTarget.form?.requestSubmit()
    }
  }

  const hasConversation = messages.length > 0 || pending !== null

  return (
    <div className="app-shell">
      <aside className="sidebar" aria-label="Workspace">
        <div className="sidebar-brand"><span className="brand-mark" aria-hidden="true">✳</span><span>Actions<br /><strong>Preparer</strong></span></div>
        <button className="new-draft" type="button" onClick={newDraft}><span aria-hidden="true">＋</span> New draft</button>
        <div className="sidebar-group"><p className="sidebar-label">Workspace</p><button type="button" className={`sidebar-item ${!sourcesOpen ? 'active' : ''}`} onClick={() => setSourcesOpen(false)}><span aria-hidden="true">▤</span> Prepare an action</button><button type="button" className={`sidebar-item ${sourcesOpen ? 'active' : ''}`} onClick={openSources}><span aria-hidden="true">▧</span> Local sources</button></div>
        <div className="sidebar-guide"><span className="guide-icon" aria-hidden="true">✦</span><h2>From request to review</h2><p>Describe what you need. The agent prepares the details; you stay in control of every action.</p></div>
        <div className="sidebar-bottom"><span className="quiet-dot" /> Local workspace <span className="sidebar-version">v0.1</span></div>
      </aside>

      <main className="main-panel">
        <header className="topbar">
          <div className="mobile-brand"><span className="brand-mark" aria-hidden="true">✳</span> Actions Preparer</div>
          <div className="topbar-title"><span className="topbar-title-icon" aria-hidden="true">✦</span><div><strong>Action workspace</strong><small>Prepare, review, then decide</small></div></div>
          <div className="topbar-right">
            <span className={`connection ${connection}`}><span className="connection-dot" />{connection === 'ready' ? 'Local model ready' : connection === 'model_missing' ? 'Rules ready · model missing' : connection === 'runtime_offline' ? 'Rules ready · Ollama offline' : connection === 'offline' ? 'Backend offline' : 'Checking…'}</span>
            <span className="draft-only">Draft only</span>
            <button className="mobile-sources" type="button" onClick={sourcesOpen ? () => setSourcesOpen(false) : openSources}>{sourcesOpen ? 'Back' : 'Sources'}</button>
            <button className="mobile-new-draft" type="button" onClick={newDraft} aria-label="New draft">＋</button>
          </div>
        </header>

        <div className="conversation" aria-live="polite">
          {sourcesOpen && <section className="sources-panel" aria-labelledby="sources-title">
            <p className="kicker">LOCAL KNOWLEDGE</p><h1 id="sources-title">Your reference sources</h1>
            <p>Add policy or template text that the agent may consider while preparing a draft. Sources stay in this local demo workspace.</p>
            <div className={`index-status ${embeddingReady ? 'ready' : ''}`}><span aria-hidden="true">●</span>{embeddingReady ? 'Local embeddings ready · keyword, vector, and graph retrieval' : 'Keyword and graph retrieval ready · install nomic-embed-text for vectors'}</div>
            <form className="source-form" onSubmit={addSource}>
              <label>Document title<input value={sourceTitle} onChange={event => setSourceTitle(event.target.value)} maxLength={160} placeholder="Leave policy" required /></label>
              <label className="file-choice">Upload a document (text, Markdown, CSV, JSON, PDF, Word)<input type="file" accept=".txt,.md,.csv,.json,.pdf,.docx" disabled={sourceBusy} onChange={event => { void uploadSourceFile(event.target.files?.[0]); event.currentTarget.value = '' }} /></label>
              <label>Document text<textarea value={sourceContent} onChange={event => setSourceContent(event.target.value)} maxLength={20000} rows={6} placeholder="Paste the approved policy or template text…" required /></label>
              <button type="submit" disabled={sourceBusy || !sourceTitle.trim() || !sourceContent.trim()}>{sourceBusy ? 'Adding…' : 'Add source'}</button>
            </form>
            {sourceError && <p className="composer-error" role="alert">{sourceError}</p>}
            <form className="knowledge-search" onSubmit={searchKnowledge}><label htmlFor="knowledge-query">Search your sources</label><div><input id="knowledge-query" value={searchQuery} onChange={event => setSearchQuery(event.target.value)} placeholder="e.g. who approves leave?" minLength={2} maxLength={400} /><button type="submit" disabled={searchBusy || searchQuery.trim().length < 2}>{searchBusy ? 'Searching…' : 'Search'}</button></div></form>
            {searchResults && <div className="search-results"><h2>Retrieved passages <span>{searchResults.length}</span></h2>{searchResults.length === 0 && <p>No matching passages in your local sources.</p>}{searchResults.map(hit => <article key={hit.chunk_id ?? hit.source_id}><strong>{hit.title} · {hit.section ?? 'Document'}</strong><p>{hit.excerpt}</p><small>Matched by {(hit.retrieval ?? ['keyword']).join(' + ')}</small></article>)}</div>}
            <div className="source-items"><h2>Saved sources <span>{sources.length}</span></h2>{sources.length === 0 && <p>No sources yet. Drafts can still be prepared from your prompt.</p>}{sources.map(source => <article key={source.id}><div><strong>{source.title}</strong><small>Version {source.version} · {indexStats[source.id]?.chunks ?? '…'} chunks · {indexStats[source.id]?.embedded_chunks ?? '…'} embedded</small></div><div className="source-controls"><button type="button" onClick={() => inspectGraph(source.id)}>{openGraph === source.id ? 'Hide graph' : 'View graph'}</button><button type="button" onClick={() => reindexKnowledge(source.id)} disabled={Boolean(reindexBusy)}>{reindexBusy === source.id ? 'Reindexing…' : 'Reindex'}</button><button type="button" className="remove-source" onClick={() => removeSource(source.id)}>Remove</button></div><p>{source.content}</p>{openGraph === source.id && graph && <div className="graph-inspector"><h3>Knowledge graph</h3><p>{graph.nodes.filter(node => node.kind === 'concept').length} concepts · {graph.edges.length} links from this source</p><div className="graph-concepts">{graph.nodes.filter(node => node.kind === 'concept').slice(0, 16).map(node => <span key={node.id}>{node.label}</span>)}</div>{graph.edges.filter(edge => !['mentions', 'contains', 'has_section'].includes(edge.relation)).map((edge, index) => <div className="graph-relation" key={`${edge.chunk_id}-${index}`}><span>{edge.from.replace(/^concept:/, '')}</span><b>{edge.relation}</b><span>{edge.to.replace(/^concept:/, '')}</span></div>)}{!graph.edges.some(edge => !['mentions', 'contains', 'has_section'].includes(edge.relation)) && <p>No explicit relationship sentence was found. Section and concept links are still available for retrieval.</p>}</div>}</article>)}</div>
            <div className="preferences-panel"><h2>Drafting preferences <span>{preferences.length}/10</span></h2><p>Optional style preferences only. They never establish identity, policy, or approval authority.</p><form onSubmit={addPreference}><input value={preferenceText} onChange={event => setPreferenceText(event.target.value)} maxLength={300} placeholder="For example: use concise summaries" aria-label="New drafting preference" /><button type="submit" disabled={!preferenceText.trim() || preferences.length >= 10}>Add</button></form>{preferences.map(item => <div className="preference-row" key={item.id}><span>{item.text}</span><button type="button" onClick={() => removePreference(item.id)}>Remove</button></div>)}</div>
          </section>}
          {!sourcesOpen && !hasConversation && <section className="welcome" aria-labelledby="welcome-title">
            <div className="hero-mark" aria-hidden="true">✳</div>
            <p className="kicker">YOUR ACTION WORKSPACE</p>
            <h1 id="welcome-title">What can I prepare for you?</h1>
            <p className="welcome-copy">Describe a form, approval, or acknowledgement. I’ll turn your request into a draft you can check before anything happens.</p>
            <div className="example-grid">
              {examples.map(example => <button className="example-card" type="button" key={example.title} onClick={() => chooseExample(example)}>
                <span className="example-arrow" aria-hidden="true">↗</span><strong>{example.title}</strong><span>{example.description}</span>
              </button>)}
            </div>
            {connection !== 'ready' && <button className="preview-link" type="button" onClick={previewExample}>Preview a sample response <span aria-hidden="true">→</span></button>}
          </section>}

          {!sourcesOpen && hasConversation && <div className="thread">
            {messages.map(message => <div className={`message ${message.role}`} key={message.id}>
              <div className="avatar" aria-hidden="true">{message.role === 'assistant' ? '✳' : 'Y'}</div>
              <div className="message-content">
                <div className="message-meta"><strong>{message.role === 'assistant' ? 'Actions Preparer' : 'You'}</strong>{message.actionType && <span>{actionLabel(message.actionType)}</span>}</div>
                <p>{message.draft && !message.preview ? draftResponse(message.draft) : message.text}</p>
                {message.draft && <DraftCard draft={message.draft} preview={message.preview} onSave={!message.preview && message.draft.id === lastDraft?.id ? saveEdit : undefined} />}
              </div>
            </div>)}
            {pending && <>
              <div className="message user"><div className="avatar" aria-hidden="true">Y</div><div className="message-content"><div className="message-meta"><strong>You</strong><span>{actionLabel(pending.actionType)}</span></div><p>{pending.text}</p></div></div>
              <div className="message assistant"><div className="avatar" aria-hidden="true">✳</div><div className="message-content"><div className="message-meta"><strong>Actions Preparer</strong></div><p className="working"><span className="working-dots" aria-hidden="true"><i /><i /><i /></span> Preparing your draft…</p></div></div>
            </>}
            <div ref={endRef} />
          </div>}
        </div>

        {!sourcesOpen && <div className="composer-area">
          {connection === 'runtime_offline' && <div className="setup-note" role="status"><span aria-hidden="true">ⓘ</span><span>Exact leave requests still work. Start <code>ollama serve</code> for requests that need model interpretation.</span><button type="button" onClick={previewExample}>Preview example</button></div>}
          {connection === 'model_missing' && <div className="setup-note" role="status"><span aria-hidden="true">ⓘ</span><span>Exact leave requests still work. Install <code>ollama pull qwen3:4b-instruct</code> for other requests.</span><button type="button" onClick={previewExample}>Preview example</button></div>}
          {connection === 'offline' && <div className="setup-note error-note" role="status"><span aria-hidden="true">ⓘ</span><span>The backend is offline. Start it on <code>127.0.0.1:8000</code> to prepare drafts.</span></div>}
          <form className="composer" onSubmit={submit}>
            <div className="mode-row" role="group" aria-label="Action type">
              {actionTypes.map(type => <button key={type.value} type="button" className={`mode-chip ${actionType === type.value ? 'selected' : ''}`} onClick={() => setActionType(type.value)} aria-pressed={actionType === type.value}>{type.short}</button>)}
            </div>
            <label className="sr-only" htmlFor="instruction">Describe the action to prepare</label>
            <textarea id="instruction" ref={inputRef} rows={3} maxLength={4000} value={instruction} onChange={event => setInstruction(event.target.value)} onKeyDown={handleKeyDown} placeholder="Describe the action you want to prepare…" disabled={loading} required />
            <div className="composer-footer"><span>{connection === 'offline' || connection === 'checking' ? 'Backend connection required' : 'Enter to prepare'} <span className="keyboard-hint">· Shift + Enter for a new line</span></span><button className="send-button" type="submit" disabled={loading || !instruction.trim() || connection === 'offline' || connection === 'checking'} aria-label="Prepare draft"><span aria-hidden="true">↑</span></button></div>
          </form>
          {preferences.length > 0 && <label className="memory-option"><input type="checkbox" checked={usePreferences} onChange={event => setUsePreferences(event.target.checked)} /> Use my {preferences.length} saved drafting preference{preferences.length === 1 ? '' : 's'}</label>}
          {error && <p className="composer-error" role="alert">{error}</p>}
          <p className="safety-note">Drafts are suggestions. No form, approval, or acknowledgement is submitted here.</p>
        </div>}
      </main>
    </div>
  )
}
