import React, { useEffect, useState } from 'react'
import {
  Alert,
  Autocomplete,
  Box,
  Button,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
  FormControl,
  FormHelperText,
  IconButton,
  InputLabel,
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
  Tooltip,
  Typography,
} from '@mui/material'
import AddIcon from '@mui/icons-material/Add'
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline'
import ReceiptLongIcon from '@mui/icons-material/ReceiptLong'
import { API_BASE } from '../../config'
import {
  VAT_RATES,
  currentIsoDate,
  formatDate,
  formatMoney,
  formatVoucher,
  isRealVoucher,
  parseAmount,
  statusColor,
} from './format'
import InvoiceSendActions from './InvoiceSendActions.jsx'
import useDateLimits, { dateLimitsHelp } from './useDateLimits'

const API_ACCOUNTS = `${API_BASE}/accounts/clients/`
const API_PLAN = (id) => `${API_BASE}/billing/clients/${id}/invoice-plan/`
const API_INVOICE = (id) => `${API_BASE}/billing/clients/${id}/invoices/`
const EMPTY_ROW = { amount: '', description: '' }
const MAX_ROWS = 50
const SEARCH_DELAY_MS = 300

function clientLabel(option) {
  const name = option.business_name || option.full_name || option.external_id
  return option.tax_id ? `${name} · ${option.tax_id}` : name
}

