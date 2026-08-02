import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { getInvoice, pageImageUrl } from '../api'
import type { JobDetail, RepairAttempt, Violation } from '../types'
import { IconAlert, IconArrowLeft, IconCrop } from '../Icons'

function ConfBar({ value }: { value: number | undefined }) {
  if (value === undefined) return null
  const pct = Math.round(value * 100)
  const tone = value >= 0.8 ? 'hi' : value >= 0.5 ? 'mid' : 'lo'
  return (
    <span className={`confbar ${tone}`} title={`confidence ${pct}%`}>
      <span className="confbar-track">
        <span className="confbar-fill" style={{ width: `${pct}%` }} />
      </span>
      <span className="confbar-num">{pct}</span>
    </span>
  )
}

function ViolationCard({ v }: { v: Violation }) {
  return (
    <div className={`violation ${v.severity.toLowerCase()}`}>
      <span className="v-head">
        <IconAlert size={14} />
        <code>{v.check_id}</code>
        <em>{v.severity}</em>
      </span>
      <p>{v.message}</p>
    </div>
  )
}

function AttemptNode({ attempt }: { attempt: RepairAttempt }) {
  const initial = attempt.iteration === 0
  const clean = attempt.violations.length === 0
  return (
    <li className={`attempt ${clean ? 'ok' : 'bad'}`}>
      <span className="node-dot" />
      <div className="attempt-card">
        <div className="attempt-head">
          <strong>{initial ? 'Initial extraction' : `Repair iteration ${attempt.iteration}`}</strong>
          {attempt.suspect_fiat && (
            <span
              className="pill fiat"
              title="FR-4.9: only aggregates moved, exactly onto the values implied by unchanged fields"
            >
              SUSPECT FIAT
            </span>
          )}
          <span className="attempt-meta mono">
            {attempt.input_tokens + attempt.output_tokens} tok · {attempt.latency_ms} ms
          </span>
        </div>

        {attempt.fields_changed.length > 0 && (
          <p className="fields-changed">
            changed{' '}
            {attempt.fields_changed.map((f) => (
              <code key={f}>{f}</code>
            ))}
          </p>
        )}

        {attempt.tool_calls.length > 0 && (
          <ul className="tool-calls">
            {attempt.tool_calls.map((t, i) => (
              <li key={i}>
                <IconCrop size={13} />
                <code>
                  {t.name}({JSON.stringify(t.arguments)})
                </code>
                {t.result_summary && <span className="tool-result">→ {t.result_summary}</span>}
              </li>
            ))}
          </ul>
        )}

        {attempt.reasoning && <blockquote className="reasoning">{attempt.reasoning}</blockquote>}

        {clean ? (
          <p className="clean">validation clean</p>
        ) : (
          attempt.violations.map((v, i) => <ViolationCard key={i} v={v} />)
        )}
      </div>
    </li>
  )
}

