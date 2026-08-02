import type { ConfigView, JobDetail, JobMode, JobSummary, Stats } from './types'

async function json<T>(response: Response): Promise<T> {
  if (!response.ok) {
    let detail = response.statusText
    try {
      const body = await response.json()
      if (body.detail) detail = String(body.detail)
    } catch {
      /* keep statusText */
    }
    throw new Error(detail)
  }
  return response.json() as Promise<T>
}

export function uploadInvoice(file: File, mode: JobMode): Promise<{ id: string }> {
  const form = new FormData()
  form.append('file', file)
  return fetch(`/api/invoices?mode=${mode}`, { method: 'POST', body: form }).then(
    (r) => json<{ id: string }>(r),
  )
}

export function listInvoices(): Promise<JobSummary[]> {
  return fetch('/api/invoices').then((r) => json<JobSummary[]>(r))
}

export function getInvoice(id: string): Promise<JobDetail> {
  return fetch(`/api/invoices/${id}`).then((r) => json<JobDetail>(r))
}

export function deleteInvoice(id: string): Promise<void> {
  return fetch(`/api/invoices/${id}`, { method: 'DELETE' }).then((r) => {
    if (!r.ok) throw new Error(r.statusText)
  })
}

export function getStats(): Promise<Stats> {
  return fetch('/api/stats').then((r) => json<Stats>(r))
}

export function getConfig(): Promise<ConfigView> {
  return fetch('/api/config').then((r) => json<ConfigView>(r))
}

export function pageImageUrl(id: string, index: number): string {
  return `/api/invoices/${id}/pages/${index}`
}
