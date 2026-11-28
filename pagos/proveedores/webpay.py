"""Transbank Webpay Plus (API REST v1.2).

Ambiente de integración: credenciales públicas de Transbank, no cobra dinero real.
Tarjetas de prueba: https://www.transbankdevelopers.cl/documentacion/como_empezar#tarjetas-de-prueba
"""
from django.conf import settings

from .base import (
    ErrorProveedor, InicioPago, Proveedor, ResultadoPago,
    ResultadoReembolso, a_decimal, solicitar,
)

URLS = {
    'integracion': 'https://webpay3gint.transbank.cl',
    'produccion': 'https://webpay3g.transbank.cl',
}

RUTA = '/rswebpaytransaction/api/webpay/v1.2/transactions'

# Credenciales públicas del ambiente de integración (las publica Transbank)
CODIGO_INTEGRACION = '597055555532'
API_KEY_INTEGRACION = '579B532A7440BB0C9079DED94D31EA1615BACEB56610332264630D42D0A36B1C'

TIPOS_PAGO = {
    'VD': 'Débito',
    'VP': 'Prepago',
    'VN': 'Crédito',
    'VC': 'Crédito en cuotas',
    'SI': 'Crédito 3 cuotas sin interés',
    'S2': 'Crédito 2 cuotas sin interés',
    'NC': 'Crédito N cuotas sin interés',
}


class WebpayPlus(Proveedor):
    clave = 'webpay'
    nombre = 'Webpay Plus'
    descripcion = 'Tarjetas de débito, crédito y prepago (Transbank).'
    metodo = 'tarjeta'

    @property
    def ambiente(self):
        return getattr(settings, 'WEBPAY_AMBIENTE', 'integracion')

    @property
    def codigo_comercio(self):
        valor = getattr(settings, 'WEBPAY_CODIGO_COMERCIO', '')
        if not valor and self.ambiente == 'integracion':
            return CODIGO_INTEGRACION
        return valor

    @property
    def api_key(self):
        valor = getattr(settings, 'WEBPAY_API_KEY', '')
        if not valor and self.ambiente == 'integracion':
            return API_KEY_INTEGRACION
        return valor

    @property
    def es_prueba(self):
        return self.ambiente != 'produccion'

    def disponible(self):
        return (
            getattr(settings, 'WEBPAY_HABILITADO', True)
            and self.ambiente in URLS
            and bool(self.codigo_comercio and self.api_key)
        )

    def _url(self, sufijo=''):
        return URLS[self.ambiente] + RUTA + sufijo

    def _headers(self):
        return {
            'Tbk-Api-Key-Id': self.codigo_comercio,
            'Tbk-Api-Key-Secret': self.api_key,
        }

    def iniciar(self, transaccion, url_retorno, url_notificacion):
        _, datos = solicitar('POST', self._url(), self._headers(), json_body={
            'buy_order': transaccion.orden_compra,
            'session_id': str(transaccion.codigo)[:61],
            'amount': int(transaccion.monto_cobrado),
            'return_url': url_retorno,
        })

        token = datos.get('token')
        url = datos.get('url')
        if not token or not url:
            raise ErrorProveedor('Webpay no entregó un token de pago.', datos=datos)

        # Webpay exige enviar el token por POST en el campo token_ws
        return InicioPago(
            url=url, token=token, metodo_http='POST',
            campos={'token_ws': token}, datos=datos,
        )

    def confirmar(self, token):
        """Confirma (commit) la transacción. Solo se puede hacer una vez."""
        try:
            _, datos = solicitar('PUT', self._url(f'/{token}'), self._headers(), json_body={})
        except ErrorProveedor as exc:
            # Si ya estaba confirmada o falló el commit, se consulta el estado real
            if exc.status in (400, 404, 409, 422):
                return self.consultar_token(token)
            raise
        return self._resultado(datos)

    def consultar_token(self, token):
        _, datos = solicitar('GET', self._url(f'/{token}'), self._headers())
        return self._resultado(datos)

    def consultar(self, transaccion):
        if not transaccion.token_proveedor:
            return ResultadoPago(estado='anulada', detalle='El pago nunca se inició en Webpay.')
        return self.consultar_token(transaccion.token_proveedor)

    def _resultado(self, datos):
        estado_tbk = datos.get('status', '')
        codigo_respuesta = datos.get('response_code')

        if estado_tbk == 'AUTHORIZED' and codigo_respuesta == 0:
            estado = 'aprobada'
        elif estado_tbk in ('INITIALIZED', ''):
            estado = 'pendiente'
        elif estado_tbk in ('REVERSED', 'NULLIFIED'):
            estado = 'reembolsada'
        elif estado_tbk == 'PARTIALLY_NULLIFIED':
            estado = 'aprobada'
        else:
            estado = 'rechazada'

        tarjeta = (datos.get('card_detail') or {}).get('card_number') or ''
        tipo = datos.get('payment_type_code') or ''

        return ResultadoPago(
            estado=estado,
            monto=a_decimal(datos.get('amount')),
            orden_compra=datos.get('buy_order') or '',
            referencia=datos.get('buy_order') or '',
            codigo_autorizacion=datos.get('authorization_code') or '',
            ultimos_digitos=str(tarjeta)[-4:],
            tipo_pago=TIPOS_PAGO.get(tipo, tipo),
            cuotas=datos.get('installments_number') or None,
            detalle=f'Webpay: {estado_tbk or "sin estado"} (código {codigo_respuesta})',
            datos=datos,
        )

    def reembolsar(self, transaccion, monto):
        try:
            _, datos = solicitar(
                'POST', self._url(f'/{transaccion.token_proveedor}/refunds'),
                self._headers(), json_body={'amount': int(monto)},
            )
        except ErrorProveedor as exc:
            if exc.status is None or exc.status >= 500:
                raise  # sin respuesta clara: no se sabe si se procesó
            return ResultadoReembolso(False, 'Webpay rechazó el reembolso.', exc.datos)

        tipo = datos.get('type')
        exitoso = tipo == 'REVERSED' or (tipo == 'NULLIFIED' and datos.get('response_code') == 0)
        return ResultadoReembolso(exitoso, f'Webpay: {tipo}', datos)
