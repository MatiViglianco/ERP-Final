// Links para abrir un chat de WhatsApp con el mensaje ya escrito.
//
// No se usa wa.me: al redirigir a api.whatsapp.com cambia los emojis por "?".
// api.whatsapp.com/send (abre la app, o deja seguir en la web) y
// web.whatsapp.com/send los conservan.

const OPEN_IN_KEY = 'wa-queue-open-in'

// Con WhatsApp Web todos los chats se abren en la misma pestana.
export const WHATSAPP_WEB_TAB = 'erp-whatsapp-web'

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

/** Corta el vinculo con el ERP. Una pestana reusada que ya esta en WhatsApp no deja tocarlo. */
export function detachOpener(win) {
  try {
    win.opener = null
  } catch {
    // Pestana de otro sitio: ya no puede volver al ERP.
  }
}

export function whatsappUrl(phone, text, openIn = readWhatsappOpenIn()) {
  const params = `phone=${encodeURIComponent(phone)}&text=${encodeURIComponent(text)}`
  return openIn === 'web'
    ? `https://web.whatsapp.com/send?${params}`
    : `https://api.whatsapp.com/send?${params}`
}
