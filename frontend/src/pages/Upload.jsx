import React, { useMemo, useState } from 'react'
import { Container, Box, Card, CardContent, Typography, TextField, FormControlLabel, Checkbox, LinearProgress, Alert, Button, FormControl, InputLabel, Select, MenuItem, Stack } from '@mui/material'
import { useNavigate } from 'react-router-dom'
import { useAuth } from '../context/AuthContext.jsx'
import { API_BASE } from '../config'
import useBranches from '../hooks/useBranches.js'
import { formatMoney } from './billing/format.js'

const API_UPLOAD = `${API_BASE}/upload/`
const API_BANK_UPLOAD = `${API_BASE}/bank/upload/`
const API_ACCOUNT_UPLOAD = `${API_BASE}/accounts/upload/`
const API_POS_UPLOAD = `${API_BASE}/billing/pos/import/`

function PosImportResult({ name, data, error, onAssign }) {
  if (error) return <Alert severity="error">{name}: {error}</Alert>
  const unassigned = data.unassigned_terminals || []
  const refunded = data.refunded_after_invoice || []
  return (
    <Alert
      severity={unassigned.length || refunded.length ? 'warning' : 'success'}
      action={unassigned.length ? <Button color="inherit" size="small" onClick={onAssign}>Asignar local</Button> : null}
    >
      {data.provider === 'clover' ? 'Clover' : 'Getnet'}: {data.created} nuevos, {data.updated} actualizados.
      {data.terminals.map((terminal) => (
        <div key={terminal.id}>
          {terminal.code} · {terminal.branch?.name || 'sin sucursal'}: {terminal.rows} cobros por {formatMoney(terminal.gross_total)}
        </div>
      ))}
      {unassigned.length > 0 && <div>Elegi el local de la terminal nueva para poder facturar sus cobros.</div>}
      {refunded.length > 0 && (
        <div>Con devolucion y ya facturados, hace la nota de credito: {refunded.join(', ')}</div>
      )}
    </Alert>
  )
}

