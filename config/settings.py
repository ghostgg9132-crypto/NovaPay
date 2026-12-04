import os
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

BASE_DIR = Path(__file__).resolve().parent.parent


def _env(nombre, defecto=''):
    return os.environ.get(nombre, defecto).strip()


def _env_bool(nombre, defecto=False):
    return _env(nombre, '1' if defecto else '0').lower() in ('1', 'true', 'si', 'sí', 'yes')


def _env_lista(nombre):
    return [v.strip() for v in _env(nombre).split(',') if v.strip()]


# Se están ejecutando las pruebas automáticas (python manage.py test)
EN_PRUEBAS = len(sys.argv) > 1 and sys.argv[1] == 'test'

# Carga un archivo .env si existe (solo para desarrollo local).
# Las pruebas no lo leen: deben dar el mismo resultado en tu PC y en el VPS de producción.
_archivo_env = BASE_DIR / '.env'
if _archivo_env.exists() and not EN_PRUEBAS:
    for _linea in _archivo_env.read_text(encoding='utf-8').splitlines():
        _linea = _linea.strip()
        if _linea and not _linea.startswith('#') and '=' in _linea:
            _clave, _valor = _linea.split('=', 1)
            os.environ.setdefault(_clave.strip(), _valor.strip().strip('"').strip("'"))

# Seguridad
# En producción define estas variables de entorno:
#   NOVAPAY_SECRET_KEY, NOVAPAY_DEBUG=0, NOVAPAY_ALLOWED_HOSTS=dominio.cl,www.dominio.cl

# Por seguridad, si no se indica nada se asume producción.
# Las pruebas usan la configuración de desarrollo (sin redirección a HTTPS).
DEBUG = EN_PRUEBAS or _env_bool('NOVAPAY_DEBUG', False)

SECRET_KEY = _env('NOVAPAY_SECRET_KEY')
if not SECRET_KEY and EN_PRUEBAS:
    SECRET_KEY = 'solo-para-pruebas-automaticas-novapay'
if not SECRET_KEY:
    if not DEBUG:
        raise RuntimeError('Define NOVAPAY_SECRET_KEY para ejecutar sin DEBUG.')
    SECRET_KEY = 'solo-desarrollo-no-usar-en-produccion-novapay-0000000000000000'

ALLOWED_HOSTS = _env_lista('NOVAPAY_ALLOWED_HOSTS')
if DEBUG and not ALLOWED_HOSTS:
    ALLOWED_HOSTS = ['localhost', '127.0.0.1', '[::1]']

# Render agrega su propio dominio automáticamente
if _env('RENDER_EXTERNAL_HOSTNAME'):
    ALLOWED_HOSTS.append(_env('RENDER_EXTERNAL_HOSTNAME'))

# URL pública del sitio, se usa para las URLs de retorno y webhooks de los proveedores
NOVAPAY_URL_BASE = _env('NOVAPAY_URL_BASE').rstrip('/')

CSRF_TRUSTED_ORIGINS = _env_lista('NOVAPAY_CSRF_TRUSTED_ORIGINS')
if NOVAPAY_URL_BASE and NOVAPAY_URL_BASE not in CSRF_TRUSTED_ORIGINS:
    CSRF_TRUSTED_ORIGINS.append(NOVAPAY_URL_BASE)

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_AGE = 60 * 60 * 8
CSRF_COOKIE_HTTPONLY = True          # ningún JavaScript del sitio necesita leerla
X_FRAME_OPTIONS = 'DENY'
SECURE_REFERRER_POLICY = 'same-origin'

# Ruta del administrador de Django. En producción usa una ruta difícil de adivinar
# (deploy/actualizar.sh la genera sola): NOVAPAY_ADMIN_URL=gestion-xxxxxxxx
NOVAPAY_ADMIN_URL = (_env('NOVAPAY_ADMIN_URL') or 'admin').strip('/') + '/'

# Content Security Policy: el navegador solo ejecuta los scripts de NovaPay (con nonce)
# y los que esos scripts cargan (el antifraude de Mercado Pago). Nada de código en línea.
from django.utils.csp import CSP  # noqa: E402

