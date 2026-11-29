"""Mercado Pago Checkout Pro (API de preferencias).

Para pruebas usa el Access Token de prueba de tu aplicación en
https://www.mercadopago.cl/developers/panel
"""
import hashlib
import hmac
import urllib.parse

from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .base import (
    ErrorProveedor, InicioPago, Proveedor, ResultadoPago,
    ResultadoReembolso, a_decimal, solicitar,
)

API = 'https://api.mercadopago.com'

ESTADOS = {
    'approved': 'aprobada',
    'authorized': 'pendiente',
    'pending': 'pendiente',
    'in_process': 'pendiente',
    'in_mediation': 'pendiente',
    'rejected': 'rechazada',
    'cancelled': 'anulada',
    'refunded': 'reembolsada',
    'charged_back': 'reembolsada',
}


def firma_valida(cabecera_firma, request_id, data_id, secreto):
    """Valida la cabecera x-signature de los webhooks de Mercado Pago."""
    partes = dict(
        parte.strip().split('=', 1)
        for parte in (cabecera_firma or '').split(',')
        if '=' in parte
    )
    ts, v1 = partes.get('ts'), partes.get('v1')
    if not ts or not v1:
        return False

    data_id = str(data_id or '')
    if data_id.isalnum():
        data_id = data_id.lower()

    manifiesto = f'id:{data_id};request-id:{request_id or ""};ts:{ts};'
    esperado = hmac.new(secreto.encode(), manifiesto.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado, v1)


