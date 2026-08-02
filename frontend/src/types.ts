/** Wire types matching the FastAPI backend.
 *
 * Every monetary value is a STRING on the wire (NFR-2: Decimal serialized as
 * string, never a JSON number). Keep them as strings in the UI; never parse
 * into a float for display.
 */

export type Decision = 'AUTO_ACCEPT' | 'REVIEW'
export type JobStatus = 'queued' | 'processing' | 'done' | 'failed'
export type JobMode = 'agentic' | 'single'

export interface LineItem {
  description: string
  quantity: string | null
  unit_price: string | null
  amount: string
}

export interface InvoiceRecord {
  vendor_name: string
  invoice_number: string
  invoice_date: string
  due_date: string | null
  currency: string
  line_items: LineItem[]
  subtotal: string
  tax_amount: string
  total: string
  field_confidence: Record<string, number>
}

export interface Violation {
  check_id: string
  severity: 'ERROR' | 'WARNING'
  message: string
  fields_involved: string[]
}

export interface ToolCall {
  name: string
  arguments: Record<string, unknown>
  result_summary: string
}

export interface RepairAttempt {
  iteration: number
  record: InvoiceRecord | null
  violations: Violation[]
  tool_calls: ToolCall[]
  fields_changed: string[]
  suspect_fiat: boolean
  reasoning: string
  input_tokens: number
  output_tokens: number
  latency_ms: number
}

export interface PipelineResult {
  source_file: string
  record: InvoiceRecord | null
  violations: Violation[]
  decision: Decision
  decision_reasons: string[]
  attempts: RepairAttempt[]
  iterations_used: number
  repair_outcome: string
  model_used: string
  total_latency_ms: number
  total_input_tokens: number
  total_output_tokens: number
  estimated_cost_usd: string
}

export interface JobSummary {
  id: string
  filename: string
  mode: JobMode
  status: JobStatus
  submitted_at: string
  error: string | null
  decision: Decision | null
  vendor_name: string | null
  invoice_number: string | null
  total: string | null
  currency: string | null
  page_count: number
}

export interface JobDetail extends JobSummary {
  result: PipelineResult | null
}

export interface Stats {
  total: number
  processing: number
  failed: number
  auto_accepted: number
  review: number
  estimated_cost_usd: string
}

export interface ConfigView {
  model: string
  image_detail: string
  dpi: number
  max_iterations: number
  tools_enabled: boolean
  confidence_threshold: number
  materiality_threshold: string
  amount_tolerance: string
}