_MERCADOPAGO = ['https://*.mercadopago.com', 'https://*.mercadolibre.com', 'https://*.mercadopago.cl']
SECURE_CSP = {
    'default-src': [CSP.SELF],
    'script-src': [CSP.SELF, CSP.NONCE, CSP.STRICT_DYNAMIC],
    'style-src': [CSP.SELF, 'https://fonts.googleapis.com'],
    'font-src': [CSP.SELF, 'https://fonts.gstatic.com'],
    'img-src': [CSP.SELF, 'data:', *_MERCADOPAGO],
    'connect-src': [CSP.SELF, *_MERCADOPAGO],
    'frame-src': [*_MERCADOPAGO],
    'object-src': [CSP.NONE],
    'base-uri': [CSP.SELF],
    'frame-ancestors': [CSP.NONE],
}
NOVAPAY_PERMISSIONS_POLICY = 'camera=(), microphone=(), geolocation=(), usb=(), payment=()'

if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = _env_bool('NOVAPAY_SSL_REDIRECT', True)
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_HSTS_SECONDS = int(_env('NOVAPAY_HSTS_SEGUNDOS', '31536000'))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True

# Aplicaciones
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',

    'usuarios',
    'pagos',
    'integraciones',
]

# Middleware
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'django.middleware.csp.ContentSecurityPolicyMiddleware',
    'config.seguridad.CabecerasSeguridadMiddleware',
]

# Rutas principales
ROOT_URLCONF = 'config.urls'

# Plantillas
TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'django.template.context_processors.csp',
                'pagos.contexto.novapay',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# Base de datos
# Prioridad: DATABASE_URL (Neon, Render) > NOVAPAY_DB_HOST (Azure u otro) > SQLite local.
def _base_desde_url(url):
    partes = urlparse(url)
    opciones = {k: v[0] for k, v in parse_qs(partes.query).items()}
    opciones.setdefault('sslmode', 'require')
    return {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': unquote(partes.path.lstrip('/')),
        'USER': unquote(partes.username or ''),
        'PASSWORD': unquote(partes.password or ''),
        'HOST': partes.hostname or '',
        'PORT': str(partes.port or 5432),
        'OPTIONS': opciones,
        'CONN_MAX_AGE': 60,
        'CONN_HEALTH_CHECKS': True,
    }


if EN_PRUEBAS:
    # Base temporal: el usuario de PostgreSQL del VPS no tiene permiso para crear bases de prueba
    DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': BASE_DIR / 'db.sqlite3'}}
elif _env('DATABASE_URL'):
    DATABASES = {'default': _base_desde_url(_env('DATABASE_URL'))}
elif _env('NOVAPAY_DB_HOST'):
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'HOST': _env('NOVAPAY_DB_HOST'),
            'PORT': _env('NOVAPAY_DB_PORT', '5432'),
            'NAME': _env('NOVAPAY_DB_NAME', 'novapay'),
            'USER': _env('NOVAPAY_DB_USER'),
            'PASSWORD': _env('NOVAPAY_DB_PASSWORD'),
            'OPTIONS': {'sslmode': 'require'},
            'CONN_MAX_AGE': 60,
            'CONN_HEALTH_CHECKS': True,
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }

# Usuario personalizado de NovaPay
AUTH_USER_MODEL = 'usuarios.Usuario'

# Inicio y cierre de sesión
LOGIN_URL = '/login/'
LOGIN_REDIRECT_URL = '/panel/'
LOGOUT_REDIRECT_URL = '/'

# Links para restablecer contraseña: válidos por 24 horas y de un solo uso
PASSWORD_RESET_TIMEOUT = 60 * 60 * 24

# Correo de contacto que se muestra cuando el restablecimiento por correo no está disponible
NOVAPAY_CORREO_CONTACTO = _env('NOVAPAY_CORREO_CONTACTO')

# Validación de contraseñas
AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Idioma y horario de Chile
LANGUAGE_CODE = 'es-cl'
TIME_ZONE = 'America/Santiago'
USE_I18N = True
USE_TZ = True
FORMAT_MODULE_PATH = ['config.formatos']   # miles con punto ($32.000), como se escribe en Chile

# Archivos estáticos
STATIC_URL = 'static/'
STATICFILES_DIRS = [
    BASE_DIR / 'static',
]
STATIC_ROOT = BASE_DIR / 'staticfiles'
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': (
            'django.contrib.staticfiles.storage.StaticFilesStorage' if DEBUG
            else 'whitenoise.storage.CompressedManifestStaticFilesStorage'
        ),
    },
}

