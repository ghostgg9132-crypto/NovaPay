"""Flow.cl (https://developers.flow.cl/api).

Para pruebas crea una cuenta en https://sandbox.flow.cl y usa su apiKey/secretKey.
"""
import hashlib
import hmac
import urllib.parse

from django.conf import settings

from .base import (
    ErrorProveedor, InicioPago, Proveedor, ResultadoPago,
    ResultadoReembolso, a_decimal, solicitar,
)

URLS = {
    'sandbox': 'https://sandbox.flow.cl/api',
    'produccion': 'https://www.flow.cl/api',
}

ESTADOS = {1: 'pendiente', 2: 'aprobada', 3: 'rechazada', 4: 'anulada'}


def firmar(parametros, secreto):
    """Firma de Flow: nombres ordenados, nombre+valor concatenados, HMAC-SHA256."""
    texto = ''.join(f'{clave}{parametros[clave]}' for clave in sorted(parametros))
    return hmac.new(secreto.encode(), texto.encode(), hashlib.sha256).hexdigest()


class Flow(Proveedor):
    clave = 'flow'
    nombre = 'Flow'
    descripcion = 'Webpay, Mach, Khipu, transferencias y más (Flow.cl).'
    metodo = 'otro'

    @property
    def ambiente(self):
        return getattr(settings, 'FLOW_AMBIENTE', 'sandbox')

    @property
    def es_prueba(self):
        return self.ambiente != 'produccion'

    def disponible(self):
        return bool(
            getattr(settings, 'FLOW_API_KEY', '')
            and getattr(settings, 'FLOW_SECRET_KEY', '')
            and self.ambiente in URLS
        )

    def _firmados(self, parametros):
        parametros = {k: v for k, v in parametros.items() if v not in (None, '')}
        parametros['apiKey'] = settings.FLOW_API_KEY
        parametros['s'] = firmar(parametros, settings.FLOW_SECRET_KEY)
        return parametros

    def iniciar(self, transaccion, url_retorno, url_notificacion):
        email = transaccion.email_pagador or transaccion.enlace.comercio.email
        _, datos = solicitar('POST', URLS[self.ambiente] + '/payment/create', form=self._firmados({
            'commerceOrder': transaccion.orden_compra,
            'subject': transaccion.enlace.descripcion[:250],
            'currency': 'CLP',
            'amount': int(transaccion.monto_cobrado),
            'email': email,
            'urlConfirmation': url_notificacion,
            'urlReturn': url_retorno,
        }))

        if not datos.get('url') or not datos.get('token'):
            raise ErrorProveedor('Flow no entregó un enlace de pago.', datos=datos)

        token = datos['token']
        return InicioPago(url=f'{datos["url"]}?token={token}', token=token, datos=datos)

    def consultar_token(self, token):
        parametros = urllib.parse.urlencode(self._firmados({'token': token}))
        _, datos = solicitar('GET', f'{URLS[self.ambiente]}/payment/getStatus?{parametros}')

        pago = datos.get('paymentData') or {}
        return ResultadoPago(
            estado=ESTADOS.get(datos.get('status'), 'pendiente'),
            monto=a_decimal(datos.get('amount')),
            orden_compra=str(datos.get('commerceOrder') or ''),
            referencia=str(datos.get('flowOrder') or ''),
            tipo_pago=pago.get('media') or '',
            detalle=f'Flow: estado {datos.get("status")}',
            datos=datos,
        )

    def consultar(self, transaccion):
        if not transaccion.token_proveedor:
            return ResultadoPago(estado='anulada', detalle='El pago nunca se inició en Flow.')
        return self.consultar_token(transaccion.token_proveedor)

    def reembolsar(self, transaccion, monto):
        email = transaccion.email_pagador or transaccion.enlace.comercio.email
        try:
            _, datos = solicitar('POST', URLS[self.ambiente] + '/refund/create', form=self._firmados({
                'refundCommerceOrder': f'R{transaccion.orden_compra}'[:45],
                'receiverEmail': email,
                'amount': int(monto),
                'urlCallBack': getattr(settings, 'NOVAPAY_URL_BASE', '').rstrip('/') + '/pagos/webhook/flow/reembolso/',
                'commerceTrxId': transaccion.orden_compra,
                'flowTrxId': transaccion.referencia_proveedor,
            }))
        except ErrorProveedor as exc:
            if exc.status is None or exc.status >= 500:
                raise  # sin respuesta clara: no se sabe si se procesó
            return ResultadoReembolso(False, 'Flow rechazó el reembolso.', exc.datos)

        estado = datos.get('status', '')
        if estado in ('accepted', 'refunded'):
            return ResultadoReembolso(True, f'Flow: reembolso {estado}', datos)
        if estado == 'created':
            # Flow lo procesa después; se confirma desde el admin al verlo en el panel de Flow
            return ResultadoReembolso(False, 'Flow: reembolso creado, pendiente de aceptación', datos, pendiente=True)
        return ResultadoReembolso(False, f'Flow: reembolso {estado}', datos)
