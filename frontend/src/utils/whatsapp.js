// Links para abrir un chat de WhatsApp con el mensaje ya escrito.
//
// No se usa wa.me: al redirigir a api.whatsapp.com cambia los emojis por "?".
// api.whatsapp.com/send (abre la app, o deja seguir en la web) y
// web.whatsapp.com/send los conservan.

const OPEN_IN_KEY = 'wa-queue-open-in'

/** 'app' (app de WhatsApp instalada) o 'web' (WhatsApp Web). Se recuerda en este navegador. */
export function readWhatsappOpenIn() {
  try {
    return window.localStorage.getItem(OPEN_IN_KEY) === 'web' ? 'web' : 'app'
  } catch {
    return 'app'
  }
}

export function storeWhatsappOpenIn(value) {
  try {
    window.localStorage.setItem(OPEN_IN_KEY, value === 'web' ? 'web' : 'app')
  } catch {
    // Sin almacenamiento local solo no se recuerda la eleccion.
  }
}

export function whatsappUrl(phone, text, openIn = readWhatsappOpenIn()) {
  const params = `phone=${encodeURIComponent(phone)}&text=${encodeURIComponent(text)}`
  return openIn === 'web'
    ? `https://web.whatsapp.com/send?${params}`
    : `https://api.whatsapp.com/send?${params}`
}