# Correo: en desarrollo se muestra en la consola; en producción define NOVAPAY_EMAIL_HOST.
# Con Brevo: NOVAPAY_EMAIL_HOST=smtp-relay.brevo.com, puerto 587, el usuario es el "login SMTP"
# de Brevo y la contraseña es la clave SMTP (no la contraseña de tu cuenta).
if _env('NOVAPAY_EMAIL_HOST'):
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
    EMAIL_HOST = _env('NOVAPAY_EMAIL_HOST')
    EMAIL_PORT = int(_env('NOVAPAY_EMAIL_PORT', '587'))
    EMAIL_HOST_USER = _env('NOVAPAY_EMAIL_USER')
    EMAIL_HOST_PASSWORD = _env('NOVAPAY_EMAIL_PASSWORD')
    EMAIL_USE_SSL = _env_bool('NOVAPAY_EMAIL_SSL', False)    # puerto 465
    EMAIL_USE_TLS = not EMAIL_USE_SSL and _env_bool('NOVAPAY_EMAIL_TLS', True)  # puerto 587
    EMAIL_TIMEOUT = 20
else:
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
DEFAULT_FROM_EMAIL = _env('NOVAPAY_EMAIL_REMITENTE', 'NovaPay <no-responder@novapay.local>')
SERVER_EMAIL = DEFAULT_FROM_EMAIL
# A dónde llegan las respuestas de los correos (por ejemplo tu correo de soporte)
NOVAPAY_EMAIL_RESPONDER_A = _env('NOVAPAY_EMAIL_RESPONDER_A')

# Identificador automático
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Caché (se usa para el tipo de cambio del dólar)
# Caché en archivos: la comparten todos los procesos de gunicorn (el dólar mostrado = el cobrado)
CACHES = {
    'default': {
        'BACKEND': (
            'django.core.cache.backends.locmem.LocMemCache' if EN_PRUEBAS
            else 'django.core.cache.backends.filebased.FileBasedCache'
        ),
        'LOCATION': 'novapay' if EN_PRUEBAS else str(BASE_DIR / '.cache'),
    }
}

# Segundos que se reutiliza el valor del dólar antes de volver a consultarlo
NOVAPAY_DOLAR_CACHE_SEGUNDOS = 60 * 60

# ---------------------------------------------------------------------------
# Pagos
# ---------------------------------------------------------------------------

# Comisión de NovaPay (%) para los cobros nuevos
NOVAPAY_COMISION_PORCENTAJE = _env('NOVAPAY_COMISION_PORCENTAJE', '25.00')

NOVAPAY_MONTO_MINIMO_CLP = int(_env('NOVAPAY_MONTO_MINIMO_CLP', '50'))

# Verificación del correo con código de 6 dígitos al registrarse (necesita correo SMTP).
# Se activa sola cuando hay servidor de correo (NOVAPAY_EMAIL_HOST); se puede forzar con 0 o 1.
NOVAPAY_VERIFICAR_CORREO = _env_bool('NOVAPAY_VERIFICAR_CORREO', bool(_env('NOVAPAY_EMAIL_HOST')))

# Pagos con credenciales de prueba (Webpay integración, Flow sandbox, Mercado Pago TEST-).
# En producción quedan bloqueados: un pago de prueba nunca debe liquidarse con dinero real.
# Para un sitio de pruebas público (staging) se puede forzar con NOVAPAY_PERMITIR_PRUEBAS=1.
NOVAPAY_PERMITIR_PRUEBAS = DEBUG or EN_PRUEBAS or _env_bool('NOVAPAY_PERMITIR_PRUEBAS', False)

# Los demás proveedores siguen registrados para resolver transacciones anteriores.
NOVAPAY_MEDIOS_NUEVOS_COBROS = ('mercadopago',)

# Proveedor simulado para probar sin internet: solo en desarrollo local, nunca con base de datos remota
NOVAPAY_SIMULADOR = DEBUG and _env_bool('NOVAPAY_SIMULADOR', False) and not _env('DATABASE_URL')

# Transbank Webpay Plus. Sin credenciales usa las públicas de integración (pruebas).
WEBPAY_HABILITADO = _env_bool('WEBPAY_HABILITADO', True)
WEBPAY_AMBIENTE = _env('WEBPAY_AMBIENTE', 'integracion')     # integracion | produccion
WEBPAY_CODIGO_COMERCIO = _env('WEBPAY_CODIGO_COMERCIO')
WEBPAY_API_KEY = _env('WEBPAY_API_KEY')

# Flow.cl
FLOW_AMBIENTE = _env('FLOW_AMBIENTE', 'sandbox')              # sandbox | produccion
FLOW_API_KEY = _env('FLOW_API_KEY')
FLOW_SECRET_KEY = _env('FLOW_SECRET_KEY')

