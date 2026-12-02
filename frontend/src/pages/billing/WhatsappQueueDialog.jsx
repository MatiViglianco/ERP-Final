import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Alert,
  Box,
  Button,
  Checkbox,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  InputAdornment,
  LinearProgress,
  MenuItem,
  Stack,
  Switch,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  ToggleButton,
  ToggleButtonGroup,
  Tooltip,
  Typography,
} from '@mui/material'
import { alpha } from '@mui/material/styles'
import WhatsAppIcon from '@mui/icons-material/WhatsApp'
import SkipNextIcon from '@mui/icons-material/SkipNext'
import SearchIcon from '@mui/icons-material/Search'
import WarningAmberIcon from '@mui/icons-material/WarningAmber'
import { formatCurrency } from './format'
import { readWhatsappOpenIn, storeWhatsappOpenIn, whatsappUrl } from '../../utils/whatsapp'

const STORAGE_PREFIX = 'wa-queue-sent-'

const SORTS = {
  consumption: { label: 'Mayor consumo del mes', compare: (a, b) => (b.month_consumption || 0) - (a.month_consumption || 0) },
  debt: { label: 'Mayor deuda', compare: (a, b) => (b.debt || 0) - (a.debt || 0) },
  name: { label: 'Nombre (A-Z)', compare: (a, b) => String(a.full_name || '').localeCompare(String(b.full_name || ''), 'es') },
}

/** Por que no se le puede mandar el resumen a un cliente ('' = se puede). */
function phoneProblem(client) {
  const digits = String(client.phone || '').replace(/\D/g, '')
  if (!digits) return 'Sin teléfono'
  if (digits.length < 10) return 'Teléfono incompleto'
  return ''
}

// Con WhatsApp Web todos los chats se abren en la misma pestana.
const WEB_TAB_NAME = 'erp-whatsapp-web'