export default function UploadPage() {
  const today = useMemo(() => new Date().toISOString().split('T')[0], [])
  const [file, setFile] = useState(null)
  const [fechaDesde, setFechaDesde] = useState(today)
  const [fechaHasta, setFechaHasta] = useState(today)
  const [variosDias, setVariosDias] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const [bankFiles, setBankFiles] = useState([])
  const [bankType, setBankType] = useState('santander')
  const [bankLoading, setBankLoading] = useState(false)
  const [bankError, setBankError] = useState('')
  const [bankResult, setBankResult] = useState(null)

  const [posFiles, setPosFiles] = useState([])
  const [posLoading, setPosLoading] = useState(false)
  const [posError, setPosError] = useState('')
  const [posResults, setPosResults] = useState([])

  const [accountFile, setAccountFile] = useState(null)
  const [accountLoading, setAccountLoading] = useState(false)
  const [accountError, setAccountError] = useState('')
  const [selectedBranchId, setSelectedBranchId] = useState('')

  const navigate = useNavigate()
  const { authFetch } = useAuth()
  const { branches, branchesError } = useBranches(authFetch)
  const buildFormData = (overwrite = false) => {
    if (!file) {
      setError('Selecciona un archivo CSV de la balanza.')
      return null
    }
    const form = new FormData()
    form.append('file', file)
    if (selectedBranchId) form.append('branch_id', selectedBranchId)

    if (!variosDias) {
      if (!fechaDesde) {
        setError('Selecciona la fecha del archivo (un solo dia).')
        return null
      }
      form.append('fecha', fechaDesde)
    } else {
      if (!fechaDesde || !fechaHasta) {
        setError('Completa las fechas Desde y Hasta para varios dias.')
        return null
      }
      form.append('fecha_desde', fechaDesde)
      form.append('fecha_hasta', fechaHasta)
    }

    if (overwrite) {
      form.append('overwrite', '1')
    }

    return form
  }

  const submitUpload = async ({ overwrite = false } = {}) => {
    setError('')
    const form = buildFormData(overwrite)
    if (!form) return

    setLoading(true)
    try {
      const resp = await authFetch(API_UPLOAD, { method: 'POST', body: form })
      let data = {}
      try {
        data = await resp.json()
      } catch (_) {}

      if (!resp.ok) {
        if (resp.status === 409 && data?.requires_overwrite && !overwrite) {
          const confirmed = window.confirm(data.detail || 'Ya existen datos para ese periodo. Sobrescribirlos?')
          if (confirmed) {
            await submitUpload({ overwrite: true })
          } else {
            setError('Carga cancelada por el usuario.')
          }
          return
        }
        throw new Error(data?.detail || 'Error de servidor')
      }

      const startDate = fechaDesde
      const endDate = variosDias ? fechaHasta : fechaDesde
      const params = new URLSearchParams()
      if (data.batch_id) params.set('batch_id', data.batch_id)
      if (selectedBranchId) params.set('branch_id', selectedBranchId)
      if (startDate) params.set('fecha_desde', startDate)
      if (endDate) params.set('fecha_hasta', endDate)
      params.set('range', 'day')
      if (variosDias && endDate && startDate && endDate !== startDate) {
        params.set('multi', '1')
      }
      navigate(`/balanza?${params.toString()}`)
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }

  const onUpload = (e) => {
    e.preventDefault()
    submitUpload()
  }

  const submitBankUpload = async ({ overwrite = false } = {}) => {
    setBankError('')
    setBankResult(null)
    if (!bankFiles.length) {
      setBankError('Selecciona el archivo bancario')
      return
    }
    const form = new FormData()
    bankFiles.forEach((bankFile) => form.append('file', bankFile))
    form.append('bank', bankType)
    if (overwrite) form.append('overwrite', '1')

    setBankLoading(true)
    try {
      const resp = await authFetch(API_BANK_UPLOAD, { method: 'POST', body: form })
      let data = {}
      try { data = await resp.json() } catch (_) {}
      if (!resp.ok) {
        if (resp.status === 409 && data?.requires_overwrite && !overwrite) {
          const confirmed = window.confirm(data.detail || 'Ya existen movimientos para esas fechas. Sobrescribirlos?')
          if (confirmed) {
            await submitBankUpload({ overwrite: true })
          } else {
            setBankError('Carga cancelada por el usuario.')
          }
          return
        }
        throw new Error(data?.detail || 'Error al cargar los movimientos')
      }
      setBankResult({ ...(data.summary || {}), detail: data.detail })
    } catch (err) {
      setBankError(err.message)
    } finally {
      setBankLoading(false)
    }
  }

  const onBankUpload = (e) => {
    e.preventDefault()
    submitBankUpload()
  }

  // Cada comercio de Clover exporta su propio archivo: se suben juntos y se informan por separado.
  const submitPosUpload = async (event) => {
    event.preventDefault()
    setPosError('')
    setPosResults([])
    if (!posFiles.length) {
      setPosError('Selecciona los CSV exportados desde el portal de Clover')
      return
    }
    setPosLoading(true)
    const results = []
    for (const posFile of posFiles) {
      try {
        const form = new FormData()
        form.append('file', posFile)
        const resp = await authFetch(API_POS_UPLOAD, { method: 'POST', body: form })
        const data = await resp.json().catch(() => ({}))
        if (!resp.ok) throw new Error(data?.detail || 'No se pudo importar el archivo')
        results.push({ name: posFile.name, data })
      } catch (err) {
        results.push({ name: posFile.name, error: err.message })
      }
    }
    setPosResults(results)
    setPosLoading(false)
  }

  const submitAccountUpload = async () => {
    setAccountError('')
    if (!accountFile) {
      setAccountError('Selecciona el archivo JSON de cuentas corrientes')
      return
    }
    const form = new FormData()
    form.append('file', accountFile)
    if (selectedBranchId) form.append('branch_id', selectedBranchId)
    setAccountLoading(true)
    try {
      const resp = await authFetch(API_ACCOUNT_UPLOAD, { method: 'POST', body: form })
      const data = await resp.json().catch(() => ({}))
      if (!resp.ok) {
        throw new Error(data?.detail || 'No se pudo procesar el archivo')
      }
      setAccountError('')
      navigate(selectedBranchId ? `/cuentas?branch_id=${selectedBranchId}` : '/cuentas')
    } catch (err) {
      setAccountError(err.message)
    } finally {
      setAccountLoading(false)
    }
  }

  return (
    <Container maxWidth="lg" sx={{ py: 4 }}>
      <Typography variant="h4" gutterBottom>Cargar datos</Typography>
      <Stack spacing={3}>
        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom>Ventas (balanza)</Typography>
            <Box component="form" onSubmit={onUpload} sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <FormControl fullWidth>
                <InputLabel id="branch-select">Sucursal</InputLabel>
                <Select labelId="branch-select" label="Sucursal" value={selectedBranchId} onChange={(e) => setSelectedBranchId(e.target.value)}>
                  <MenuItem value="">Sin sucursal</MenuItem>
                  {branches.map((branch) => (
                    <MenuItem key={branch.id} value={String(branch.id)}>{branch.name}</MenuItem>
                  ))}
                </Select>
              </FormControl>
              {branchesError && <Alert severity="warning">{branchesError}</Alert>}
              <input type="file" accept=".csv,text/csv" onChange={(e) => setFile(e.target.files?.[0] || null)} />
              <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: variosDias ? '1fr 1fr' : '1fr' }, gap: 2 }}>
                <TextField type="date" fullWidth label="Desde" InputLabelProps={{ shrink: true }} value={fechaDesde} onChange={(e) => setFechaDesde(e.target.value)} />
                {variosDias && (
                  <TextField type="date" fullWidth label="Hasta" InputLabelProps={{ shrink: true }} value={fechaHasta} onChange={(e) => setFechaHasta(e.target.value)} />
                )}
              </Box>
              <FormControlLabel control={<Checkbox checked={variosDias} onChange={(e) => setVariosDias(e.target.checked)} />} label="Varios dias" />
              <Box>
                <Button type="submit" variant="contained" disabled={loading}>Subir ventas</Button>
              </Box>
              {loading && <LinearProgress />}
              {error && <Alert severity="error">{error}</Alert>}
            </Box>
          </CardContent>
        </Card>

        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom>Cobros con posnet (Clover o Getnet)</Typography>
            <Box component="form" onSubmit={submitPosUpload} sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <Typography variant="body2" color="text.secondary">
                En Clover: Actividad de ventas, Transacciones, elegi las fechas y 900 resultados por pagina, y toca Exportar
                pagos desde esta pagina. Hacelo en cada comercio y subi los dos archivos juntos: el local se reconoce por la
                terminal. Volver a subir un archivo actualiza los cobros sin duplicarlos.
              </Typography>
              <input
                data-testid="pos-csv-input"
                type="file"
                multiple
                accept=".csv,text/csv"
                onChange={(event) => { setPosFiles(Array.from(event.target.files || [])); setPosResults([]) }}
              />
              <Box>
                <Button type="submit" variant="contained" disabled={posLoading}>
                  {posLoading ? 'Procesando...' : 'Subir cobros'}
                </Button>
              </Box>
              {posLoading && <LinearProgress />}
              {posError && <Alert severity="error">{posError}</Alert>}
              {posResults.map(({ name, data, error: fileError }) => (
                <PosImportResult
                  key={name}
                  name={name}
                  data={data}
                  error={fileError}
                  onAssign={() => navigate('/facturacion', { state: { tab: 'terminales' } })}
                />
              ))}
            </Box>
          </CardContent>
        </Card>

        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom>Movimientos bancarios</Typography>
            <Box component="form" onSubmit={onBankUpload} sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
              <FormControl fullWidth>
                <InputLabel id="bank-type">Banco</InputLabel>
                <Select labelId="bank-type" label="Banco" value={bankType} onChange={(e) => setBankType(e.target.value)}>
                  <MenuItem value="santander">Santander (CSV)</MenuItem>
                  <MenuItem value="bancon">Bancon (CSV/XLS)</MenuItem>
                </Select>
              </FormControl>
              <Typography variant="body2" color="text.secondary">
                Podes seleccionar varios archivos del mismo banco (por ejemplo, el mes partido en quincenas). Los movimientos repetidos entre archivos o ya cargados se omiten.
              </Typography>
              <input
                data-testid="bank-file-input"
                type="file"
                multiple
                accept=".csv,.xls,.xlsx"
                onChange={(e) => { setBankFiles(Array.from(e.target.files || [])); setBankResult(null) }}
              />
              {bankFiles.length > 1 && (
                <Typography variant="body2">{bankFiles.length} archivos: {bankFiles.map((bankFile) => bankFile.name).join(', ')}</Typography>
              )}
              <Box>
                <Button type="submit" variant="outlined" disabled={bankLoading}>Subir movimientos</Button>
              </Box>
              {bankLoading && <LinearProgress />}
              {bankError && <Alert severity="error">{bankError}</Alert>}
              {bankResult && (
                <Alert
                  severity={bankResult.movimientos ? 'success' : 'info'}
                  action={<Button color="inherit" size="small" onClick={() => navigate(`/bancos?bank=${bankType}`)}>Ver movimientos</Button>}
                >
                  {bankResult.movimientos
                    ? `Se cargaron ${bankResult.movimientos} movimientos nuevos (${bankResult.desde} a ${bankResult.hasta}).`
                    : (bankResult.detail || 'No se encontraron movimientos nuevos.')}
                  {bankResult.solapados_entre_archivos ? ` ${bankResult.solapados_entre_archivos} repetidos entre archivos.` : ''}
                  {bankResult.duplicados ? ` ${bankResult.duplicados} ya estaban cargados.` : ''}
                </Alert>
              )}
            </Box>
          </CardContent>
        </Card>

        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom>Cuentas corrientes (JSON)</Typography>
            <Stack spacing={2}>
              <FormControl fullWidth>
                <InputLabel id="account-branch-select">Sucursal</InputLabel>
                <Select labelId="account-branch-select" label="Sucursal" value={selectedBranchId} onChange={(e) => setSelectedBranchId(e.target.value)}>
                  <MenuItem value="">Sin sucursal</MenuItem>
                  {branches.map((branch) => (
                    <MenuItem key={branch.id} value={String(branch.id)}>{branch.name}</MenuItem>
                  ))}
                </Select>
              </FormControl>
              <Typography variant="body2" color="text.secondary">
                Sube el archivo JSON exportado de Carnicuenta (hasta 50.000 registros).
              </Typography>
              <input type="file" accept="application/json,.json" onChange={(e) => setAccountFile(e.target.files?.[0] || null)} />
              <Box>
                <Button variant="contained" color="secondary" disabled={accountLoading} onClick={submitAccountUpload}>
                  {accountLoading ? 'Procesando...' : 'Subir cuentas corrientes'}
                </Button>
              </Box>
              {accountLoading && <LinearProgress />}
              {accountError && <Alert severity="error">{accountError}</Alert>}
            </Stack>
          </CardContent>
        </Card>
      </Stack>
    </Container>
  )
}
