import { webClient } from './client'

export type CopySignalStatus = 'pending_approval' | 'blocked' | 'rejected' | 'filled' | 'closed'

export interface PaperOrder {
  paper_order_id: string
  status: 'filled' | 'closed'
  quantity: number
  fill_price: string
  exit_price: string | null
  gross_pnl: string | null
  filled_at: string | null
  closed_at: string | null
}

export interface CopySignal {
  id: number
  source: string
  source_event_id: string
  symbol: string
  market: string
  side: 'BUY' | 'SELL'
  entry_price: string
  stop_loss: string
  take_profit: string
  observed_win_rate: string
  adjusted_win_rate: string
  sample_size: number
  risk_reward_ratio: string
  expected_value: string
  score: string
  risk_budget: string
  allocation_cap: string
  suggested_quantity: number
  status: CopySignalStatus
  block_reason: string | null
  review_reason: string | null
  reviewed_by: string | null
  created_at: string | null
  paper_order: PaperOrder | null
}

export interface AuditEvent {
  id: number
  signal_id: number | null
  event_type: string
  actor: string
  details: Record<string, unknown>
  created_at: string | null
}

export interface CopyTradingOverview {
  mode: 'paper'
  paper_only: true
  live_execution_available: false
  kill_switch_enabled: boolean
  policy: {
    capital: string
    risk_per_trade_pct: string
    max_allocation_pct: string
    minimum_sample_size: number
    minimum_score: string
  }
  statistics: Record<CopySignalStatus, number>
  signals: CopySignal[]
  audit_events: AuditEvent[]
}

interface Envelope<T> {
  status: 'success'
  data: T
}

export interface NewCopySignal {
  source: string
  source_event_id: string
  symbol: string
  side: 'BUY' | 'SELL'
  entry_price: string
  stop_loss: string
  take_profit: string
  observed_win_rate: string
  sample_size: number
}

export const copyTradingApi = {
  overview: async (): Promise<CopyTradingOverview> => {
    const response = await webClient.get<Envelope<CopyTradingOverview>>(
      '/copy-trading/api/overview'
    )
    return response.data.data
  },

  createSignal: async (payload: NewCopySignal): Promise<CopySignal> => {
    const response = await webClient.post<Envelope<{ signal: CopySignal }>>(
      '/copy-trading/api/signals',
      payload
    )
    return response.data.data.signal
  },

  approve: async (signalId: number): Promise<CopySignal> => {
    const response = await webClient.post<Envelope<{ signal: CopySignal }>>(
      `/copy-trading/api/signals/${signalId}/approve`
    )
    return response.data.data.signal
  },

  reject: async (signalId: number, reason: string): Promise<CopySignal> => {
    const response = await webClient.post<Envelope<{ signal: CopySignal }>>(
      `/copy-trading/api/signals/${signalId}/reject`,
      { reason }
    )
    return response.data.data.signal
  },

  close: async (signalId: number, exitPrice: string): Promise<CopySignal> => {
    const response = await webClient.post<Envelope<{ signal: CopySignal }>>(
      `/copy-trading/api/signals/${signalId}/close`,
      { exit_price: exitPrice }
    )
    return response.data.data.signal
  },

  setKillSwitch: async (enabled: boolean): Promise<void> => {
    await webClient.post('/copy-trading/api/kill-switch', { enabled })
  },
}
