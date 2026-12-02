import React, { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert,
  Autocomplete,
  Box,
  Button,
  Checkbox,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
  FormControl,
  InputLabel,
  LinearProgress,
  MenuItem,
  Paper,
  Select,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material'
import ReceiptLongIcon from '@mui/icons-material/ReceiptLong'
import { API_BASE } from '../../config'
import { VAT_RATES, currentIsoDate, formatCurrency, formatDate, formatVoucher, isRealVoucher, statusColor } from './format'
import InvoiceSendActions from './InvoiceSendActions.jsx'
import useDateLimits, { dateLimitsHelp } from './useDateLimits'

const API_ACCOUNTS = `${API_BASE}/accounts/clients/`
const API_ACCOUNT_PREVIEW = (id) => `${API_BASE}/billing/accounts/${id}/preview/`
const API_ACCOUNT_INVOICE = (id) => `${API_BASE}/billing/accounts/${id}/invoices/`

export default function AccountInvoicePanel({
  authFetch, arcaStatus, branches, branchId, onBranchChange, totalDebt, onDone, notify, busy, setBusy,
}) {
  const [clients, setClients] = useState([])
  const [client, setClient] = useState(null)
  const [preview, setPreview] = useState(null)
  const [selectedTx, setSelectedTx] = useState(new Set())
  const [loading, setLoading] = useState(false)
  const [lastInvoice, setLastInvoice] = useState(null)
  const [vatRate, setVatRate] = useState('10.5')
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [issueDate, setIssueDate] = useState(currentIsoDate())
  const [limitsRefresh, setLimitsRefresh] = useState(0)
  const needsBranch = branches.length > 1 && !branchId

  const loadClients = useCallback(async () => {
    if (needsBranch) {
      setClients([])
      return
    }
    setLoading(true)
    try {
      const params = new URLSearchParams({ limit: '100', ordering: 'debt' })
      if (branchId) params.set('branch_id', branchId)
      const resp = await authFetch(`${API_ACCOUNTS}?${params.toString()}`)
      const data = await resp.json()
      if (!resp.ok) throw new Error(data.detail || 'No se pudieron cargar clientes')
      setClients(data.results || [])
    } catch (err) {
      notify('error', err.message)
    } finally {
      setLoading(false)
    }
  }, [authFetch, branchId, needsBranch, notify])

  const loadPreview = useCallback(async (selectedClient) => {
    setPreview(null)
    setSelectedTx(new Set())
    if (!selectedClient || needsBranch) return
    setLoading(true)
    try {
      const params = new URLSearchParams()
      if (branchId) params.set('branch_id', branchId)
      const query = params.toString()
      const resp = await authFetch(`${API_ACCOUNT_PREVIEW(selectedClient.id)}${query ? `?${query}` : ''}`)
      const data = await resp.json()
      if (!resp.ok) throw new Error(data.detail || 'No se pudo cargar la deuda')
      setPreview(data)
      setSelectedTx(new Set((data.transactions || []).map((tx) => tx.id)))
    } catch (err) {
      notify('error', err.message)
    } finally {
      setLoading(false)
    }
  }, [authFetch, branchId, needsBranch, notify])

  useEffect(() => {
    loadClients()
  }, [loadClients])

  useEffect(() => {
    loadPreview(client)
  }, [client, loadPreview])

  const selectedTotal = useMemo(() => (preview?.transactions || [])
    .filter((tx) => selectedTx.has(tx.id))
    .reduce((acc, tx) => acc + Number(tx.remaining || 0), 0), [preview, selectedTx])

  const toggleTx = (txId) => setSelectedTx((prev) => {
    const next = new Set(prev)
    if (next.has(txId)) next.delete(txId)
    else next.add(txId)
    return next
  })

  const changeBranch = (value) => {
    onBranchChange(value)
    setClient(null)
    setPreview(null)
    setSelectedTx(new Set())
  }

  const plan = preview?.invoice_plan
  const planProblems = plan?.problems || []
  const { limits, error: limitsError } = useDateLimits(authFetch, plan?.point_of_sale, plan?.voucher_type, limitsRefresh)
  const dateOutOfRange = Boolean(limits && (issueDate < limits.min_date || issueDate > limits.max_date))

  const createInvoice = async () => {
    setConfirmOpen(false)
    if (!client || selectedTx.size === 0 || (branches.length > 0 && !branchId)) return
    setBusy(true)
    try {
      const resp = await authFetch(API_ACCOUNT_INVOICE(client.id), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          transaction_ids: Array.from(selectedTx),
          authorize: true,
          branch_id: branchId || null,
          vat_rate: vatRate,
          issue_date: issueDate,
        }),
      })
      const data = await resp.json()
      if (!resp.ok) throw new Error(data.detail || 'No se pudo crear la factura')
      setLastInvoice(data)
      setLimitsRefresh((value) => value + 1)
      if (data.status === 'authorized') {
        notify('success', `${formatVoucher(data)} autorizada por ${formatCurrency(data.total_amount)}`)
      } else {
        notify('error', `La factura quedo ${data.status_label.toLowerCase()}: ${data.error_message || 'revisala en Comprobantes'}`)
      }
      await Promise.all([onDone(), loadPreview(client)])
    } catch (err) {
      notify('error', err.message)
    } finally {
      setBusy(false)
    }
  }

  const allSelected = preview?.transactions?.length > 0 && selectedTx.size === preview.transactions.length

  return (
    <Stack spacing={2}>
      <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} justifyContent="space-between" alignItems={{ md: 'center' }}>
        <Typography variant="body2" color="text.secondary">
          Elegi un cliente, revisa sus movimientos pendientes y genera la factura.
        </Typography>
        <Typography variant="body2" color="text.secondary">
          Deuda total de clientes: <strong>{formatCurrency(totalDebt)}</strong>
        </Typography>
      </Stack>

      <Stack direction={{ xs: 'column', md: 'row' }} spacing={2}>
        <FormControl sx={{ minWidth: 240 }}>
          <InputLabel id="invoice-branch-select">Sucursal a facturar</InputLabel>
          <Select
            labelId="invoice-branch-select"
            label="Sucursal a facturar"
            value={branchId}
            onChange={(event) => changeBranch(event.target.value)}
          >
            <MenuItem value="" disabled>Seleccionar sucursal</MenuItem>
            {branches.map((branch) => <MenuItem key={branch.id} value={String(branch.id)}>{branch.name}</MenuItem>)}
          </Select>
        </FormControl>
        <Autocomplete
          sx={{ flexGrow: 1 }}
          loading={loading}
          disabled={needsBranch}
          options={clients}
          value={client}
          onChange={(_event, value) => setClient(value)}
          getOptionLabel={(option) => `${option.full_name || option.name || option.external_id} - ${formatCurrency(branchId ? option.branch_total_debt : option.total_debt)}`}
          renderInput={(params) => <TextField {...params} label="Cliente" />}
        />
      </Stack>
      {loading && <LinearProgress />}

      {preview && (
        <Stack spacing={2}>
          <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} alignItems={{ md: 'center' }} justifyContent="space-between">
            <Box>
              <Typography fontWeight={700}>{preview.client.name}</Typography>
              <Typography variant="body2" color="text.secondary">
                {preview.branch?.name ? `${preview.branch.name} - ` : ''}Pendiente para facturar: {formatCurrency(preview.total_pending_to_invoice)}
              </Typography>
            </Box>
            <Stack direction="row" spacing={1.5} alignItems="center" flexWrap="wrap" useFlexGap>
              <TextField
                size="small"
                type="date"
                label="Fecha"
                value={issueDate}
                onChange={(event) => setIssueDate(event.target.value)}
                inputProps={{ min: limits?.min_date, max: limits?.max_date }}
                InputLabelProps={{ shrink: true }}
                error={dateOutOfRange}
                sx={{ width: 160 }}
              />
              <FormControl size="small" sx={{ minWidth: 130 }}>
                <InputLabel id="account-vat-rate">Alicuota</InputLabel>
                <Select labelId="account-vat-rate" label="Alicuota" value={vatRate} onChange={(event) => setVatRate(event.target.value)}>
                  {VAT_RATES.map((item) => <MenuItem key={item.value} value={item.value}>{item.label}</MenuItem>)}
                </Select>
              </FormControl>
              <Button
                variant="contained"
                startIcon={<ReceiptLongIcon />}
                disabled={busy || selectedTx.size === 0 || (branches.length > 0 && !branchId) || planProblems.length > 0 || Boolean(plan?.point_of_sale_error) || dateOutOfRange}
                onClick={() => setConfirmOpen(true)}
              >
                Factura {plan?.letter || ''} por {formatCurrency(selectedTotal)}
              </Button>
            </Stack>
          </Stack>
          {plan && (
            <Paper variant="outlined" sx={{ p: 1.5 }}>
              <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} alignItems={{ sm: 'center' }} flexWrap="wrap" useFlexGap>
                <Chip size="small" color="primary" label={`Factura ${plan.letter}${plan.point_of_sale ? ` · Punto de venta ${plan.point_of_sale}` : ''}`} />
                <Typography variant="body2">
                  {plan.receiver.name || preview.client.name}
                  {plan.receiver.doc_number_label ? ` · ${plan.receiver.doc_type_label} ${plan.receiver.doc_number_label}` : ''}
                  {` · ${plan.receiver.vat_condition_label}`}
                </Typography>
              </Stack>
              {(limits || limitsError) && (
                <Typography variant="caption" color={dateOutOfRange ? 'error' : 'text.secondary'} component="div" sx={{ mt: 1 }}>
                  {dateOutOfRange ? 'La fecha elegida no la acepta ARCA. ' : ''}{dateLimitsHelp(limits) || limitsError}
                </Typography>
              )}
              {plan.point_of_sale_error && (
                <Alert severity="warning" sx={{ mt: 1.5 }}>{plan.point_of_sale_error}.</Alert>
              )}
              {planProblems.length > 0 && (
                <Alert severity="warning" sx={{ mt: 1.5 }}>
                  {planProblems.join('. ')}. Cargalos en Cuenta corriente, editando el cliente.
                </Alert>
              )}
            </Paper>
          )}
          <Table size="small" aria-label="Movimientos pendientes de facturar">
            <TableHead>
              <TableRow>
                <TableCell padding="checkbox">
                  <Checkbox
                    inputProps={{ 'aria-label': 'Seleccionar todos los movimientos' }}
                    checked={Boolean(allSelected)}
                    indeterminate={selectedTx.size > 0 && !allSelected}
                    onChange={() => setSelectedTx(allSelected ? new Set() : new Set(preview.transactions.map((tx) => tx.id)))}
                    disabled={!preview.transactions?.length}
                  />
                </TableCell>
                <TableCell>Fecha</TableCell>
                <TableCell>Detalle</TableCell>
                <TableCell align="right">Pendiente</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {(preview.transactions || []).map((tx) => (
                <TableRow key={tx.id} hover selected={selectedTx.has(tx.id)} onClick={() => toggleTx(tx.id)} sx={{ cursor: 'pointer' }}>
                  <TableCell padding="checkbox">
                    <Checkbox
                      checked={selectedTx.has(tx.id)}
                      onClick={(event) => event.stopPropagation()}
                      onChange={() => toggleTx(tx.id)}
                      inputProps={{ 'aria-label': `Seleccionar movimiento ${tx.description || tx.id}` }}
                    />
                  </TableCell>
                  <TableCell>{formatDate(tx.date)}</TableCell>
                  <TableCell>{tx.description || tx.id}</TableCell>
                  <TableCell align="right">{formatCurrency(tx.remaining)}</TableCell>
                </TableRow>
              ))}
              {(!preview.transactions || preview.transactions.length === 0) && (
                <TableRow>
                  <TableCell colSpan={4}>
                    <Typography color="text.secondary">No hay movimientos pendientes para facturar.</Typography>
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </Stack>
      )}

      {lastInvoice && (
        <Paper variant="outlined" sx={{ p: 2 }}>
          <Typography variant="subtitle2" fontWeight={700} gutterBottom>Ultimo comprobante emitido</Typography>
          <Table size="small" aria-label="Ultimo comprobante emitido">
            <TableBody>
              <TableRow>
                <TableCell>{formatVoucher(lastInvoice)}</TableCell>
                <TableCell>{lastInvoice.receiver?.name || lastInvoice.client_name || '-'}</TableCell>
                <TableCell>{lastInvoice.branch?.name || '-'}</TableCell>
                <TableCell><Chip size="small" color={statusColor(lastInvoice.status)} label={lastInvoice.status_label} /></TableCell>
                <TableCell align="right">{formatCurrency(lastInvoice.total_amount)}</TableCell>
              </TableRow>
            </TableBody>
          </Table>
          <Box sx={{ mt: 1.5 }}>
            <InvoiceSendActions
              invoice={lastInvoice}
              authFetch={authFetch}
              notify={notify}
              onSent={(updated) => updated && setLastInvoice(updated)}
            />
          </Box>
        </Paper>
      )}

      <Dialog open={confirmOpen} onClose={() => setConfirmOpen(false)}>
        <DialogTitle>Confirmar Factura {plan?.letter}</DialogTitle>
        <DialogContent>
          <DialogContentText>
            Se va a emitir una Factura {plan?.letter} en el punto de venta {plan?.point_of_sale} a{' '}
            {plan?.receiver?.name || preview?.client?.name}
            {plan?.receiver?.doc_number_label ? ` (${plan.receiver.doc_type_label} ${plan.receiver.doc_number_label})` : ''}{' '}
            por {formatCurrency(selectedTotal)} con {vatRate.replace('.', ',')}% de IVA incluido, con fecha{' '}
            {formatDate(issueDate)}.
            {isRealVoucher(arcaStatus)
              ? ' Es un comprobante real: una vez autorizado solo se anula con nota de credito.'
              : ' Ambiente de prueba: el comprobante no tiene validez fiscal.'}
          </DialogContentText>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setConfirmOpen(false)}>Cancelar</Button>
          <Button variant="contained" onClick={createInvoice}>Emitir</Button>
        </DialogActions>
      </Dialog>
    </Stack>
  )
}
