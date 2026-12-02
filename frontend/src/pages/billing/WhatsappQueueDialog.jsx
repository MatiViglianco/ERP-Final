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
  LinearProgress,
  Stack,
  Switch,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Tooltip,
  Typography,
} from '@mui/material'
import WhatsAppIcon from '@mui/icons-material/WhatsApp'
import SkipNextIcon from '@mui/icons-material/SkipNext'
import { formatCurrency } from './format'

const STORAGE_PREFIX = 'wa-queue-sent-'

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
      })
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false))
  }, [open, month, loadClients])

  const selectable = useMemo(() => clients.filter((client) => client.phone), [clients])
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
      const url = await prepareMessage(client)
      if (preparingFor.current === client.id) setPrepared({ id: client.id, url })
    } catch (err) {
      if (preparingFor.current === client.id) setPrepared({ id: client.id, error: err.message })
    } finally {
      if (preparingFor.current === client.id) setPreparing(false)
    }
  }, [prepareMessage])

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

  const markSent = (client) => {
    setSent((prev) => {
      const next = new Set(prev)
      next.add(client.id)
      writeSent(next)
      return next
    })
  }

  const openCurrent = () => {
    if (!current || prepared?.id !== current.id || !prepared.url) return
    window.open(prepared.url, '_blank', 'noopener,noreferrer')
    markSent(current)
  }

  const allChecked = selectable.length > 0 && selectable.every((client) => checked.has(client.id))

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
                Clientes con deuda, de mayor a menor consumo en {monthLabel(month)}. Tildá a quién mandarle.
              </Typography>
              <Button size="small" onClick={() => setChecked(allChecked ? new Set() : new Set(selectable.map((c) => c.id)))}>
                {allChecked ? 'Destildar todos' : 'Tildar todos'}
              </Button>
            </Stack>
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
                        <Tooltip title="Tildado: importes con 10% por mora y financiacion. Sin tildar: 5% (pasa al 10% despues del dia 10)">
                          <span>Recargo 10%</span>
                        </Tooltip>
                      </TableCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {clients.map((client) => (
                      <TableRow
                        key={client.id}
                        hover
                        selected={checked.has(client.id)}
                        onClick={() => client.phone && toggle(client.id)}
                        sx={{ cursor: client.phone ? 'pointer' : 'default' }}
                      >
                        <TableCell padding="checkbox">
                          <Checkbox
                            checked={checked.has(client.id)}
                            disabled={!client.phone}
                            onClick={(event) => event.stopPropagation()}
                            onChange={() => toggle(client.id)}
                            inputProps={{ 'aria-label': `Enviar a ${client.full_name}` }}
                          />
                        </TableCell>
                        <TableCell>
                          {client.full_name}
                          {!client.phone && (
                            <Typography variant="caption" color="text.secondary" component="div">Sin teléfono</Typography>
                          )}
                          {sent.has(client.id) && <Chip size="small" color="success" label="Enviado hoy" sx={{ ml: 1 }} />}
                        </TableCell>
                        <TableCell align="right">{formatCurrency(client.month_consumption)}</TableCell>
                        <TableCell align="right">{formatCurrency(client.debt)}</TableCell>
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
                    ))}
                    {!clients.length && (
                      <TableRow>
                        <TableCell colSpan={5}>
                          <Typography color="text.secondary" sx={{ py: 2, textAlign: 'center' }}>
                            No hay clientes con deuda.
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
                {prepared?.id === current.id && prepared.error && (
                  <Alert severity="warning" sx={{ mt: 1 }}>{prepared.error}</Alert>
                )}
                <Stack direction="row" spacing={1} sx={{ mt: 2 }}>
                  <Button
                    variant="contained"
                    color="success"
                    startIcon={<WhatsAppIcon />}
                    onClick={openCurrent}
                    disabled={preparing || !prepared?.url || prepared.id !== current.id}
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
