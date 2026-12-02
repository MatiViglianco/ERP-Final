import React, { useState } from 'react'
import {
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
  Stack,
  TextField,
} from '@mui/material'
import PictureAsPdfIcon from '@mui/icons-material/PictureAsPdf'
import EmailIcon from '@mui/icons-material/Email'
import WhatsAppIcon from '@mui/icons-material/WhatsApp'
import { API_BASE } from '../../config'
import { formatVoucher } from './format'
import { whatsappUrl } from '../../utils/whatsapp'

const API_INVOICE_PDF = (id) => `${API_BASE}/billing/invoices/${id}/pdf/`
const API_INVOICE_EMAIL = (id) => `${API_BASE}/billing/invoices/${id}/send-email/`
const API_INVOICE_WHATSAPP = (id) => `${API_BASE}/billing/invoices/${id}/whatsapp/`

/** PDF, correo y WhatsApp de un comprobante autorizado. */
export default function InvoiceSendActions({ invoice, authFetch, notify, onSent, size = 'small' }) {
  const [busy, setBusy] = useState('')
  const [emailOpen, setEmailOpen] = useState(false)
  const [emailTo, setEmailTo] = useState('')

  if (!invoice?.cae || !['authorized', 'cancelled'].includes(invoice.status)) return null

  const downloadPdf = async () => {
    setBusy('pdf')
    try {
      const resp = await authFetch(`${API_INVOICE_PDF(invoice.id)}?download=1`)
      if (!resp.ok) {
        const data = await resp.json().catch(() => ({}))
        throw new Error(data.detail || 'No se pudo generar el PDF')
      }
      const blob = await resp.blob()
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `${formatVoucher(invoice).replace(/\s+/g, '_')}.pdf`
      document.body.appendChild(link)
      link.click()
      link.remove()
      URL.revokeObjectURL(url)
    } catch (err) {
      notify('error', err.message)
    } finally {
      setBusy('')
    }
  }

  const openEmail = () => {
    setEmailTo(invoice.receiver?.email || '')
    setEmailOpen(true)
  }

  const sendEmail = async () => {
    setEmailOpen(false)
    setBusy('email')
    try {
      const resp = await authFetch(API_INVOICE_EMAIL(invoice.id), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ to: emailTo.trim() }),
      })
      const data = await resp.json()
      if (!resp.ok) throw new Error(data.detail || 'No se pudo enviar el correo')
      notify('success', `${formatVoucher(invoice)} enviada a ${data.to}`)
      onSent?.(data.invoice)
    } catch (err) {
      notify('error', err.message)
    } finally {
      setBusy('')
    }
  }

  const sendWhatsapp = async () => {
    // La ventana se abre ya (dentro del clic) para que el navegador no la bloquee.
    const win = window.open('', '_blank')
    setBusy('whatsapp')
    try {
      const resp = await authFetch(API_INVOICE_WHATSAPP(invoice.id), { method: 'POST' })
      const data = await resp.json()
      if (!resp.ok) throw new Error(data.detail || 'No se pudo preparar el mensaje')
      const url = whatsappUrl(data.phone, data.text)
      if (win) win.location.href = url
      else window.location.href = url
      onSent?.()
    } catch (err) {
      win?.close()
      notify('error', err.message)
    } finally {
      setBusy('')
    }
  }

  return (
    <>
      <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
        <Button size={size} variant="outlined" startIcon={<PictureAsPdfIcon />} onClick={downloadPdf} disabled={Boolean(busy)}>
          {busy === 'pdf' ? 'Generando...' : 'PDF'}
        </Button>
        <Button size={size} variant="outlined" startIcon={<EmailIcon />} onClick={openEmail} disabled={Boolean(busy)}>
          {busy === 'email' ? 'Enviando...' : 'Correo'}
        </Button>
        <Button
          size={size}
          variant="outlined"
          color="success"
          startIcon={<WhatsAppIcon />}
          onClick={sendWhatsapp}
          disabled={Boolean(busy)}
        >
          WhatsApp
        </Button>
      </Stack>

      <Dialog open={emailOpen} onClose={() => setEmailOpen(false)} fullWidth maxWidth="xs">
        <DialogTitle>Enviar {formatVoucher(invoice)}</DialogTitle>
        <DialogContent>
          <DialogContentText sx={{ mb: 2 }}>Se envía el PDF adjunto a este correo.</DialogContentText>
          <TextField
            autoFocus
            fullWidth
            type="email"
            label="Correo del cliente"
            value={emailTo}
            onChange={(event) => setEmailTo(event.target.value)}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setEmailOpen(false)}>Cancelar</Button>
          <Button variant="contained" onClick={sendEmail} disabled={!emailTo.trim()}>Enviar</Button>
        </DialogActions>
      </Dialog>
    </>
  )
}
