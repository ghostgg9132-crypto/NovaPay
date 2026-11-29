"""Binance Pay (API para comercios).

El cliente paga desde su app de Binance y el dinero queda en la cuenta de
comercio Binance de la empresa. Credenciales: Binance Merchant Admin Portal
(merchant.binance.com) → Developers → API Key / Secret Key.
"""
import hashlib
import hmac
import json
import secrets
import string
import time

from django.conf import settings

from .base import (
    ErrorProveedor, InicioPago, Proveedor, ResultadoPago,
    ResultadoReembolso, a_decimal, solicitar,
)

API = 'https://bpay.binanceapi.com'

ESTADOS = {
    'PAID': 'aprobada',
    'INITIAL': 'pendiente',
    'PENDING': 'pendiente',
    'CANCELED': 'anulada',
    'EXPIRED': 'anulada',
    'ERROR': 'rechazada',
    'REFUNDING': 'pendiente',        # el reembolso aún no termina: el pago sigue aprobado
    'REFUNDED': 'reembolsada',
    'FULL_REFUNDED': 'reembolsada',
}

MINUTOS_PARA_PAGAR = 60


def firmar(timestamp, nonce, cuerpo, secreto):
    """Firma de Binance Pay: HMAC-SHA512 de 'timestamp\\nnonce\\ncuerpo\\n', en mayúsculas."""
    texto = f'{timestamp}\n{nonce}\n{cuerpo}\n'
    return hmac.new(secreto.encode(), texto.encode('utf-8'), hashlib.sha512).hexdigest().upper()


class BinancePay(Proveedor):
    clave = 'binance'
    nombre = 'Binance Pay'
    descripcion = 'Paga con USDT u otras criptomonedas desde tu app de Binance.'
    metodo = 'criptomoneda'
    moneda_cobro = 'USDT'
    es_prueba = False                 # Binance Pay no tiene ambiente de pruebas público

    def disponible(self):
        return bool(
            getattr(settings, 'BINANCE_PAY_API_KEY', '')
            and getattr(settings, 'BINANCE_PAY_SECRET', '')
        )

    def _llamar(self, ruta, cuerpo):
        texto = json.dumps(cuerpo, separators=(',', ':'), ensure_ascii=False)
        timestamp = str(int(time.time() * 1000))
        nonce = ''.join(secrets.choice(string.ascii_letters) for _ in range(32))
        headers = {
            'BinancePay-Timestamp': timestamp,
            'BinancePay-Nonce': nonce,
            'BinancePay-Certificate-SN': settings.BINANCE_PAY_API_KEY,
            'BinancePay-Signature': firmar(timestamp, nonce, texto, settings.BINANCE_PAY_SECRET),
        }
        _, datos = solicitar('POST', API + ruta, headers, cuerpo_crudo=texto)
        if datos.get('status') != 'SUCCESS':
            raise ErrorProveedor(
                f'Binance Pay respondió {datos.get("code")}: {datos.get("errorMessage", "")}',
                status=400, datos=datos,
            )
        return datos.get('data') or {}

    def iniciar(self, transaccion, url_retorno, url_notificacion):
        enlace = transaccion.enlace
        cuerpo = {
            'env': {'terminalType': 'WEB'},
            'merchantTradeNo': transaccion.orden_compra,
            'orderAmount': format(transaccion.monto_cobrado.quantize(a_decimal('0.01')), 'f'),
            'currency': 'USDT',
            'description': enlace.descripcion[:256],
            'goodsDetails': [{
                'goodsType': '02',
                'goodsCategory': 'Z000',
                'referenceGoodsId': enlace.codigo.hex,
                'goodsName': ''.join(c for c in enlace.descripcion if c not in '\\"')[:256] or 'Pago NovaPay',
            }],
            'orderExpireTime': int((time.time() + MINUTOS_PARA_PAGAR * 60) * 1000),
        }
        if url_retorno.startswith('http'):
            cuerpo['returnUrl'] = url_retorno
            cuerpo['cancelUrl'] = url_retorno
        if url_notificacion.startswith('https://'):
            cuerpo['webhookUrl'] = url_notificacion

        datos = self._llamar('/binancepay/openapi/v3/order', cuerpo)
        if not datos.get('checkoutUrl') or not datos.get('prepayId'):
            raise ErrorProveedor('Binance Pay no entregó un enlace de pago.', datos=datos)

        return InicioPago(url=datos['checkoutUrl'], token=str(datos['prepayId']), datos=datos)

    def consultar(self, transaccion):
        datos = self._llamar('/binancepay/openapi/v2/order/query', {
            'merchantTradeNo': transaccion.orden_compra,
        })
        estado_bn = datos.get('status', '')
        estado = ESTADOS.get(estado_bn, 'pendiente')
        if estado == 'aprobada' and datos.get('currency') not in (None, 'USDT'):
            estado = 'pendiente'

        pago = datos.get('paymentInfo') or {}
        return ResultadoPago(
            estado=estado,
            monto=a_decimal(datos.get('orderAmount')),
            orden_compra=datos.get('merchantTradeNo') or '',
            referencia=str(datos.get('transactionId') or ''),
            tipo_pago=f'Binance Pay {pago.get("payMethod", "")}'.strip(),
            detalle=f'Binance Pay: {estado_bn or "sin estado"}',
            datos=datos,
        )

    def reembolsar(self, transaccion, monto):
        try:
            datos = self._llamar('/binancepay/openapi/order/refund', {
                'refundRequestId': f'R{transaccion.orden_compra}'[:64],
                'prepayId': transaccion.token_proveedor,
                'refundAmount': format(monto.quantize(a_decimal('0.01')), 'f'),
                'refundReason': 'Reembolso solicitado por el comercio',
            })
        except ErrorProveedor as exc:
            if exc.status is None or exc.status >= 500:
                raise
            return ResultadoReembolso(False, 'Binance Pay rechazó el reembolso.', exc.datos)

        # Binance procesa el reembolso después: se confirma desde el admin al verlo en Binance
        return ResultadoReembolso(
            False, 'Binance Pay: reembolso solicitado, pendiente de confirmación', datos, pendiente=True
        )

    def verificar_credenciales(self):
        """Consulta una orden inexistente: si la firma o la clave fallan, Binance responde otro código."""
        try:
            self._llamar('/binancepay/openapi/v2/order/query', {'merchantTradeNo': 'NPVERIFICACION'})
        except ErrorProveedor as exc:
            if (exc.datos or {}).get('code') == '400202':
                return 'credenciales aceptadas'
            raise
        return 'credenciales aceptadas'

