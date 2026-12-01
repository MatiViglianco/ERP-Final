from pathlib import Path
from datetime import timedelta
import os
import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent


def load_local_env_file(path):
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_local_env_file(BASE_DIR / ".env")
load_local_env_file(BASE_DIR / "backend" / ".env")


def parse_csv_setting(value):
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def merge_csv_setting(env_name, defaults):
    values = []
    for item in [*defaults, *parse_csv_setting(os.environ.get(env_name, ""))]:
        if item not in values:
            values.append(item)
    return values

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-secret-key-change-me")
# Producción por defecto; habilita DEBUG sólo si DJANGO_DEBUG=true está seteado.
DEBUG = os.environ.get("DJANGO_DEBUG", "False").lower() == "true"
_default_allowed_hosts = [
    "localhost",
    "127.0.0.1",
    "api.mativiglianco.online",
    "vales.mativiglianco.online",
    "31.97.86.142",
]
ALLOWED_HOSTS = merge_csv_setting("DJANGO_ALLOWED_HOSTS", _default_allowed_hosts)
_default_cors = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "https://api.mativiglianco.online",
    "https://vales.mativiglianco.online",
    "https://mativiglianco.github.io",
]
CORS_ALLOWED_ORIGINS = merge_csv_setting("CORS_ALLOWED_ORIGINS", _default_cors)
_default_csrf = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "https://api.mativiglianco.online",
    "https://vales.mativiglianco.online",
    "https://mativiglianco.github.io",
]
CSRF_TRUSTED_ORIGINS = merge_csv_setting("CSRF_TRUSTED_ORIGINS", _default_csrf)

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'corsheaders',
    'statsapp',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'backend.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'backend.wsgi.application'

DATABASES = {
    'default': dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=600,
    )
}

AUTH_PASSWORD_VALIDATORS = []

LANGUAGE_CODE = 'es'
TIME_ZONE = 'America/Argentina/Buenos_Aires'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# DRF
REST_FRAMEWORK = {
    'DEFAULT_RENDERER_CLASSES': [
        'rest_framework.renderers.JSONRenderer',
    ],
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'statsapp.authentication.InactivityJWTAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
}

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=15),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': False,
    'AUTH_HEADER_TYPES': ('Bearer',),
}

# CORS
CORS_ALLOW_ALL_ORIGINS = False
CORS_ALLOW_CREDENTIALS = True

JWT_REFRESH_COOKIE_NAME = 'refresh_token'
JWT_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True

# Keep imports bounded. Current account exports are allowed to be large, but not unbounded.
DATA_UPLOAD_MAX_MEMORY_SIZE = int(os.environ.get("DJANGO_DATA_UPLOAD_MAX_MEMORY_SIZE", 50 * 1024 * 1024))
FILE_UPLOAD_MAX_MEMORY_SIZE = int(os.environ.get("DJANGO_FILE_UPLOAD_MAX_MEMORY_SIZE", 50 * 1024 * 1024))

# Custom auth/session settings
# Si quieres deshabilitar el cierre por inactividad, deja este valor en None.
INACTIVITY_TIMEOUT = None

