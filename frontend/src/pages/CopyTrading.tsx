import { type FormEvent, useCallback, useEffect, useState } from 'react'
import {
  type CopySignal,
  type CopySignalStatus,
  type CopyTradingOverview,
  copyTradingApi,
  type NewCopySignal,
} from '@/api/copy-trading'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { showToast } from '@/utils/toast'

const initialForm: NewCopySignal = {
  source: 'manual',
  source_event_id: '',
  symbol: 'PETR4',
  side: 'BUY',
  entry_price: '30.00',
  stop_loss: '29.00',
  take_profit: '32.00',
  observed_win_rate: '0.75',
  sample_size: 200,
}

const statusLabels: Record<CopySignalStatus, string> = {
  pending_approval: 'Pending approval',
  blocked: 'Blocked by risk',
  rejected: 'Rejected',
  filled: 'Paper position open',
  closed: 'Closed',
}

const statusVariants: Record<
  CopySignalStatus,
  'default' | 'secondary' | 'destructive' | 'outline'
> = {
  pending_approval: 'default',
  blocked: 'destructive',
  rejected: 'secondary',
  filled: 'outline',
  closed: 'secondary',
}

function errorMessage(error: unknown): string {
  if (typeof error === 'object' && error !== null && 'response' in error) {
    const response = (error as { response?: { data?: { message?: string } } }).response
    if (response?.data?.message) return response.data.message
  }
  return error instanceof Error ? error.message : 'Unexpected error'
}

function money(value: string | null | undefined): string {
  if (value === null || value === undefined) return '-'
  return new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' }).format(
    Number(value)
  )
}

function timestamp(value: string | null): string {
  if (!value) return '-'
  return new Intl.DateTimeFormat('pt-BR', { dateStyle: 'short', timeStyle: 'medium' }).format(
    new Date(value)
  )
}

