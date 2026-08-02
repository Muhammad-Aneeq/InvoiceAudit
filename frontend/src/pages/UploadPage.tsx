import { useCallback, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { uploadInvoice } from '../api'
import type { JobMode } from '../types'
import { IconCloud, IconShield, IconZap } from '../Icons'

const ACCEPTED = '.pdf,.png,.jpg,.jpeg,.webp'

export default function UploadPage() {
  const [mode, setMode] = useState<JobMode>('agentic')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [dragging, setDragging] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const navigate = useNavigate()

  const submit = useCallback(
    async (files: FileList | null) => {
      if (!files || files.length === 0) return
      setBusy(true)
      setError(null)
      try {
        let lastId = ''
        for (const file of Array.from(files)) {
          const { id } = await uploadInvoice(file, mode)
          lastId = id
        }
        navigate(files.length === 1 ? `/invoices/${lastId}` : '/')
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e))
        setBusy(false)
      }
    },
    [mode, navigate],
  )

  return (
    <section className="upload-page fade-in">
      <div className="page-head">
        <div>
          <h1>Upload invoices</h1>
          <p className="sub">PDF or image in — verified, auditable record out</p>
        </div>
      </div>

      <div className="segmented" role="radiogroup" aria-label="Processing mode">
        <button
          role="radio"
          aria-checked={mode === 'agentic'}
          className={mode === 'agentic' ? 'on' : ''}
          onClick={() => setMode('agentic')}
        >
          <span className="seg-title">
            <IconShield size={16} /> Agentic
          </span>
          <small>extract → validate → bounded repair loop</small>
        </button>
        <button
          role="radio"
          aria-checked={mode === 'single'}
          className={mode === 'single' ? 'on' : ''}
          onClick={() => setMode('single')}
        >
          <span className="seg-title">
            <IconZap size={16} /> Single-pass
          </span>
          <small>same code path, zero repair iterations</small>
        </button>
      </div>

      <div
        className={`dropzone ${dragging ? 'dragging' : ''} ${busy ? 'busy' : ''}`}
        onClick={() => inputRef.current?.click()}
        onDragOver={(e) => {
          e.preventDefault()
          setDragging(true)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault()
          setDragging(false)
          void submit(e.dataTransfer.files)
        }}
      >
        <span className="dz-icon">
          <IconCloud size={30} />
        </span>
        {busy ? (
          <p className="dz-big">Uploading…</p>
        ) : (
          <>
            <p className="dz-big">Drop invoice files here</p>
            <p className="dz-small">or click to browse</p>
            <div className="dz-chips">
              {['PDF', 'PNG', 'JPG', 'WEBP'].map((t) => (
                <span key={t} className="chip">
                  {t}
                </span>
              ))}
            </div>
          </>
        )}
        <input
          ref={inputRef}
          type="file"
          accept={ACCEPTED}
          multiple
          hidden
          onChange={(e) => void submit(e.target.files)}
        />
      </div>

      {error && <p className="alert error">{error}</p>}
    </section>
  )
}
