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

    @property
    def es_prueba(self):
        return self.token.startswith('TEST-')

    def disponible(self):
        return bool(self.token)

    def _headers(self, idempotencia=None):
        headers = {'Authorization': f'Bearer {self.token}'}
        if idempotencia:
            headers['X-Idempotency-Key'] = idempotencia
        return headers

    def iniciar(self, transaccion, url_retorno, url_notificacion):
        cuerpo = {
            'items': [{
                'id': str(transaccion.enlace.codigo),
                'title': transaccion.enlace.descripcion[:250],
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
        if transaccion.email_pagador:
            cuerpo['payer'] = {'email': transaccion.email_pagador}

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

        _, datos = solicitar(
            'POST', f'{API}/checkout/preferences',
            self._headers(idempotencia=transaccion.orden_compra), json_body=cuerpo,
        )

        url = datos.get('init_point')
        if not url or not datos.get('id'):
            raise ErrorProveedor('Mercado Pago no entregó un enlace de pago.', datos=datos)

        return InicioPago(url=url, token=datos['id'], datos=datos)

    def consultar_pago(self, payment_id):
        _, datos = solicitar('GET', f'{API}/v1/payments/{payment_id}', self._headers())
        return self._resultado(datos)

    def consultar(self, transaccion):
        if transaccion.referencia_proveedor:
            return self.consultar_pago(transaccion.referencia_proveedor)

        parametros = urllib.parse.urlencode({
            'external_reference': transaccion.orden_compra,
            'sort': 'date_created',
            'criteria': 'desc',
        })
        _, datos = solicitar('GET', f'{API}/v1/payments/search?{parametros}', self._headers())
        pagos = datos.get('results') or []
        if not pagos:
            return ResultadoPago(estado='pendiente', detalle='Mercado Pago aún no registra el pago.')

        aprobados = [p for p in pagos if p.get('status') == 'approved']
        return self._resultado(aprobados[0] if aprobados else pagos[0])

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

    def reembolsar(self, transaccion, monto):
        try:
            _, datos = solicitar(
                'POST', f'{API}/v1/payments/{transaccion.referencia_proveedor}/refunds',
                self._headers(idempotencia=f'reembolso-{transaccion.codigo}'), json_body={},
            )
        except ErrorProveedor as exc:
            if exc.status is None or exc.status >= 500:
                raise  # sin respuesta clara: no se sabe si se procesó
            return ResultadoReembolso(False, 'Mercado Pago rechazó el reembolso.', exc.datos)

        return ResultadoReembolso(
            datos.get('status') == 'approved', f'Mercado Pago: reembolso {datos.get("status")}', datos
        )
