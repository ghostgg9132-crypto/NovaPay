"""Split de Pagos 1:1 de Mercado Pago (modelo marketplace).

Cada comercio conecta su propia cuenta de Mercado Pago a NovaPay por OAuth.
Los cobros de Mercado Pago se crean con el token del comercio y el parámetro
`marketplace_fee`: el dinero llega directo al comercio y la comisión de NovaPay
a la cuenta dueña de la aplicación. Esos pagos no pasan por las liquidaciones.

Configuración (.env):
    MERCADOPAGO_CLIENT_ID / MERCADOPAGO_CLIENT_SECRET  credenciales de la aplicación marketplace
    MERCADOPAGO_OAUTH_PKCE=1                           si la aplicación tiene PKCE activado
"""
import base64
import hashlib
import logging
import secrets
import time
import urllib.parse
from datetime import timedelta
from decimal import ROUND_DOWN, Decimal

from django.conf import settings
from django.db import transaction as db_transaction
from django.urls import reverse
from django.utils import timezone

from .proveedores.base import ErrorProveedor, solicitar

logger = logging.getLogger('novapay.pagos')

API = 'https://api.mercadopago.com'
SESION = 'novapay_mp_oauth'
MINUTOS_AUTORIZACION = 15


class ErrorConexion(Exception):
    """Error que se puede mostrar al comercio."""


def habilitado():
    return bool(
        getattr(settings, 'MERCADOPAGO_CLIENT_ID', '')
        and getattr(settings, 'MERCADOPAGO_CLIENT_SECRET', '')
    )


# ---------------------------------------------------------------------------
# Cifrado de tokens en la base de datos
# ---------------------------------------------------------------------------

def _fernet():
    from cryptography.fernet import Fernet
    clave = hashlib.sha256(('novapay-mercadopago:' + settings.SECRET_KEY).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(clave))


def cifrar(texto):
    return _fernet().encrypt(texto.encode()).decode()


def descifrar(texto):
    return _fernet().decrypt(texto.encode()).decode()


# ---------------------------------------------------------------------------
# Autorización del comercio (OAuth authorization_code + PKCE)
# ---------------------------------------------------------------------------

def url_redireccion(request):
    ruta = reverse('mp_conectado')
    base = getattr(settings, 'NOVAPAY_URL_BASE', '').rstrip('/')
    return base + ruta if base else request.build_absolute_uri(ruta)


def iniciar_autorizacion(request):
    """Devuelve la URL de Mercado Pago donde el comercio autoriza a NovaPay."""
    estado = secrets.token_urlsafe(24)
    verificador = secrets.token_urlsafe(64)
    request.session[SESION] = {'state': estado, 'verifier': verificador, 'ts': int(time.time())}

    parametros = {
        'client_id': settings.MERCADOPAGO_CLIENT_ID,
        'response_type': 'code',
        'platform_id': 'mp',
        'state': estado,
        'redirect_uri': url_redireccion(request),
    }
    if getattr(settings, 'MERCADOPAGO_OAUTH_PKCE', True):
        desafio = base64.urlsafe_b64encode(hashlib.sha256(verificador.encode()).digest()).rstrip(b'=')
        parametros['code_challenge'] = desafio.decode()
        parametros['code_challenge_method'] = 'S256'

    return settings.MERCADOPAGO_AUTH_URL + '?' + urllib.parse.urlencode(parametros)


def _pedir_token(cuerpo):
    cuerpo = {
        'client_id': settings.MERCADOPAGO_CLIENT_ID,
        'client_secret': settings.MERCADOPAGO_CLIENT_SECRET,
        **cuerpo,
    }
    _, datos = solicitar('POST', f'{API}/oauth/token', {}, json_body=cuerpo)
    if not datos.get('access_token'):
        raise ErrorProveedor('Mercado Pago no entregó el token.', datos=datos)
    return datos


def _vence(datos):
    segundos = int(datos.get('expires_in') or 15552000)  # 180 días por defecto
    return timezone.now() + timedelta(seconds=segundos)