class MercadoPago(Proveedor):
    clave = 'mercadopago'
    nombre = 'Mercado Pago'
    descripcion = 'Tarjetas, saldo en cuenta Mercado Pago y otros medios.'
    metodo = 'otro'

    @property
    def token(self):
        return getattr(settings, 'MERCADOPAGO_ACCESS_TOKEN', '')

    def cuenta(self):
        """Datos de la cuenta dueña del token (GET /users/me), guardados 1 hora."""
        from django.core.cache import cache
        import hashlib

        clave = 'novapay:mp:cuenta:' + hashlib.sha256(self.token.encode()).hexdigest()[:16]
        datos = cache.get(clave)
        if datos is None:
            try:
                _, datos = solicitar('GET', f'{API}/users/me', self._headers(), timeout=10)
            except ErrorProveedor:
                return {}
            cache.set(clave, datos, 3600)
        return datos

    @staticmethod
    def _es_usuario_de_prueba(cuenta):
        etiquetas = [str(t).lower() for t in (cuenta.get('tags') or [])]
        apodo = str(cuenta.get('nickname') or '').upper()
        correo = str(cuenta.get('email') or '').lower()
        return (
            'test_user' in etiquetas
            or apodo.startswith(('TESTUSER', 'TEST_USER', 'TETE'))
            or correo.endswith('@testuser.com')
        )

    @property
    def es_prueba(self):
        if self.token.startswith('TEST-'):
            return True
        # Las cuentas de prueba de Mercado Pago también entregan tokens APP_USR-
        return self._es_usuario_de_prueba(self.cuenta())

    def disponible(self):
        return bool(self.token)

    def _token_para(self, transaccion):
        """Los pagos con Split se crean, consultan y reembolsan con el token del comercio."""
        if getattr(transaccion, 'mp_vendedor_id', ''):
            from .. import mp_marketplace
            return mp_marketplace.token_de(transaccion.mp_vendedor_id)
        return self.token

    def _headers(self, idempotencia=None, token=None):
        headers = {'Authorization': f'Bearer {token or self.token}'}
        if idempotencia:
            headers['X-Idempotency-Key'] = idempotencia
        return headers

    def iniciar(self, transaccion, url_retorno, url_notificacion):
        cuerpo = {
            'items': [{
                'id': str(transaccion.enlace.codigo),
                'title': transaccion.enlace.descripcion[:250],
                'description': transaccion.enlace.descripcion[:250],
                'category_id': 'others',
                'quantity': 1,
                'currency_id': 'CLP',
                'unit_price': int(transaccion.monto_cobrado),
            }],
            'external_reference': transaccion.orden_compra,
            'back_urls': {
                'success': url_retorno,
                'failure': url_retorno,
                'pending': url_retorno,
            },
            'statement_descriptor': 'NOVAPAY',
        }
        # Datos del comprador: mejoran la aprobación del antifraude de Mercado Pago.
        # Con credenciales de prueba no se envían (MP rechaza si mezcla cuentas de prueba y reales).
        if not self.es_prueba:
            pagador = {}
            if transaccion.email_pagador:
                pagador['email'] = transaccion.email_pagador
            nombre = (getattr(transaccion, 'nombre_pagador', '') or '').split()
            if nombre:
                pagador['name'] = nombre[0][:60]
                if len(nombre) > 1:
                    pagador['surname'] = ' '.join(nombre[1:])[:60]
            if pagador:
                cuerpo['payer'] = pagador

        # Mercado Pago solo acepta auto_return y webhooks con URLs públicas https
        if url_retorno.startswith('https://'):
            cuerpo['auto_return'] = 'approved'
        if url_notificacion.startswith('https://'):
            cuerpo['notification_url'] = url_notificacion + '?source_news=webhooks'

        # La preferencia vence en 1 día, igual que la conciliación de pagos abandonados
        ahora = timezone.now()
        cuerpo['expires'] = True
        cuerpo['expiration_date_from'] = ahora.isoformat(timespec='milliseconds')
        cuerpo['expiration_date_to'] = (ahora + timedelta(hours=23)).isoformat(timespec='milliseconds')

        # Split de Pagos: si el comercio conectó su cuenta, el dinero llega directo a él
        # y NovaPay cobra su comisión con marketplace_fee
        from .. import mp_marketplace
        token = self.token
        cuenta = mp_marketplace.cuenta_para_cobrar(transaccion.enlace.comercio)
        if cuenta is not None:
            token = mp_marketplace.token_de(cuenta.mp_user_id)
            cuerpo['marketplace_fee'] = mp_marketplace.comision_clp(transaccion)
            transaccion.mp_vendedor_id = cuenta.mp_user_id
            transaccion.save(update_fields=['mp_vendedor_id'])

        headers = self._headers(idempotencia=transaccion.orden_compra, token=token)
        device_id = getattr(transaccion, 'device_id', '')
        if device_id:
            headers['X-meli-session-id'] = device_id

        _, datos = solicitar('POST', f'{API}/checkout/preferences', headers, json_body=cuerpo)

        url = datos.get('init_point')
        if not url or not datos.get('id'):
            raise ErrorProveedor('Mercado Pago no entregó un enlace de pago.', datos=datos)

        return InicioPago(url=url, token=datos['id'], datos=datos)

    def consultar_pago(self, payment_id, token=None):
        _, datos = solicitar('GET', f'{API}/v1/payments/{payment_id}', self._headers(token=token))
        return self._resultado(datos)

    def consultar(self, transaccion):
        token = self._token_para(transaccion)
        if transaccion.referencia_proveedor:
            return self.consultar_pago(transaccion.referencia_proveedor, token=token)

        parametros = urllib.parse.urlencode({
            'external_reference': transaccion.orden_compra,
            'sort': 'date_created',
            'criteria': 'desc',
        })
        _, datos = solicitar('GET', f'{API}/v1/payments/search?{parametros}', self._headers(token=token))
        pagos = datos.get('results') or []
        if not pagos:
            # Respaldo: la orden del checkout lista los pagos (también los rechazados por
            # el antifraude) aunque la búsqueda por external_reference todavía no los muestre
            pagos = self._pagos_de_la_orden(transaccion, token)
        if not pagos:
            return ResultadoPago(estado='pendiente', detalle='Mercado Pago aún no registra el pago.')

        aprobados = [p for p in pagos if p.get('status') == 'approved']
        return self._resultado(aprobados[0] if aprobados else pagos[0])

    def _pagos_de_la_orden(self, transaccion, token):
        """Pagos completos de la merchant order creada por la preferencia de este cobro."""
        if not transaccion.token_proveedor:
            return []
        parametros = urllib.parse.urlencode({'preference_id': transaccion.token_proveedor})
        _, datos = solicitar('GET', f'{API}/merchant_orders/search?{parametros}', self._headers(token=token))
        ids = [
            p.get('id')
            for orden in (datos.get('elements') or [])
            for p in (orden.get('payments') or [])
            if p.get('id')
        ]
        # Se consulta cada pago (el más reciente primero) para tener monto, referencia y motivo
        pagos = [self.consultar_pago(i, token=token).datos for i in sorted(ids, reverse=True)]
        return [p for p in pagos if p.get('external_reference') == transaccion.orden_compra]

    def _resultado(self, datos):
        estado_mp = datos.get('status', '')
        moneda = datos.get('currency_id')
        estado = ESTADOS.get(estado_mp, 'pendiente')

        if estado == 'aprobada' and moneda and moneda != 'CLP':
            estado = 'pendiente'

        tarjeta = (datos.get('card') or {}).get('last_four_digits') or ''
        return ResultadoPago(
            estado=estado,
            monto=a_decimal(datos.get('transaction_amount')),
            orden_compra=datos.get('external_reference') or '',
            referencia=str(datos.get('id') or ''),
            codigo_autorizacion=str(datos.get('authorization_code') or ''),
            ultimos_digitos=str(tarjeta)[-4:],
            tipo_pago=datos.get('payment_type_id') or '',
            cuotas=datos.get('installments') or None,
            detalle=f'Mercado Pago: {estado_mp} ({datos.get("status_detail", "")})',
            datos=datos,
        )

    def verificar_credenciales(self):
        cuenta = self.cuenta()
        partes = [
            f'cuenta {cuenta.get("nickname", "?")}',
            f'correo {cuenta.get("email", "?")}',
            f'país {cuenta.get("site_id", "?")}',
        ]
        if cuenta and self._es_usuario_de_prueba(cuenta):
            raise ErrorProveedor(
                'el token pertenece a una CUENTA DE PRUEBA de Mercado Pago (' + ', '.join(partes) + '). '
                'Usa las credenciales de producción de la cuenta real de la empresa.'
            )
        if cuenta.get('site_id') and cuenta.get('site_id') != 'MLC':
            raise ErrorProveedor(
                'la cuenta no es de Mercado Pago Chile (' + ', '.join(partes) + '); NovaPay cobra en CLP.'
            )

        _, datos = solicitar('POST', f'{API}/checkout/preferences', self._headers(), json_body={
            'items': [{'title': 'Verificación NovaPay', 'quantity': 1, 'currency_id': 'CLP', 'unit_price': 1000}],
            'external_reference': 'verificacion-novapay',
        })
        if not datos.get('init_point'):
            raise ErrorProveedor('Mercado Pago no devolvió init_point.', datos=datos)

        if not cuenta:
            return 'preferencia creada (no se pudo leer la cuenta dueña del token)'
        return 'credenciales reales: ' + ', '.join(partes)

    def reembolsar(self, transaccion, monto):
        try:
            _, datos = solicitar(
                'POST', f'{API}/v1/payments/{transaccion.referencia_proveedor}/refunds',
                self._headers(idempotencia=f'reembolso-{transaccion.codigo}',
                              token=self._token_para(transaccion)),
                json_body={},
            )
        except ErrorProveedor as exc:
            if exc.status is None or exc.status >= 500:
                raise  # sin respuesta clara: no se sabe si se procesó
            return ResultadoReembolso(False, 'Mercado Pago rechazó el reembolso.', exc.datos)

        return ResultadoReembolso(
            datos.get('status') == 'approved', f'Mercado Pago: reembolso {datos.get("status")}', datos
        )
