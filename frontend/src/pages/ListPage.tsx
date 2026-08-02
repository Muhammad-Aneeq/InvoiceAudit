import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { deleteInvoice, getStats, listInvoices } from '../api'
import type { JobSummary, Stats } from '../types'
import { IconAlert, IconCheck, IconClock, IconCoin, IconDoc, IconTrash, IconUpload } from '../Icons'

function DecisionBadge({ job }: { job: JobSummary }) {
  if (job.status === 'failed') return <span className="pill failed">FAILED</span>
  if (job.status !== 'done') return <span className="pill running">{job.status}</span>
  if (job.decision === 'AUTO_ACCEPT') return <span className="pill accept">AUTO-ACCEPT</span>
  return <span className="pill review">REVIEW</span>
}

function StatCard({
  icon,
  label,
  value,
  tone,
}: {
  icon: React.ReactNode
  label: string
  value: string | number
  tone?: string
}) {
  return (
    <div className={`stat-card ${tone ?? ''}`}>
      <span className="stat-icon">{icon}</span>
      <div>
        <div className="stat-value">{value}</div>
        <div className="stat-label">{label}</div>
      </div>
    </div>
  )
}

export default function ListPage() {
  const [jobs, setJobs] = useState<JobSummary[] | null>(null)
  const [stats, setStats] = useState<Stats | null>(null)
  const [error, setError] = useState<string | null>(null)
  const navigate = useNavigate()

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined
    let cancelled = false

    const refresh = async () => {
      try {
        const [rows, s] = await Promise.all([listInvoices(), getStats()])
        if (cancelled) return
        setJobs(rows)
        setStats(s)
        setError(null)
        if (rows.some((r) => r.status === 'queued' || r.status === 'processing')) {
          timer = setTimeout(refresh, 1500)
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
  }, [])

  if (error) return <p className="alert error">backend unreachable: {error}</p>
  if (jobs === null) return <div className="page-loading">loading…</div>

  return (
    <section className="fade-in">
      <div className="page-head">
        <div>
          <h1>Invoices</h1>
          <p className="sub">every decision below was made by deterministic arithmetic, not model confidence</p>
        </div>
        <Link className="button primary" to="/upload">
          <IconUpload size={16} /> Upload
        </Link>
      </div>

      {stats && (
        <div className="stat-grid">
          <StatCard icon={<IconCheck />} label="Accepted" value={stats.auto_accepted} tone="green" />
          <StatCard icon={<IconAlert />} label="Review" value={stats.review} tone="amber" />
          <StatCard icon={<IconClock />} label="Running" value={stats.processing} tone="blue" />
          <StatCard icon={<IconCoin />} label="Spend (USD)" value={`$${stats.estimated_cost_usd}`} />
        </div>
      )}

      {jobs.length === 0 ? (
        <div className="empty">
          <span className="empty-icon">
            <IconDoc size={28} />
          </span>
          <h2>Nothing processed yet</h2>
          <p>Upload an invoice and watch the pipeline extract, verify, and decide.</p>
          <Link className="button primary" to="/upload">
            <IconUpload size={16} /> Upload an invoice
          </Link>
        </div>
      ) : (
        <div className="card table-card">
          <table className="invoice-table">
            <thead>
              <tr>
                <th>File</th>
                <th>Vendor</th>
                <th>Invoice #</th>
                <th className="num">Total</th>
                <th>Mode</th>
                <th>Decision</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {jobs.map((job) => (
                <tr key={job.id} className="row-link" onClick={() => navigate(`/invoices/${job.id}`)}>
                  <td className="cell-file">
                    <IconDoc size={15} className="file-ic" />
                    {job.filename}
                  </td>
                  <td>{job.vendor_name ?? '—'}</td>
                  <td className="mono">{job.invoice_number ?? '—'}</td>
                  <td className="num">{job.total ? `${job.total} ${job.currency ?? ''}` : '—'}</td>
                  <td>
                    <span className="chip">{job.mode}</span>
                  </td>
                  <td>
                    <DecisionBadge job={job} />
                  </td>
                  <td className="cell-actions">
                    <button
                      className="icon-button"
                      title="remove"
                      onClick={(e) => {
                        e.stopPropagation()
                        void deleteInvoice(job.id).then(() =>
                          setJobs((rows) => rows?.filter((r) => r.id !== job.id) ?? null),
                        )
                      }}
                    >
                      <IconTrash size={15} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}