/** Factura A o B a un cliente cargado, con importes libres: no toca su cuenta corriente. */
export default function ClientInvoicePanel({
  arcaStatus, authFetch, branches = [], branchId, onBranchChange, onDone, notify, busy, setBusy,
}) {
  const [search, setSearch] = useState('')
  const [options, setOptions] = useState([])
  const [searching, setSearching] = useState(false)
  const [client, setClient] = useState(null)
  const [plan, setPlan] = useState(null)
  const [rows, setRows] = useState([{ ...EMPTY_ROW }])
  const [vatRate, setVatRate] = useState('10.5')
  const [issueDate, setIssueDate] = useState(currentIsoDate())
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [limitsRefresh, setLimitsRefresh] = useState(0)
  const [lastInvoice, setLastInvoice] = useState(null)

  // Busca entre todos los clientes (no solo los que deben), por nombre, razon social o CUIT.
  useEffect(() => {
    let cancelled = false
    const timer = window.setTimeout(async () => {
      setSearching(true)
      try {
        // Sin filtro de estado: el estado es de la deuda (vencido, pagado...) y se factura igual.
        const params = new URLSearchParams({ limit: '30' })
        if (search.trim()) params.set('search', search.trim())
        const resp = await authFetch(`${API_ACCOUNTS}?${params.toString()}`)
        const data = await resp.json()
        if (!resp.ok) throw new Error(data.detail || 'No se pudieron buscar clientes')
        if (!cancelled) setOptions(data.results || [])
      } catch (err) {
        if (!cancelled) notify('error', err.message)
      } finally {
        if (!cancelled) setSearching(false)
      }
    }, SEARCH_DELAY_MS)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [authFetch, notify, search])

  useEffect(() => {
    let cancelled = false
    setPlan(null)
    if (!client) return undefined
    const load = async () => {
      try {
        const params = new URLSearchParams()
        if (branchId) params.set('branch_id', branchId)
        const resp = await authFetch(`${API_PLAN(client.id)}?${params.toString()}`)
        const data = await resp.json()
        if (!resp.ok) throw new Error(data.detail || 'No se pudo consultar el comprobante del cliente')
        if (!cancelled) setPlan(data.invoice_plan)
      } catch (err) {
        if (!cancelled) notify('error', err.message)
      }
    }
    load()
    return () => {
      cancelled = true
    }
  }, [authFetch, branchId, client, notify])

  const { limits, error: limitsError } = useDateLimits(authFetch, plan?.point_of_sale, plan?.voucher_type, limitsRefresh)
  const dateOutOfRange = Boolean(limits && (issueDate < limits.min_date || issueDate > limits.max_date))
  const amounts = rows.map((row) => parseAmount(row.amount))
  const invalid = rows.some((row, index) => String(row.amount || '').trim() !== '' && !(amounts[index] > 0))
  const total = amounts.reduce((acc, value) => acc + (value > 0 ? value : 0), 0)
  const net = total / (1 + Number(vatRate) / 100)
  const problems = plan?.problems || []
  const arcaBlocked = arcaStatus?.provider === 'wsfe' && !arcaStatus?.ready
  const branchName = branches.find((branch) => String(branch.id) === String(branchId))?.name
  const canIssue = Boolean(client && plan && branchId) && !busy && !invalid && total > 0 && !arcaBlocked
    && !dateOutOfRange && problems.length === 0 && !plan?.point_of_sale_error

  const updateRow = (index, field, value) => {
    setRows((prev) => prev.map((row, rowIndex) => (rowIndex === index ? { ...row, [field]: value } : row)))
  }

  const removeRow = (index) => {
    setRows((prev) => (prev.length === 1 ? [{ ...EMPTY_ROW }] : prev.filter((_, rowIndex) => rowIndex !== index)))
  }

  const issue = async () => {
    setConfirmOpen(false)
    const items = rows
      .map((row, index) => ({ amount: amounts[index], description: row.description }))
      .filter((item) => item.amount > 0)
    if (!client || !items.length) return
    setBusy(true)
    try {
      const resp = await authFetch(API_INVOICE(client.id), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ items, vat_rate: vatRate, branch_id: branchId || null, issue_date: issueDate }),
      })
      const data = await resp.json()
      if (!resp.ok) throw new Error(data.detail || 'No se pudo emitir la factura')
      setLastInvoice(data)
      setLimitsRefresh((value) => value + 1)
      if (data.status === 'authorized') {
        notify('success', `${formatVoucher(data)} autorizada por ${formatMoney(data.total_amount)}`)
        setRows([{ ...EMPTY_ROW }])
      } else {
        notify('error', `La factura quedo ${data.status_label.toLowerCase()}: ${data.error_message || 'revisala en Comprobantes'}`)
      }
      await onDone()
    } catch (err) {
      notify('error', err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Stack spacing={3}>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: 'minmax(0, 2fr) minmax(0, 1fr)' }, gap: 3 }}>
        <Stack spacing={2}>
          <Typography variant="body2" color="text.secondary">
            Factura a un cliente cargado por el importe que escribas. Sale A o B segun su condicion de IVA y no
            descuenta nada de su cuenta corriente.
          </Typography>

          <Autocomplete
            options={options}
            value={client}
            loading={searching}
            filterOptions={(items) => items}
            isOptionEqualToValue={(option, value) => option.id === value.id}
            getOptionLabel={clientLabel}
            onInputChange={(_event, value, reason) => {
              if (reason === 'input') setSearch(value)
            }}
            onChange={(_event, value) => {
              setClient(value)
              if (!value) setSearch('')
            }}
            noOptionsText="Sin clientes con ese nombre o CUIT"
            renderOption={(props, option) => (
              <li {...props} key={option.id}>
                <Box>
                  <Typography variant="body2">{option.business_name || option.full_name}</Typography>
                  <Typography variant="caption" color="text.secondary">
                    {[option.tax_id, option.vat_condition_label, option.fiscal_address].filter(Boolean).join(' · ') || 'Sin datos fiscales'}
                  </Typography>
                </Box>
              </li>
            )}
            renderInput={(params) => <TextField {...params} label="Cliente" placeholder="Nombre, razon social o CUIT" />}
          />

          {client && plan && (
            <Paper variant="outlined" sx={{ p: 1.5 }}>
              <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} alignItems={{ sm: 'center' }} flexWrap="wrap" useFlexGap>
                <Chip
                  size="small"
                  color="primary"
                  label={`Factura ${plan.letter}${plan.point_of_sale ? ` · Punto de venta ${plan.point_of_sale}` : ''}`}
                />
                <Typography variant="body2">
                  {plan.receiver.name || client.full_name}
                  {plan.receiver.doc_number_label ? ` · ${plan.receiver.doc_type_label} ${plan.receiver.doc_number_label}` : ''}
                  {` · ${plan.receiver.vat_condition_label}`}
                </Typography>
              </Stack>
              {plan.point_of_sale_error && branchId && <Alert severity="warning" sx={{ mt: 1.5 }}>{plan.point_of_sale_error}.</Alert>}
              {problems.length > 0 && (
                <Alert severity="warning" sx={{ mt: 1.5 }}>
                  {problems.join('. ')}. Cargalos en Cuenta corriente, editando el cliente.
                </Alert>
              )}
            </Paper>
          )}

          <Table size="small" aria-label="Renglones de la factura">
            <TableHead>
              <TableRow>
                <TableCell sx={{ width: 40 }}>#</TableCell>
                <TableCell sx={{ width: 200 }}>Importe (IVA incluido)</TableCell>
                <TableCell>Detalle</TableCell>
                <TableCell sx={{ width: 48 }} />
              </TableRow>
            </TableHead>
            <TableBody>
              {rows.map((row, index) => {
                const rowInvalid = String(row.amount || '').trim() !== '' && !(amounts[index] > 0)
                return (
                  <TableRow key={index}>
                    <TableCell>{index + 1}</TableCell>
                    <TableCell>
                      <TextField
                        size="small"
                        fullWidth
                        value={row.amount}
                        error={rowInvalid}
                        helperText={rowInvalid ? 'Importe invalido' : ''}
                        onChange={(event) => updateRow(index, 'amount', event.target.value)}
                        inputProps={{ 'aria-label': `Importe renglon ${index + 1}`, inputMode: 'decimal' }}
                      />
                    </TableCell>
                    <TableCell>
                      <TextField
                        size="small"
                        fullWidth
                        placeholder="Venta"
                        value={row.description}
                        onChange={(event) => updateRow(index, 'description', event.target.value)}
                        inputProps={{ maxLength: 255, 'aria-label': `Detalle renglon ${index + 1}` }}
                      />
                    </TableCell>
                    <TableCell>
                      <Tooltip title="Quitar renglon">
                        <span>
                          <IconButton size="small" onClick={() => removeRow(index)} disabled={busy} aria-label={`Quitar renglon ${index + 1}`}>
                            <DeleteOutlineIcon fontSize="small" />
                          </IconButton>
                        </span>
                      </Tooltip>
                    </TableCell>
                  </TableRow>
                )
              })}
            </TableBody>
          </Table>
          <Box>
            <Button
              startIcon={<AddIcon />}
              onClick={() => setRows((prev) => [...prev, { ...EMPTY_ROW }])}
              disabled={busy || rows.length >= MAX_ROWS}
            >
              Agregar renglon
            </Button>
          </Box>
        </Stack>

        <Paper variant="outlined" sx={{ p: 2, alignSelf: 'start', position: { md: 'sticky' }, top: { md: 16 } }}>
          <Stack spacing={1.5}>
            <Typography variant="subtitle2" fontWeight={700}>Resumen</Typography>
            <FormControl size="small" fullWidth error={!branchId}>
              <InputLabel id="client-invoice-branch">Sucursal</InputLabel>
              <Select
                labelId="client-invoice-branch"
                label="Sucursal"
                value={branchId || ''}
                onChange={(event) => onBranchChange?.(event.target.value)}
              >
                {branches.map((branch) => (
                  <MenuItem key={branch.id} value={String(branch.id)}>
                    {branch.name}{branch.point_of_sale ? ` · PV ${branch.point_of_sale}` : ''}
                  </MenuItem>
                ))}
              </Select>
              <FormHelperText>{branchId ? (plan?.point_of_sale ? `Sale con el punto de venta ${plan.point_of_sale}` : ' ') : 'Elegí el local que factura'}</FormHelperText>
            </FormControl>
            <Stack direction="row" justifyContent="space-between">
              <Typography variant="body2" color="text.secondary">Neto gravado</Typography>
              <Typography variant="body2">{formatMoney(net)}</Typography>
            </Stack>
            <Stack direction="row" justifyContent="space-between">
              <Typography variant="body2" color="text.secondary">IVA</Typography>
              <Typography variant="body2">{formatMoney(total - net)}</Typography>
            </Stack>
            <Stack direction="row" justifyContent="space-between" alignItems="baseline">
              <Typography variant="body2" color="text.secondary">Total</Typography>
              <Typography variant="h6" fontWeight={700}>{formatMoney(total)}</Typography>
            </Stack>
            <FormControl size="small" fullWidth>
              <InputLabel id="client-invoice-vat">Alicuota</InputLabel>
              <Select labelId="client-invoice-vat" label="Alicuota" value={vatRate} onChange={(event) => setVatRate(event.target.value)}>
                {VAT_RATES.map((item) => <MenuItem key={item.value} value={item.value}>{item.label}</MenuItem>)}
              </Select>
            </FormControl>
            <TextField
              size="small"
              type="date"
              label="Fecha"
              value={issueDate}
              onChange={(event) => setIssueDate(event.target.value)}
              inputProps={{ min: limits?.min_date, max: limits?.max_date }}
              InputLabelProps={{ shrink: true }}
              error={dateOutOfRange}
              helperText={dateOutOfRange ? `Fuera de lo que ARCA permite. ${dateLimitsHelp(limits)}` : dateLimitsHelp(limits) || limitsError}
              fullWidth
            />
            <Button
              variant="contained"
              size="large"
              startIcon={<ReceiptLongIcon />}
              disabled={!canIssue}
              onClick={() => setConfirmOpen(true)}
            >
              Emitir Factura {plan?.letter || ''}
            </Button>
          </Stack>
        </Paper>
      </Box>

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
                <TableCell align="right">{formatMoney(lastInvoice.total_amount)}</TableCell>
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
            Se va a emitir una Factura {plan?.letter} en el punto de venta {plan?.point_of_sale}
            {branchName ? ` (${branchName})` : ''} a {plan?.receiver?.name || client?.full_name}
            {plan?.receiver?.doc_number_label ? ` (${plan.receiver.doc_type_label} ${plan.receiver.doc_number_label})` : ''}{' '}
            por {formatMoney(total)} con {vatRate.replace('.', ',')}% de IVA incluido, con fecha {formatDate(issueDate)}.
            No se descuenta de la cuenta corriente.
            {isRealVoucher(arcaStatus)
              ? ' Es un comprobante real: una vez autorizado solo se anula con nota de credito.'
              : ' Ambiente de prueba: el comprobante no tiene validez fiscal.'}
          </DialogContentText>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setConfirmOpen(false)}>Cancelar</Button>
          <Button variant="contained" onClick={issue}>Emitir</Button>
        </DialogActions>
      </Dialog>
    </Stack>
  )
}
