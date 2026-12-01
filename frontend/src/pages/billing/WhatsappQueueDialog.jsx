import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Alert,
  Box,
  Button,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  LinearProgress,
  List,
  ListItem,
  ListItemText,
  Stack,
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

/**
 * Envia uno tras otro el mensaje de deuda a cada cliente por WhatsApp.
 *
 * WhatsApp no deja mandar mensajes solos desde el navegador: cada cliente se abre con
 * el mensaje listo y la persona toca Enviar. El mensaje del siguiente se prepara antes
 * de que toque el boton, asi el chat se abre al instante (sin que el navegador lo
 * bloquee como popup).
 */
export default function WhatsappQueueDialog({ open, onClose, loadClients, prepareMessage }) {
  const [clients, setClients] = useState([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [sent, setSent] = useState(() => readSent())
  const [skipped, setSkipped] = useState(new Set())
  const [prepared, setPrepared] = useState(null)
  const [preparing, setPreparing] = useState(false)
  const preparingFor = useRef(null)

  useEffect(() => {
    if (!open) return
    setError('')
    setSkipped(new Set())
    setSent(readSent())
    setLoading(true)
    loadClients()
      .then((rows) => setClients(rows))
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false))
  }, [open, loadClients])

  const withPhone = useMemo(() => clients.filter((client) => client.phone), [clients])
  const withoutPhone = clients.length - withPhone.length
  const current = useMemo(
    () => withPhone.find((client) => !sent.has(client.id) && !skipped.has(client.id)) || null,
    [withPhone, sent, skipped],
  )
  const doneCount = withPhone.filter((client) => sent.has(client.id)).length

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
    if (open) prepare(current)
  }, [open, current, prepare])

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

  const skipCurrent = () => {
    if (!current) return
    setSkipped((prev) => new Set(prev).add(current.id))
  }

  const resetToday = () => {
    writeSent(new Set())
    setSent(new Set())
    setSkipped(new Set())
  }

  const progress = withPhone.length ? (doneCount / withPhone.length) * 100 : 0

  return (
    <Dialog open={open} onClose={onClose} fullWidth maxWidth="sm">
      <DialogTitle>Enviar deudas por WhatsApp</DialogTitle>
      <DialogContent dividers>
        <Stack spacing={2}>
          {loading && <LinearProgress />}
          {error && <Alert severity="error">{error}</Alert>}
          {!loading && !error && (
            <>
              <Typography variant="body2" color="text.secondary">
                {withPhone.length} cliente(s) con deuda y teléfono
                {withoutPhone ? ` · ${withoutPhone} sin teléfono (no se pueden enviar)` : ''}.
                Cada botón abre el chat con el mensaje listo; en WhatsApp tocás Enviar y volvés acá para el siguiente.
              </Typography>
              <Box>
                <Stack direction="row" justifyContent="space-between" sx={{ mb: 0.5 }}>
                  <Typography variant="caption">Enviados hoy: {doneCount} de {withPhone.length}</Typography>
                  {doneCount > 0 && (
                    <Button size="small" onClick={resetToday} sx={{ p: 0, minWidth: 0 }}>Empezar de nuevo</Button>
                  )}
                </Stack>
                <LinearProgress variant="determinate" value={progress} color="success" />
              </Box>

              {current ? (
                <Box sx={{ p: 2, border: 1, borderColor: 'divider', borderRadius: 2 }}>
                  <Typography fontWeight={700}>{current.full_name}</Typography>
                  <Typography variant="body2" color="text.secondary">
                    Debe {formatCurrency(current.debt)} · {current.phone}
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
                    <Button startIcon={<SkipNextIcon />} onClick={skipCurrent}>Saltar</Button>
                  </Stack>
                </Box>
              ) : (
                withPhone.length > 0 && <Alert severity="success">Listo: no quedan clientes por enviar.</Alert>
              )}

              <List dense sx={{ maxHeight: 260, overflow: 'auto' }}>
                {withPhone.map((client) => (
                  <ListItem
                    key={client.id}
                    secondaryAction={
                      sent.has(client.id)
                        ? <Chip size="small" color="success" label="Enviado" />
                        : skipped.has(client.id)
                          ? <Chip size="small" label="Salteado" />
                          : current?.id === client.id ? <Chip size="small" color="primary" label="Ahora" /> : null
                    }
                  >
                    <ListItemText primary={client.full_name} secondary={formatCurrency(client.debt)} />
                  </ListItem>
                ))}
              </List>
            </>
          )}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cerrar</Button>
      </DialogActions>
    </Dialog>
  )
}