function normalizeText(value) {
  return String(value || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
}

function todayKey() {
  return `${STORAGE_PREFIX}${new Date().toISOString().slice(0, 10)}`
}

function readSent() {
  try {
    return new Set(JSON.parse(window.localStorage.getItem(todayKey()) || '[]'))
  } catch {
    return new Set()
  }
}

function writeSent(ids) {
  try {
    window.localStorage.setItem(todayKey(), JSON.stringify(Array.from(ids)))
  } catch {
    // Sin almacenamiento local la fila sigue funcionando, solo no recuerda lo enviado.
  }
}

// Hasta el dia 10 se manda el resumen del mes anterior; despues, el del mes en curso.
function defaultMonth() {
  const now = new Date()
  const ref = now.getDate() <= 10 ? new Date(now.getFullYear(), now.getMonth() - 1, 1) : now
  return `${ref.getFullYear()}-${String(ref.getMonth() + 1).padStart(2, '0')}`
}

function monthLabel(month) {
  const [year, value] = String(month || '').split('-').map(Number)
  if (!year || !value) return ''
  return new Date(year, value - 1, 1).toLocaleDateString('es-AR', { month: 'long', year: 'numeric' })
}

/**
 * Resumen de deuda por WhatsApp para los clientes que se eligen.
 *
 * Paso 1: la lista viene ordenada por consumo del mes; se tilda a quien mandarle y se
 * marca a quien va con recargo (eso queda guardado en el cliente).
 * Paso 2: WhatsApp no deja mandar mensajes solos desde el navegador, asi que cada
 * cliente se abre con el mensaje listo y la persona toca Enviar. El mensaje del
 * siguiente se prepara antes, para que el chat se abra al instante.
 */
export default function WhatsappQueueDialog({ open, onClose, loadClients, prepareMessage, onToggleSurcharge }) {
  const [month, setMonth] = useState(defaultMonth)
  const [clients, setClients] = useState([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [checked, setChecked] = useState(new Set())
  const [phase, setPhase] = useState('select')
  const [sent, setSent] = useState(() => readSent())
  const [skipped, setSkipped] = useState(new Set())
  const [prepared, setPrepared] = useState(null)
  const [preparing, setPreparing] = useState(false)
  const [savingId, setSavingId] = useState(null)
  const [search, setSearch] = useState('')
  const [sortBy, setSortBy] = useState('consumption')
  // Clientes a los que esta vez se les manda toda la deuda y no solo lo del mes.
  const [totalIds, setTotalIds] = useState(new Set())
  const [openIn, setOpenIn] = useState(readWhatsappOpenIn)
  const preparingFor = useRef(null)

  useEffect(() => {
    if (!open) return
    setPhase('select')
    setError('')
    setSkipped(new Set())
    setSent(readSent())
    setLoading(true)
    loadClients(month)
      .then((rows) => {
        setClients(rows)
        setChecked(new Set())
        setTotalIds(new Set())
      })
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false))
  }, [open, month, loadClients])

  const visible = useMemo(() => {
    const words = normalizeText(search).split(/\s+/).filter(Boolean)
    const rows = words.length
      ? clients.filter((client) => {
        const text = normalizeText(`${client.full_name} ${client.business_name || ''} ${client.phone || ''}`)
        return words.every((word) => text.includes(word))
      })
      : clients
    return [...rows].sort(SORTS[sortBy].compare)
  }, [clients, search, sortBy])
  const blockedCount = useMemo(() => clients.filter((client) => phoneProblem(client)).length, [clients])
  const selectable = useMemo(() => visible.filter((client) => !phoneProblem(client)), [visible])
  const queue = useMemo(() => clients.filter((client) => checked.has(client.id)), [clients, checked])
  const current = useMemo(
    () => (phase === 'send' ? queue.find((client) => !sent.has(client.id) && !skipped.has(client.id)) || null : null),
    [phase, queue, sent, skipped],
  )
  const doneCount = queue.filter((client) => sent.has(client.id)).length

  const prepare = useCallback(async (client) => {
    if (!client) {
      setPrepared(null)
      return
    }
    preparingFor.current = client.id
    setPreparing(true)
    setPrepared(null)
    try {
      const result = await prepareMessage(client, { total: totalIds.has(client.id), month, monthLabel: monthLabel(month) })
      if (preparingFor.current === client.id) setPrepared({ id: client.id, ...result })
    } catch (err) {
      if (preparingFor.current === client.id) setPrepared({ id: client.id, error: err.message })
    } finally {
      if (preparingFor.current === client.id) setPreparing(false)
    }
  }, [prepareMessage, totalIds, month])

  useEffect(() => {
    if (open && phase === 'send') prepare(current)
  }, [open, phase, current, prepare])

  const toggle = (id) => setChecked((prev) => {
    const next = new Set(prev)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    return next
  })

  const toggleSurcharge = async (client, value) => {
    setSavingId(client.id)
    try {
      await onToggleSurcharge(client, value)
      setClients((rows) => rows.map((row) => (row.id === client.id ? { ...row, whatsapp_surcharge: value } : row)))
    } catch (err) {
      setError(err.message)
    } finally {
      setSavingId(null)
    }
  }

  const toggleTotal = (id) => setTotalIds((prev) => {
    const next = new Set(prev)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    return next
  })

  const markSent = (client) => {
    setSent((prev) => {
      const next = new Set(prev)
      next.add(client.id)
      writeSent(next)
      return next
    })
  }

  const changeOpenIn = (_event, value) => {
    if (!value) return
    setOpenIn(value)
    storeWhatsappOpenIn(value)
  }

  const openCurrent = () => {
    if (!current || prepared?.id !== current.id || !prepared.text) return
    const url = whatsappUrl(prepared.phone, prepared.text, openIn)
    if (openIn === 'web') {
      // Misma pestana para todos los clientes: no se juntan pestanas de WhatsApp Web.
      const tab = window.open(url, WEB_TAB_NAME)
      if (tab) tab.opener = null
    } else {
      window.open(url, '_blank', 'noopener,noreferrer')
    }
    markSent(current)
  }

  const allChecked = selectable.length > 0 && selectable.every((client) => checked.has(client.id))
  const toggleAll = () => setChecked((prev) => {
    const next = new Set(prev)
    selectable.forEach((client) => (allChecked ? next.delete(client.id) : next.add(client.id)))
    return next
  })

  return (
    <Dialog open={open} onClose={onClose} fullWidth maxWidth="md">
      <DialogTitle>Enviar resumen por WhatsApp</DialogTitle>
      <DialogContent dividers>
        {phase === 'select' && (
          <Stack spacing={2}>
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} alignItems={{ sm: 'center' }}>
              <TextField
                type="month"
                size="small"
                label="Consumo del mes"
                value={month}
                onChange={(event) => setMonth(event.target.value || defaultMonth())}
                InputLabelProps={{ shrink: true }}
              />
              <Typography variant="body2" color="text.secondary" sx={{ flexGrow: 1 }}>
                Clientes con deuda. El resumen manda lo pendiente de {monthLabel(month)}; con "Deuda total" manda toda la deuda.
              </Typography>
            </Stack>
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} alignItems={{ sm: 'center' }}>
              <TextField
                size="small"
                placeholder="Buscar cliente o teléfono"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
                sx={{ flexGrow: 1 }}
                InputProps={{ startAdornment: <InputAdornment position="start"><SearchIcon fontSize="small" /></InputAdornment> }}
                inputProps={{ 'aria-label': 'Buscar cliente' }}
              />
              <TextField
                select
                size="small"
                label="Ordenar por"
                value={sortBy}
                onChange={(event) => setSortBy(event.target.value)}
                sx={{ minWidth: 210 }}
              >
                {Object.entries(SORTS).map(([value, item]) => <MenuItem key={value} value={value}>{item.label}</MenuItem>)}
              </TextField>
              <Button size="small" onClick={toggleAll} disabled={!selectable.length}>
                {allChecked ? 'Destildar todos' : 'Tildar todos'}
              </Button>
            </Stack>
            {blockedCount > 0 && !loading && (
              <Alert severity="warning" icon={<WarningAmberIcon />}>
                {blockedCount} cliente(s) con deuda no se pueden enviar porque no tienen un teléfono válido (en naranja). Cargalo editando el cliente.
              </Alert>
            )}
            {loading && <LinearProgress />}
            {error && <Alert severity="error">{error}</Alert>}
            {!loading && !error && (
              <Box sx={{ maxHeight: 420, overflow: 'auto' }}>
                <Table size="small" stickyHeader aria-label="Clientes para enviar resumen">
                  <TableHead>
                    <TableRow>
                      <TableCell padding="checkbox" />
                      <TableCell>Cliente</TableCell>
                      <TableCell align="right">Consumo del mes</TableCell>
                      <TableCell align="right">Deuda</TableCell>
                      <TableCell align="center">
                        <Tooltip title="Tildado: manda toda la deuda. Sin tildar: solo lo pendiente del mes elegido">
                          <span>Deuda total</span>
                        </Tooltip>
                      </TableCell>
                      <TableCell align="center">
                        <Tooltip title="Tildado: importes con 10% por mora y financiacion. Sin tildar: 5% (pasa al 10% despues del dia 10)">
                          <span>Recargo 10%</span>
                        </Tooltip>
                      </TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {visible.map((client) => {
                      const problem = phoneProblem(client)
                      return (
                      <TableRow
                        key={client.id}
                        hover
                        selected={checked.has(client.id)}
                        onClick={() => !problem && toggle(client.id)}
                        sx={{
                          cursor: problem ? 'default' : 'pointer',
                          ...(problem && {
                            bgcolor: (theme) => alpha(theme.palette.warning.main, 0.16),
                            '&:hover': { bgcolor: (theme) => `${alpha(theme.palette.warning.main, 0.24)} !important` },
                            '& td:first-of-type': { boxShadow: (theme) => `inset 4px 0 0 ${theme.palette.warning.main}` },
                          }),
                        }}
                      >
                        <TableCell padding="checkbox">
                          <Checkbox
                            checked={checked.has(client.id)}
                            disabled={Boolean(problem)}
                            onClick={(event) => event.stopPropagation()}
                            onChange={() => toggle(client.id)}
                            inputProps={{ 'aria-label': `Enviar a ${client.full_name}` }}
                          />
                        </TableCell>
                        <TableCell>
                          {client.full_name}
                          {problem && (
                            <Chip
                              size="small"
                              color="warning"
                              icon={<WarningAmberIcon />}
                              label={problem}
                              sx={{ ml: 1, fontWeight: 600 }}
                            />
                          )}
                          {sent.has(client.id) && <Chip size="small" color="success" label="Enviado hoy" sx={{ ml: 1 }} />}
                        </TableCell>
                        <TableCell align="right">{formatCurrency(client.month_consumption)}</TableCell>
                        <TableCell align="right">{formatCurrency(client.debt)}</TableCell>
                        <TableCell align="center" onClick={(event) => event.stopPropagation()}>
                          <Switch
                            size="small"
                            checked={totalIds.has(client.id)}
                            disabled={Boolean(problem)}
                            onChange={() => toggleTotal(client.id)}
                            slotProps={{ input: { 'aria-label': `Deuda total para ${client.full_name}` } }}
                          />
                        </TableCell>
                        <TableCell align="center" onClick={(event) => event.stopPropagation()}>
                          <Switch
                            size="small"
                            checked={Boolean(client.whatsapp_surcharge)}
                            disabled={savingId === client.id}
                            onChange={(event) => toggleSurcharge(client, event.target.checked)}
                            slotProps={{ input: { 'aria-label': `Con recargo para ${client.full_name}` } }}
                          />
                        </TableCell>
                      </TableRow>
                      )
                    })}
                    {!visible.length && (
                      <TableRow>
                        <TableCell colSpan={6}>
                          <Typography color="text.secondary" sx={{ py: 2, textAlign: 'center' }}>
                            {clients.length ? 'Ningún cliente coincide con la búsqueda.' : 'No hay clientes con deuda.'}
                          </Typography>
                        </TableCell>
                      </TableRow>
                    )}
                  </TableBody>
                </Table>
              </Box>
            )}
          </Stack>
        )}

        {phase === 'send' && (
          <Stack spacing={2}>
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1.5} alignItems={{ sm: 'center' }}>
              <Typography variant="body2" color="text.secondary">Abrir en</Typography>
              <ToggleButtonGroup size="small" exclusive value={openIn} onChange={changeOpenIn} aria-label="Abrir WhatsApp en">
                <ToggleButton value="app">App de WhatsApp</ToggleButton>
                <ToggleButton value="web">WhatsApp Web</ToggleButton>
              </ToggleButtonGroup>
              <Typography variant="caption" color="text.secondary">
                {openIn === 'web'
                  ? 'Cada chat se abre en la misma pestaña de WhatsApp Web.'
                  : 'Abre la app instalada (en la PC el navegador pregunta si abrirla).'}
              </Typography>
            </Stack>
            <Box>
              <Stack direction="row" justifyContent="space-between" sx={{ mb: 0.5 }}>
                <Typography variant="caption">Enviados: {doneCount} de {queue.length}</Typography>
              </Stack>
              <LinearProgress variant="determinate" value={queue.length ? (doneCount / queue.length) * 100 : 0} color="success" />
            </Box>
            {current ? (
              <Box sx={{ p: 2, border: 1, borderColor: 'divider', borderRadius: 2 }}>
                <Typography fontWeight={700}>{current.full_name}</Typography>
                <Typography variant="body2" color="text.secondary">
                  Debe {formatCurrency(current.debt)} · {current.phone}
                  {current.whatsapp_surcharge ? ' · recargo 10%' : ' · recargo 5%'}
                </Typography>
                {prepared?.id === current.id && prepared.text && (
                  <Typography variant="body2" sx={{ mt: 0.5 }}>
                    Resumen: {prepared.scope === 'month' ? `compras de ${monthLabel(month)}` : 'deuda total'} por{' '}
                    {formatCurrency(prepared.amount)} (sin recargo)
                    {prepared.fellBackToTotal ? `. No tiene pendientes de ${monthLabel(month)}, va la deuda total.` : ''}
                  </Typography>
                )}
                {prepared?.id === current.id && prepared.error && (
                  <Alert severity="warning" sx={{ mt: 1 }}>{prepared.error}</Alert>
                )}
                <Stack direction="row" spacing={1} sx={{ mt: 2 }}>
                  <Button
                    variant="contained"
                    color="success"
                    startIcon={<WhatsAppIcon />}
                    onClick={openCurrent}
                    disabled={preparing || !prepared?.text || prepared.id !== current.id}
                  >
                    {preparing ? 'Preparando mensaje...' : `Abrir WhatsApp de ${current.first_name || current.full_name}`}
                  </Button>
                  <Button startIcon={<SkipNextIcon />} onClick={() => setSkipped((prev) => new Set(prev).add(current.id))}>
                    Saltar
                  </Button>
                </Stack>
              </Box>
            ) : (
              <Alert severity="success">Listo: no quedan clientes por enviar.</Alert>
            )}
          </Stack>
        )}
      </DialogContent>
      <DialogActions>
        {phase === 'send' && <Button onClick={() => setPhase('select')}>Volver a la lista</Button>}
        <Box sx={{ flexGrow: 1 }} />
        <Button onClick={onClose}>Cerrar</Button>
        {phase === 'select' && (
          <Button
            variant="contained"
            color="success"
            startIcon={<WhatsAppIcon />}
            disabled={!checked.size}
            onClick={() => {
              // Lo tildado se manda aunque ya se haya enviado antes en el dia.
              setSent((prev) => {
                const next = new Set(prev)
                checked.forEach((id) => next.delete(id))
                writeSent(next)
                return next
              })
              setSkipped(new Set())
              setPhase('send')
            }}
          >
            Enviar a {checked.size}
          </Button>
        )}
      </DialogActions>
    </Dialog>
  )
}
