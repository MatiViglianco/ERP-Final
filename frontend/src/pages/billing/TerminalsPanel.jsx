import React, { useEffect, useState } from 'react'
import {
  Box,
  Button,
  FormControl,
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
import { API_BASE } from '../../config'
import { formatDate } from './format'

const API_GETNET_TERMINAL = (id) => `${API_BASE}/billing/getnet/terminals/${id}/`
const API_BRANCH = (id) => `${API_BASE}/branches/${id}/`

function BranchPointOfSaleRow({ branch, authFetch, notify, busy, setBusy, onSaved }) {
  const [pointOfSale, setPointOfSale] = useState(branch.point_of_sale ? String(branch.point_of_sale) : '')
  const [address, setAddress] = useState(branch.fiscal_address || '')

  useEffect(() => {
    setPointOfSale(branch.point_of_sale ? String(branch.point_of_sale) : '')
    setAddress(branch.fiscal_address || '')
  }, [branch.point_of_sale, branch.fiscal_address])

  const dirty = pointOfSale !== (branch.point_of_sale ? String(branch.point_of_sale) : '')
    || address.trim() !== (branch.fiscal_address || '')
  const invalid = pointOfSale !== '' && !(Number.parseInt(pointOfSale, 10) >= 1)

  const save = async () => {
    setBusy(true)
    try {
      const resp = await authFetch(API_BRANCH(branch.id), {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ point_of_sale: pointOfSale || null, fiscal_address: address }),
      })
      const data = await resp.json()
      if (!resp.ok) throw new Error(data.detail || 'No se pudo guardar la sucursal')
      notify('success', `${data.name}: punto de venta ${data.point_of_sale || 'sin cargar'}`)
      onSaved()
    } catch (err) {
      notify('error', err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <TableRow>
      <TableCell sx={{ whiteSpace: 'nowrap' }}>{branch.name}</TableCell>
      <TableCell sx={{ width: 140 }}>
        <TextField
          size="small"
          value={pointOfSale}
          onChange={(event) => setPointOfSale(event.target.value.replace(/\D/g, ''))}
          error={invalid}
          inputProps={{ inputMode: 'numeric', maxLength: 5, 'aria-label': `Punto de venta ${branch.name}` }}
        />
      </TableCell>
      <TableCell>
        <TextField
          size="small"
          fullWidth
          value={address}
          placeholder="El de la configuracion general"
          onChange={(event) => setAddress(event.target.value)}
          inputProps={{ maxLength: 255, 'aria-label': `Domicilio comercial ${branch.name}` }}
        />
      </TableCell>
      <TableCell sx={{ width: 100 }}>
        <Button size="small" variant="outlined" disabled={busy || !dirty || invalid} onClick={save}>Guardar</Button>
      </TableCell>
    </TableRow>
  )
}

export default function TerminalsPanel({ terminals, branches, authFetch, onDone, onBranchesChanged, notify, busy, setBusy }) {
  const updateBranch = async (terminalId, branchId) => {
    setBusy(true)
    try {
      const resp = await authFetch(API_GETNET_TERMINAL(terminalId), {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ branch_id: branchId || null }),
      })
      const data = await resp.json()
      if (!resp.ok) throw new Error(data.detail || 'No se pudo asignar la sucursal')
      notify('success', `Terminal ${data.code} asignada a ${data.branch?.name || 'sin sucursal'}`)
      await onDone()
    } catch (err) {
      notify('error', err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Stack spacing={3}>
      <Paper variant="outlined" sx={{ p: 2 }}>
        <Typography variant="subtitle2" fontWeight={700}>Punto de venta de cada local</Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
          Cada sucursal factura todo (consumidor final y clientes) con su punto de venta de ARCA, el que esta dado de
          alta con su domicilio. Asi el numero de la factura dice de que local es. El domicilio se imprime en sus facturas.
        </Typography>
        <Box sx={{ overflowX: 'auto' }}>
          <Table size="small" aria-label="Punto de venta por sucursal">
            <TableHead>
              <TableRow>
                <TableCell>Sucursal</TableCell>
                <TableCell>Punto de venta</TableCell>
                <TableCell>Domicilio comercial</TableCell>
                <TableCell />
              </TableRow>
            </TableHead>
            <TableBody>
              {branches.map((branch) => (
                <BranchPointOfSaleRow
                  key={branch.id}
                  branch={branch}
                  authFetch={authFetch}
                  notify={notify}
                  busy={busy}
                  setBusy={setBusy}
                  onSaved={() => onBranchesChanged?.()}
                />
              ))}
            </TableBody>
          </Table>
        </Box>
      </Paper>

      <Stack spacing={2}>
        <Typography variant="body2" color="text.secondary">
          Cada codigo POS se vincula a una sucursal y conserva esa asignacion en futuras importaciones. Sus cupones se
          facturan con el punto de venta de esa sucursal.
        </Typography>
        <Table size="small" aria-label="Terminales Getnet">
          <TableHead>
            <TableRow>
              <TableCell>Terminal</TableCell>
              <TableCell>Establecimiento</TableCell>
              <TableCell sx={{ display: { xs: 'none', md: 'table-cell' } }}>Ultima importacion</TableCell>
              <TableCell>Sucursal</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {terminals.map((terminal) => (
              <TableRow key={terminal.id}>
                <TableCell>{terminal.code}</TableCell>
                <TableCell>{terminal.establishment_name || terminal.establishment_number || '-'}</TableCell>
                <TableCell sx={{ display: { xs: 'none', md: 'table-cell' } }}>{formatDate(terminal.last_seen_at)}</TableCell>
                <TableCell sx={{ minWidth: 220 }}>
                  <FormControl fullWidth size="small">
                    <Select
                      inputProps={{ 'aria-label': `Sucursal terminal ${terminal.code}` }}
                      value={terminal.branch?.id && branches.some((branch) => branch.id === terminal.branch.id)
                        ? String(terminal.branch.id)
                        : ''}
                      disabled={busy}
                      onChange={(event) => updateBranch(terminal.id, event.target.value)}
                    >
                      <MenuItem value="">Sin sucursal</MenuItem>
                      {branches.map((branch) => (
                        <MenuItem key={branch.id} value={String(branch.id)}>
                          {branch.name}{branch.point_of_sale ? ` · PV ${branch.point_of_sale}` : ''}
                        </MenuItem>
                      ))}
                    </Select>
                  </FormControl>
                </TableCell>
              </TableRow>
            ))}
            {!terminals.length && (
              <TableRow>
                <TableCell colSpan={4}>
                  <Box sx={{ py: 4, textAlign: 'center' }}>
                    <Typography color="text.secondary">Todavia no se importaron terminales Getnet.</Typography>
                  </Box>
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </Stack>
    </Stack>
  )
}