export default function CopyTradingPage() {
  const [overview, setOverview] = useState<CopyTradingOverview | null>(null)
  const [form, setForm] = useState<NewCopySignal>(initialForm)
  const [closePrices, setClosePrices] = useState<Record<number, string>>({})
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    try {
      setOverview(await copyTradingApi.overview())
    } catch (error) {
      showToast.error(errorMessage(error))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const updateForm = (field: keyof NewCopySignal, value: string | number) => {
    setForm((current) => ({ ...current, [field]: value }))
  }

  const submitSignal = async (event: FormEvent) => {
    event.preventDefault()
    setBusy('create')
    try {
      const payload = {
        ...form,
        symbol: form.symbol.toUpperCase(),
        source_event_id: form.source_event_id || `manual-${crypto.randomUUID()}`,
      }
      const signal = await copyTradingApi.createSignal(payload)
      showToast.success(
        signal.status === 'pending_approval'
          ? 'Signal analyzed and sent for approval'
          : 'Signal persisted and blocked by risk rules'
      )
      setForm((current) => ({ ...current, source_event_id: '' }))
      await refresh()
    } catch (error) {
      showToast.error(errorMessage(error))
    } finally {
      setBusy(null)
    }
  }

  const approve = async (signal: CopySignal) => {
    setBusy(`approve-${signal.id}`)
    try {
      await copyTradingApi.approve(signal.id)
      showToast.success('Approved and filled in the paper broker')
      await refresh()
    } catch (error) {
      showToast.error(errorMessage(error))
    } finally {
      setBusy(null)
    }
  }

  const reject = async (signal: CopySignal) => {
    const reason = window.prompt('Reason for rejection')?.trim()
    if (!reason) return
    setBusy(`reject-${signal.id}`)
    try {
      await copyTradingApi.reject(signal.id, reason)
      showToast.success('Signal rejected')
      await refresh()
    } catch (error) {
      showToast.error(errorMessage(error))
    } finally {
      setBusy(null)
    }
  }

  const close = async (signal: CopySignal) => {
    const exitPrice = closePrices[signal.id]
    if (!exitPrice) {
      showToast.error('Enter the simulated exit price')
      return
    }
    setBusy(`close-${signal.id}`)
    try {
      await copyTradingApi.close(signal.id, exitPrice)
      showToast.success('Paper position closed and PnL recorded')
      await refresh()
    } catch (error) {
      showToast.error(errorMessage(error))
    } finally {
      setBusy(null)
    }
  }

  const toggleKillSwitch = async () => {
    if (!overview) return
    const enabled = !overview.kill_switch_enabled
    setBusy('kill-switch')
    try {
      await copyTradingApi.setKillSwitch(enabled)
      showToast.success(enabled ? 'Kill switch enabled' : 'Kill switch disabled')
      await refresh()
    } catch (error) {
      showToast.error(errorMessage(error))
    } finally {
      setBusy(null)
    }
  }

  if (loading) {
    return <div className="py-12 text-center text-muted-foreground">Loading paper trading...</div>
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <h1 className="text-3xl font-bold tracking-tight">Copy Trading</h1>
          <p className="mt-1 text-muted-foreground">
            Signal analysis, human approval and simulated execution for B3 instruments.
          </p>
        </div>
        <Button
          variant={overview?.kill_switch_enabled ? 'default' : 'destructive'}
          onClick={toggleKillSwitch}
          disabled={busy === 'kill-switch'}
        >
          {overview?.kill_switch_enabled ? 'Resume new activity' : 'Stop new activity'}
        </Button>
      </div>

      <Alert variant={overview?.kill_switch_enabled ? 'warning' : 'default'}>
        <AlertTitle>Paper only: real execution is unavailable</AlertTitle>
        <AlertDescription>
          Approvals create local PAPER orders only. No route in this module calls Genial, MT5 order
          execution or any OpenAlgo broker adapter.
          {overview?.kill_switch_enabled && ' The kill switch is active.'}
        </AlertDescription>
      </Alert>

      {overview && (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          {(Object.keys(statusLabels) as CopySignalStatus[]).map((status) => (
            <Card key={status}>
              <CardContent className="p-4">
                <div className="text-2xl font-semibold">{overview.statistics[status] ?? 0}</div>
                <div className="text-xs text-muted-foreground">{statusLabels[status]}</div>
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      <div className="grid gap-6 xl:grid-cols-[minmax(300px,0.8fr)_minmax(0,2fr)]">
        <Card>
          <CardHeader>
            <CardTitle>Test a signal</CardTitle>
            <CardDescription>
              The same server-owned score and risk policy used by the MT5 webhook is applied here.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <form className="space-y-4" onSubmit={submitSignal}>
              <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-1 2xl:grid-cols-2">
                <div className="space-y-2">
                  <Label htmlFor="copy-symbol">Symbol</Label>
                  <Input
                    id="copy-symbol"
                    value={form.symbol}
                    onChange={(event) => updateForm('symbol', event.target.value)}
                    required
                  />
                </div>
                <div className="space-y-2">
                  <Label>Side</Label>
                  <Select
                    value={form.side}
                    onValueChange={(value: 'BUY' | 'SELL') => updateForm('side', value)}
                  >
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="BUY">BUY</SelectItem>
                      <SelectItem value="SELL">SELL</SelectItem>
                    </SelectContent>
                  </Select>
                </div>
                {(
                  [
                    ['entry_price', 'Entry price'],
                    ['stop_loss', 'Stop loss'],
                    ['take_profit', 'Take profit'],
                    ['observed_win_rate', 'Observed win rate (0-1)'],
                  ] as const
                ).map(([field, label]) => (
                  <div className="space-y-2" key={field}>
                    <Label htmlFor={`copy-${field}`}>{label}</Label>
                    <Input
                      id={`copy-${field}`}
                      type="number"
                      min="0"
                      step="0.00000001"
                      value={form[field]}
                      onChange={(event) => updateForm(field, event.target.value)}
                      required
                    />
                  </div>
                ))}
                <div className="space-y-2">
                  <Label htmlFor="copy-sample-size">Sample size</Label>
                  <Input
                    id="copy-sample-size"
                    type="number"
                    min="1"
                    value={form.sample_size}
                    onChange={(event) => updateForm('sample_size', Number(event.target.value))}
                    required
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="copy-event-id">External event ID</Label>
                  <Input
                    id="copy-event-id"
                    value={form.source_event_id}
                    placeholder="Generated if blank"
                    onChange={(event) => updateForm('source_event_id', event.target.value)}
                  />
                </div>
              </div>
              <Button
                type="submit"
                className="w-full"
                disabled={busy === 'create' || overview?.kill_switch_enabled}
              >
                Analyze signal
              </Button>
              {overview && (
                <p className="text-xs text-muted-foreground">
                  Capital {money(overview.policy.capital)}; risk{' '}
                  {overview.policy.risk_per_trade_pct}%; allocation cap{' '}
                  {overview.policy.max_allocation_pct}%; minimum score{' '}
                  {overview.policy.minimum_score}.
                </p>
              )}
            </form>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Signals and paper positions</CardTitle>
            <CardDescription>
              Up to 100 most recent records, including blocked history.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Signal</TableHead>
                  <TableHead>Risk</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Paper result</TableHead>
                  <TableHead className="text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {overview?.signals.length ? (
                  overview.signals.map((signal) => (
                    <TableRow key={signal.id}>
                      <TableCell>
                        <div className="font-medium">
                          {signal.symbol} {signal.side}
                        </div>
                        <div className="text-xs text-muted-foreground">
                          #{signal.id} from {signal.source} at {timestamp(signal.created_at)}
                        </div>
                        <div className="text-xs">
                          {money(signal.entry_price)} / SL {money(signal.stop_loss)} / TP{' '}
                          {money(signal.take_profit)}
                        </div>
                      </TableCell>
                      <TableCell>
                        <div>Score {signal.score}</div>
                        <div className="text-xs text-muted-foreground">
                          R:R {signal.risk_reward_ratio}; qty {signal.suggested_quantity}
                        </div>
                        {signal.block_reason && (
                          <div className="max-w-64 whitespace-normal text-xs text-destructive">
                            {signal.block_reason}
                          </div>
                        )}
                      </TableCell>
                      <TableCell>
                        <Badge variant={statusVariants[signal.status]}>
                          {statusLabels[signal.status]}
                        </Badge>
                      </TableCell>
                      <TableCell>
                        {signal.paper_order ? (
                          <div>
                            <div className="font-mono text-xs">
                              {signal.paper_order.paper_order_id}
                            </div>
                            <div>
                              {signal.paper_order.quantity} at{' '}
                              {money(signal.paper_order.fill_price)}
                            </div>
                            {signal.paper_order.gross_pnl !== null && (
                              <div
                                className={
                                  Number(signal.paper_order.gross_pnl) >= 0
                                    ? 'text-green-600'
                                    : 'text-destructive'
                                }
                              >
                                PnL {money(signal.paper_order.gross_pnl)}
                              </div>
                            )}
                          </div>
                        ) : (
                          '-'
                        )}
                      </TableCell>
                      <TableCell>
                        <div className="flex min-w-44 justify-end gap-2">
                          {signal.status === 'pending_approval' && (
                            <>
                              <Button
                                size="sm"
                                onClick={() => void approve(signal)}
                                disabled={busy !== null || overview.kill_switch_enabled}
                              >
                                Approve paper
                              </Button>
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() => void reject(signal)}
                                disabled={busy !== null}
                              >
                                Reject
                              </Button>
                            </>
                          )}
                          {signal.status === 'filled' && (
                            <>
                              <Input
                                className="w-28"
                                type="number"
                                min="0.00000001"
                                step="0.00000001"
                                aria-label={`Exit price for signal ${signal.id}`}
                                placeholder="Exit price"
                                value={closePrices[signal.id] ?? ''}
                                onChange={(event) =>
                                  setClosePrices((current) => ({
                                    ...current,
                                    [signal.id]: event.target.value,
                                  }))
                                }
                              />
                              <Button
                                size="sm"
                                variant="outline"
                                onClick={() => void close(signal)}
                                disabled={busy !== null}
                              >
                                Close paper
                              </Button>
                            </>
                          )}
                        </div>
                      </TableCell>
                    </TableRow>
                  ))
                ) : (
                  <TableRow>
                    <TableCell colSpan={5} className="py-12 text-center text-muted-foreground">
                      No signals yet.
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Append-only audit trail</CardTitle>
          <CardDescription>
            Signal receipt, analysis, risk decision, approval and paper lifecycle events.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Time</TableHead>
                <TableHead>Signal</TableHead>
                <TableHead>Event</TableHead>
                <TableHead>Actor</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {overview?.audit_events.map((event) => (
                <TableRow key={event.id}>
                  <TableCell>{timestamp(event.created_at)}</TableCell>
                  <TableCell>{event.signal_id ? `#${event.signal_id}` : 'System'}</TableCell>
                  <TableCell className="font-mono text-xs">{event.event_type}</TableCell>
                  <TableCell>{event.actor}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </div>
  )
}