def completar_autorizacion(request, comercio, codigo, estado):
    """Canjea el código de autorización y guarda la cuenta del comercio."""
    from .models import CuentaMercadoPago
    from .proveedores.mercadopago import MercadoPago

    guardado = request.session.pop(SESION, None) or {}
    if (
        not estado or not guardado.get('state')
        or not secrets.compare_digest(str(estado), guardado['state'])
        or time.time() - guardado.get('ts', 0) > MINUTOS_AUTORIZACION * 60
    ):
        raise ErrorConexion('La autorización venció o no es válida. Intenta conectar de nuevo.')
    if not codigo:
        raise ErrorConexion('Mercado Pago no envió el código de autorización.')

    cuerpo = {
        'grant_type': 'authorization_code',
        'code': codigo,
        'redirect_uri': url_redireccion(request),
    }
    if getattr(settings, 'MERCADOPAGO_OAUTH_PKCE', True):
        cuerpo['code_verifier'] = guardado['verifier']

    try:
        datos = _pedir_token(cuerpo)
    except ErrorProveedor as exc:
        logger.warning('OAuth Mercado Pago falló: %s %s', exc, exc.datos)
        raise ErrorConexion('Mercado Pago no aceptó la autorización. Intenta conectar de nuevo.') from exc

    mp_user_id = str(datos.get('user_id') or '')
    if not mp_user_id:
        raise ErrorConexion('Mercado Pago no informó la cuenta conectada.')

    plataforma = MercadoPago()
    if str(plataforma.cuenta().get('id') or '') == mp_user_id:
        raise ErrorConexion(
            'Esa es la cuenta de Mercado Pago de NovaPay. Conecta la cuenta propia de tu comercio.'
        )
    if datos.get('live_mode') is False and not getattr(settings, 'NOVAPAY_PERMITIR_PRUEBAS', False):
        raise ErrorConexion('Conectaste una cuenta de prueba. Usa tu cuenta real de Mercado Pago.')

    # Datos visibles de la cuenta conectada (apodo y país)
    try:
        _, perfil = solicitar('GET', f'{API}/users/me',
                              {'Authorization': f'Bearer {datos["access_token"]}'}, timeout=10)
    except ErrorProveedor:
        perfil = {}
    if perfil and MercadoPago._es_usuario_de_prueba(perfil) and not settings.NOVAPAY_PERMITIR_PRUEBAS:
        raise ErrorConexion('Conectaste una cuenta de prueba. Usa tu cuenta real de Mercado Pago.')
    if perfil.get('site_id') and perfil['site_id'] != 'MLC':
        raise ErrorConexion('La cuenta debe ser de Mercado Pago Chile.')

    with db_transaction.atomic():
        otra = CuentaMercadoPago.objects.filter(mp_user_id=mp_user_id).exclude(comercio=comercio).first()
        if otra is not None:
            raise ErrorConexion('Esa cuenta de Mercado Pago ya está conectada a otro comercio.')

        cuenta, _ = CuentaMercadoPago.objects.update_or_create(
            comercio=comercio,
            defaults={
                'mp_user_id': mp_user_id,
                'apodo': str(perfil.get('nickname') or '')[:150],
                'access_token': cifrar(datos['access_token']),
                'refresh_token': cifrar(datos.get('refresh_token') or ''),
                'public_key': str(datos.get('public_key') or '')[:100],
                'expira': _vence(datos),
                'activa': True,
                'error': '',
            },
        )
    return cuenta


def desconectar(comercio):
    """Deja de usar la cuenta para cobros nuevos.

    Los tokens se conservan para poder consultar y reembolsar los pagos ya hechos.
    """
    from .models import CuentaMercadoPago
    CuentaMercadoPago.objects.filter(comercio=comercio).update(activa=False, error='')


# ---------------------------------------------------------------------------
# Uso de la cuenta conectada
# ---------------------------------------------------------------------------

def renovar(cuenta):
    """Renueva el token con el refresh_token. Si Mercado Pago lo rechaza, desactiva la cuenta."""
    try:
        datos = _pedir_token({
            'grant_type': 'refresh_token',
            'refresh_token': descifrar(cuenta.refresh_token),
        })
    except ErrorProveedor as exc:
        if exc.status is not None and 400 <= exc.status < 500:
            cuenta.activa = False
            cuenta.error = 'Mercado Pago revocó el acceso. El comercio debe volver a conectar su cuenta.'
            cuenta.save(update_fields=['activa', 'error', 'actualizada'])
            logger.warning('Token de Mercado Pago revocado para %s', cuenta)
        raise
    cuenta.access_token = cifrar(datos['access_token'])
    if datos.get('refresh_token'):
        cuenta.refresh_token = cifrar(datos['refresh_token'])
    cuenta.expira = _vence(datos)
    cuenta.error = ''
    cuenta.save(update_fields=['access_token', 'refresh_token', 'expira', 'error', 'actualizada'])
    return cuenta


def renovar_por_vencer(dias=30):
    """Tarea periódica: renueva los tokens que vencen pronto."""
    from .models import CuentaMercadoPago
    renovadas = 0
    limite = timezone.now() + timedelta(days=dias)
    for cuenta in CuentaMercadoPago.objects.filter(activa=True, expira__lt=limite):
        try:
            renovar(cuenta)
            renovadas += 1
        except ErrorProveedor:
            logger.exception('No se pudo renovar el token de Mercado Pago de %s', cuenta)
    return renovadas


def cuenta_para_cobrar(comercio):
    """Cuenta conectada y activa del comercio, o None (se cobra con la cuenta de NovaPay)."""
    if not habilitado():
        return None
    from .models import CuentaMercadoPago
    return CuentaMercadoPago.objects.filter(comercio=comercio, activa=True).first()


def token_de(mp_user_id):
    """Access token vigente de la cuenta del comercio con ese id de Mercado Pago."""
    from .models import CuentaMercadoPago
    cuenta = CuentaMercadoPago.objects.filter(mp_user_id=str(mp_user_id)).first()
    if cuenta is None:
        raise ErrorProveedor('El comercio desconectó su cuenta de Mercado Pago.')
    if cuenta.expira <= timezone.now() + timedelta(minutes=5):
        renovar(cuenta)
    return descifrar(cuenta.access_token)


def comision_clp(transaccion):
    """Comisión de NovaPay en pesos sobre el monto cobrado (marketplace_fee)."""
    monto = Decimal(transaccion.monto_cobrado)
    porcentaje = Decimal(transaccion.porcentaje_comision or 0)
    return int((monto * porcentaje / Decimal('100')).quantize(Decimal('1'), rounding=ROUND_DOWN))
