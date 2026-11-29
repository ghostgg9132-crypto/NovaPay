"""Comprueba contra las APIs reales que cada proveedor configurado responde y acepta las credenciales.

Uso:  python manage.py verificar_proveedores
No cobra nada: en Webpay crea una transacción que nunca se paga y en
Mercado Pago una preferencia que nadie usa; en Flow solo consulta.
"""
import uuid

from django.core.management.base import BaseCommand

from pagos import proveedores
from pagos.proveedores.base import ErrorProveedor, solicitar
from pagos.proveedores.flow import URLS as FLOW_URLS
from pagos.proveedores.mercadopago import API as MP_API


class Command(BaseCommand):
    help = 'Verifica la conexión y las credenciales de Webpay, Flow, Mercado Pago, Binance Pay y USDT.'

    def handle(self, *args, **opciones):
        todo_bien = True
        for proveedor in proveedores.todos():
            if proveedor.clave == 'simulador':
                continue
            if not proveedor.disponible():
                self.stdout.write(f'- {proveedor.nombre}: sin credenciales (desactivado)')
                continue

            ambiente = 'PRUEBAS' if getattr(proveedor, 'es_prueba', True) else 'PRODUCCIÓN'
            try:
                if hasattr(proveedor, 'verificar_credenciales'):
                    detalle = proveedor.verificar_credenciales()
                else:
                    detalle = getattr(self, f'_probar_{proveedor.clave}')(proveedor)
                self.stdout.write(self.style.SUCCESS(f'OK {proveedor.nombre} [{ambiente}]: {detalle}'))
            except ErrorProveedor as exc:
                todo_bien = False
                self.stdout.write(self.style.ERROR(
                    f'ERROR {proveedor.nombre} [{ambiente}]: {exc} {exc.datos or ""}'
                ))

        if todo_bien:
            self.stdout.write(self.style.SUCCESS('Todos los proveedores configurados respondieron bien.'))

    def _probar_webpay(self, webpay):
        orden = 'NPTEST' + uuid.uuid4().hex[:20].upper()
        _, datos = solicitar('POST', webpay._url(), webpay._headers(), json_body={
            'buy_order': orden, 'session_id': 'verificacion', 'amount': 1000,
            'return_url': 'https://example.com/retorno',
        })
        if not datos.get('token'):
            raise ErrorProveedor('Webpay no devolvió token.', datos=datos)
        estado = webpay.consultar_token(datos['token'])
        return f'transacción creada y consultada (estado {estado.datos.get("status", "?")})'

    def _probar_flow(self, flow):
        # Consulta un token inexistente: si la firma o la apiKey están mal, Flow responde 401
        import urllib.parse
        parametros = urllib.parse.urlencode(flow._firmados({'token': 'verificacion-novapay'}))
        try:
            solicitar('GET', f'{FLOW_URLS[flow.ambiente]}/payment/getStatus?{parametros}')
        except ErrorProveedor as exc:
            if exc.status == 401:
                raise ErrorProveedor('Flow rechazó la apiKey o la firma (401).', datos=exc.datos)
            return f'credenciales aceptadas (respuesta esperada {exc.status} para token de prueba)'
        return 'credenciales aceptadas'

    def _probar_mercadopago_antiguo(self, mp):
        _, datos = solicitar('POST', f'{MP_API}/checkout/preferences', mp._headers(), json_body={
            'items': [{'title': 'Verificación NovaPay', 'quantity': 1, 'currency_id': 'CLP', 'unit_price': 1000}],
            'external_reference': 'verificacion-novapay',
        })
        if not datos.get('init_point'):
            raise ErrorProveedor('Mercado Pago no devolvió init_point.', datos=datos)
        return 'preferencia de prueba creada'