# Facturacion. ARCA_PROVIDER=mock permite probar el flujo completo sin emitir
# comprobantes reales. ARCA_PROVIDER=wsfe usa WSAA + WSFEv1 de ARCA; requiere
# CUIT, certificado, clave privada y punto de venta "RECE para web services".
# ARCA_ENVIRONMENT=homologacion apunta a los servidores de prueba (sin validez
# fiscal); produccion emite comprobantes reales.
ARCA_PROVIDER = os.environ.get("ARCA_PROVIDER", "mock")
ARCA_ENVIRONMENT = os.environ.get("ARCA_ENVIRONMENT", "homologacion").strip().lower()
ARCA_CUIT = os.environ.get("ARCA_CUIT", "").replace("-", "").strip()
ARCA_CERT_PATH = os.environ.get("ARCA_CERT_PATH", "")
ARCA_KEY_PATH = os.environ.get("ARCA_KEY_PATH", "")
ARCA_HTTP_TIMEOUT = int(os.environ.get("ARCA_HTTP_TIMEOUT", "30") or "30")
ARCA_DEFAULT_POINT_OF_SALE = int(os.environ.get("ARCA_DEFAULT_POINT_OF_SALE", "0") or "0")
# Cupones de posnet (Getnet) se facturan como Factura B (6) a consumidor final,
# con el IVA incluido en el importe cobrado.
ARCA_GETNET_VOUCHER_TYPE = int(os.environ.get("ARCA_GETNET_VOUCHER_TYPE", "6") or "6")
ARCA_DEFAULT_VAT_RATE = os.environ.get("ARCA_DEFAULT_VAT_RATE", "10.5")
# Por encima de este importe ARCA exige identificar al consumidor final.
ARCA_ANONYMOUS_CONSUMER_LIMIT = os.environ.get("ARCA_ANONYMOUS_CONSUMER_LIMIT", "10000000")
# Cada cuantos segundos se reintentan las facturas que fallaron porque ARCA no
# respondio (0 desactiva). Solo corre dentro de gunicorn (ver backend/wsgi.py).
ARCA_AUTO_RETRY_SECONDS = int(os.environ.get("ARCA_AUTO_RETRY_SECONDS", "120") or "0")
# Facturas mas viejas que esto no se reintentan solas: se revisan a mano.
ARCA_AUTO_RETRY_MAX_AGE_DAYS = int(os.environ.get("ARCA_AUTO_RETRY_MAX_AGE_DAYS", "10") or "10")
# Punto de venta para facturar a clientes de cuenta corriente (Factura A o B segun
# la condicion de IVA del cliente). Si no se configura, usa el punto de venta general.
ARCA_ACCOUNT_POINT_OF_SALE = int(
    os.environ.get("ARCA_ACCOUNT_POINT_OF_SALE", "") or ARCA_DEFAULT_POINT_OF_SALE or 0
)
# Datos del emisor que se imprimen en el PDF de la factura.
ARCA_ISSUER_NAME = os.environ.get("ARCA_ISSUER_NAME", "")
ARCA_ISSUER_ADDRESS = os.environ.get("ARCA_ISSUER_ADDRESS", "")
ARCA_ISSUER_VAT_CONDITION = os.environ.get("ARCA_ISSUER_VAT_CONDITION", "IVA Responsable Inscripto")
ARCA_ISSUER_GROSS_INCOME = os.environ.get("ARCA_ISSUER_GROSS_INCOME", "")
ARCA_ISSUER_START_DATE = os.environ.get("ARCA_ISSUER_START_DATE", "")
# Direccion publica de la API, para los links de PDF que se mandan por WhatsApp.
PUBLIC_API_BASE_URL = os.environ.get("PUBLIC_API_BASE_URL", "").rstrip("/")

# Correo saliente (facturas). Con Gmail: EMAIL_HOST=smtp.gmail.com, puerto 587,
# EMAIL_HOST_USER = la casilla y EMAIL_HOST_PASSWORD = una contrasena de aplicacion.
EMAIL_BACKEND = os.environ.get("EMAIL_BACKEND", "django.core.mail.backends.smtp.EmailBackend")
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587") or "587")
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "True").lower() in {"1", "true", "yes"}
EMAIL_USE_SSL = os.environ.get("EMAIL_USE_SSL", "False").lower() in {"1", "true", "yes"}
EMAIL_TIMEOUT = int(os.environ.get("EMAIL_TIMEOUT", "20") or "20")
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "") or EMAIL_HOST_USER or "webmaster@localhost"
INVOICE_EMAIL_REPLY_TO = os.environ.get("INVOICE_EMAIL_REPLY_TO", "")
GETNET_WEBHOOK_SECRET = os.environ.get("GETNET_WEBHOOK_SECRET", "")

# Logging a stdout para que los errores (p. ej. fallas del OCR) queden visibles
# en la consola de Dokploy. Sin esto, los errores manejados no se registran.
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'simple': {'format': '[{levelname}] {name}: {message}', 'style': '{'},
    },
    'handlers': {
        'console': {'class': 'logging.StreamHandler', 'formatter': 'simple'},
    },
    'root': {'handlers': ['console'], 'level': 'INFO'},
    'loggers': {
        'statsapp': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
    },
}