# Mercado Pago (usa un Access Token TEST-... para pruebas)
MERCADOPAGO_ACCESS_TOKEN = _env('MERCADOPAGO_ACCESS_TOKEN')
MERCADOPAGO_WEBHOOK_SECRET = _env('MERCADOPAGO_WEBHOOK_SECRET')
# Split de Pagos (marketplace): credenciales de la aplicación para conectar cuentas de comercios
MERCADOPAGO_CLIENT_ID = _env('MERCADOPAGO_CLIENT_ID')
MERCADOPAGO_CLIENT_SECRET = _env('MERCADOPAGO_CLIENT_SECRET')
MERCADOPAGO_OAUTH_PKCE = _env('MERCADOPAGO_OAUTH_PKCE', '1').lower() in ('1', 'true', 'si', 'sí', 'yes')
MERCADOPAGO_AUTH_URL = _env('MERCADOPAGO_AUTH_URL', 'https://auth.mercadopago.com/authorization')

# Binance Pay (cuenta de comercio de la empresa: merchant.binance.com)
BINANCE_PAY_API_KEY = _env('BINANCE_PAY_API_KEY')
BINANCE_PAY_SECRET = _env('BINANCE_PAY_SECRET')

# USDT en red TRON (TRC-20) directo a la billetera de la empresa.
# Solo la DIRECCIÓN PÚBLICA (empieza con T). Nunca pongas aquí llaves privadas ni frases semilla.
USDT_TRON_DIRECCION = _env('USDT_TRON_DIRECCION')
USDT_TRON_RED = _env('USDT_TRON_RED', 'mainnet')              # mainnet | nile | shasta
USDT_TRON_CONTRATO = _env('USDT_TRON_CONTRATO')               # vacío = USDT oficial en mainnet
TRONGRID_API_KEY = _env('TRONGRID_API_KEY')                   # gratis en trongrid.io (recomendado)
USDT_MINUTOS_PARA_PAGAR = int(_env('USDT_MINUTOS_PARA_PAGAR', '60'))
NOVAPAY_MONTO_MINIMO_USDT = _env('NOVAPAY_MONTO_MINIMO_USDT', '1')

# USDT y USDC en Polygon y BNB Smart Chain directo a la billetera de la empresa.
# Una sola dirección PÚBLICA 0x... sirve para ambas redes. Nunca llaves privadas ni frases semilla.
CRIPTO_EVM_DIRECCION = _env('CRIPTO_EVM_DIRECCION')
CRIPTO_EVM_REDES = _env('CRIPTO_EVM_REDES', 'polygon,bsc')        # vacío = desactivado
CRIPTO_EVM_TOKENS = _env('CRIPTO_EVM_TOKENS', 'USDT,USDC')
CRIPTO_RPC_POLYGON = _env('CRIPTO_RPC_POLYGON')                   # vacío = nodo público gratuito
CRIPTO_RPC_BSC = _env('CRIPTO_RPC_BSC')
CRIPTO_EVM_BLOQUES_POR_CONSULTA = int(_env('CRIPTO_EVM_BLOQUES_POR_CONSULTA', '5000'))

# Bitcoin directo a la billetera de la empresa (sin nodo propio).
# Solo la clave pública extendida zpub (SegWit nativo, bc1q...). Nunca la frase semilla.
BITCOIN_ZPUB = _env('BITCOIN_ZPUB')
BITCOIN_RED = _env('BITCOIN_RED', 'mainnet')                       # mainnet | testnet4 (usa vpub)
BITCOIN_API_URL = _env('BITCOIN_API_URL')                          # vacío = mempool.space
BITCOIN_CONFIRMACIONES = int(_env('BITCOIN_CONFIRMACIONES', '1'))
BITCOIN_MINUTOS_PARA_PAGAR = int(_env('BITCOIN_MINUTOS_PARA_PAGAR', '30'))
NOVAPAY_MONTO_MINIMO_BTC_USD = _env('NOVAPAY_MONTO_MINIMO_BTC_USD', '5')

if WEBPAY_AMBIENTE == 'produccion' and not (WEBPAY_CODIGO_COMERCIO and WEBPAY_API_KEY):
    raise RuntimeError('Webpay en producción necesita WEBPAY_CODIGO_COMERCIO y WEBPAY_API_KEY.')

# ---------------------------------------------------------------------------
# Registros
# ---------------------------------------------------------------------------

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'simple': {'format': '{asctime} {levelname} {name}: {message}', 'style': '{'},
    },
    'handlers': {
        'consola': {'class': 'logging.StreamHandler', 'formatter': 'simple'},
    },
    'root': {'handlers': ['consola'], 'level': 'WARNING'},
    'loggers': {
        'novapay': {'handlers': ['consola'], 'level': 'INFO', 'propagate': False},
    },
}