export default function DetailPage() {
  const { id } = useParams<{ id: string }>()
  const [job, setJob] = useState<JobDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [page, setPage] = useState(0)

  useEffect(() => {
    if (!id) return
    let timer: ReturnType<typeof setTimeout> | undefined
    let cancelled = false

    const refresh = async () => {
      try {
        const detail = await getInvoice(id)
        if (cancelled) return
        setJob(detail)
        if (detail.status === 'queued' || detail.status === 'processing') {
          timer = setTimeout(refresh, 1200)
        }
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : String(e))
      }
    }
    void refresh()
    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
    }
  }, [id])

  if (error) return <p className="alert error">{error}</p>
  if (!job) return <div className="page-loading">loading…</div>

  const result = job.result
  const record = result?.record ?? null
  const conf = record?.field_confidence ?? {}
  const working = job.status === 'queued' || job.status === 'processing'

  return (
    <section className="detail fade-in">
      <p className="crumbs">
        <Link to="/">
          <IconArrowLeft size={14} /> invoices
        </Link>
      </p>

      <div className="page-head">
        <div className="detail-title">
          <h1>{job.filename}</h1>
          {result && job.status === 'done' && (
            <span className={`pill big ${result.decision === 'AUTO_ACCEPT' ? 'accept' : 'review'}`}>
              {result.decision === 'AUTO_ACCEPT' ? 'AUTO-ACCEPT' : 'REVIEW'}
            </span>
          )}
          {working && <span className="pill running big">{job.status}</span>}
          {job.status === 'failed' && <span className="pill failed big">FAILED</span>}
          <span className="chip">{job.mode}</span>
        </div>
      </div>

      {working && (
        <div className="progress-strip">
          <span className="spinner" /> extracting, validating, repairing if needed…
        </div>
      )}

      {job.error && <p className="alert error">{job.error}</p>}

      {result && result.decision_reasons.length > 0 && (
        <div className="alert warn">
          {result.decision_reasons.map((r, i) => (
            <p key={i}>{r}</p>
          ))}
        </div>
      )}

      <div className="detail-grid">
        <div className="card pane">
          <h2>Document</h2>
          {job.page_count > 0 ? (
            <>
              <img
                className="page-image"
                src={pageImageUrl(job.id, page)}
                alt={`page ${page + 1} of ${job.filename}`}
              />
              {job.page_count > 1 && (
                <div className="pager">
                  {Array.from({ length: job.page_count }, (_, i) => (
                    <button key={i} className={i === page ? 'on' : ''} onClick={() => setPage(i)}>
                      {i + 1}
                    </button>
                  ))}
                </div>
              )}
            </>
          ) : (
            <p className="muted">no page images</p>
          )}
        </div>

        <div className="card pane">
          {record ? (
            <>
              <h2>Extracted record</h2>
              <div className="field-grid">
                <div className="field">
                  <label>Vendor</label>
                  <div className="field-value">{record.vendor_name}</div>
                  <ConfBar value={conf.vendor_name} />
                </div>
                <div className="field">
                  <label>Invoice #</label>
                  <div className="field-value mono">{record.invoice_number}</div>
                  <ConfBar value={conf.invoice_number} />
                </div>
                <div className="field">
                  <label>Issued</label>
                  <div className="field-value mono">{record.invoice_date}</div>
                  <ConfBar value={conf.invoice_date} />
                </div>
                <div className="field">
                  <label>Due</label>
                  <div className="field-value mono">{record.due_date ?? '—'}</div>
                  <ConfBar value={conf.due_date} />
                </div>
              </div>

              <table className="lines-table">
                <thead>
                  <tr>
                    <th>Description</th>
                    <th className="num">Qty</th>
                    <th className="num">Unit</th>
                    <th className="num">Amount</th>
                  </tr>
                </thead>
                <tbody>
                  {record.line_items.map((li, i) => (
                    <tr key={i}>
                      <td>{li.description}</td>
                      <td className="num">{li.quantity ?? ''}</td>
                      <td className="num">{li.unit_price ?? ''}</td>
                      <td className="num">{li.amount}</td>
                    </tr>
                  ))}
                </tbody>
                <tfoot>
                  <tr>
                    <th colSpan={3}>Subtotal</th>
                    <td className="num">{record.subtotal}</td>
                  </tr>
                  <tr>
                    <th colSpan={3}>Tax</th>
                    <td className="num">{record.tax_amount}</td>
                  </tr>
                  <tr className="grand">
                    <th colSpan={3}>Total ({record.currency})</th>
                    <td className="num">{record.total}</td>
                  </tr>
                </tfoot>
              </table>
            </>
          ) : (
            !working && <p className="muted">no record extracted</p>
          )}

          {result && result.violations.length > 0 && (
            <>
              <h2>Violations on final record</h2>
              {result.violations.map((v, i) => (
                <ViolationCard key={i} v={v} />
              ))}
            </>
          )}
        </div>
      </div>

      {result && result.attempts.length > 0 && (
        <div className="trace">
          <h2>
            Audit trail
            <small>
              {result.repair_outcome} · {result.iterations_used} repair iteration(s)
            </small>
          </h2>
          <ul className="timeline">
            {result.attempts.map((a, i) => (
              <AttemptNode key={i} attempt={a} />
            ))}
          </ul>
        </div>
      )}

      {result && job.status === 'done' && (
        <div className="run-meta mono">
          <span>{result.model_used || 'stub'}</span>
          <span>{result.total_input_tokens.toLocaleString()} in / {result.total_output_tokens.toLocaleString()} out tok</span>
          <span>{result.total_latency_ms.toLocaleString()} ms</span>
          <span>${result.estimated_cost_usd}</span>
        </div>
      )}
    </section>
  )
}
