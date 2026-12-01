import { useEffect, useState } from 'react'
import { API_BASE } from '../../config'
import { formatDate } from './format'

const API_DATE_LIMITS = `${API_BASE}/billing/arca/date-limits/`

/**
 * Rango de fechas que ARCA acepta hoy para facturar en un punto de venta y tipo:
 * hasta 5 dias atras y nunca antes del ultimo comprobante emitido.
 */
export default function useDateLimits(authFetch, pointOfSale, voucherType, refreshKey = 0) {
  const [limits, setLimits] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!pointOfSale || !voucherType) {
      setLimits(null)
      return undefined
    }
    let active = true
    const params = new URLSearchParams({ point_of_sale: pointOfSale, voucher_type: voucherType })
    authFetch(`${API_DATE_LIMITS}?${params.toString()}`)
      .then(async (resp) => {
        const data = await resp.json()
        if (!resp.ok) throw new Error(data.detail || 'No se pudo consultar la fecha permitida')
        if (active) {
          setLimits(data)
          setError('')
        }
      })
      .catch((err) => active && setError(err.message))
    return () => {
      active = false
    }
  }, [authFetch, pointOfSale, voucherType, refreshKey])

  return { limits, error }
}

export function dateLimitsHelp(limits) {
  if (!limits) return ''
  if (limits.min_date === limits.max_date) {
    return `Hoy solo se puede facturar con fecha ${formatDate(limits.max_date)} (${limits.reason}).`
  }
  return `Podés facturar desde el ${formatDate(limits.min_date)} hasta hoy (${limits.reason}).`
}

export function clampDate(value, limits) {
  if (!limits || !value) return value
  if (value < limits.min_date) return limits.min_date
  if (value > limits.max_date) return limits.max_date
  return value
}
