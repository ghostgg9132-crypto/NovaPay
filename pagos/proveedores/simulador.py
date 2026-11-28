"""Proveedor simulado para probar NovaPay sin internet. Solo existe en desarrollo."""
from django.conf import settings
from django.urls import reverse

from .base import InicioPago, Proveedor, ResultadoPago, ResultadoReembolso


class Simulador(Proveedor):
    clave = 'simulador'
    nombre = 'Simulador (solo pruebas)'
    descripcion = 'Aprueba o rechaza el pago manualmente. No mueve dinero.'
    metodo = 'otro'
    es_prueba = True

    def disponible(self):
        return bool(getattr(settings, 'NOVAPAY_SIMULADOR', False))

    def iniciar(self, transaccion, url_retorno, url_notificacion):
        url = reverse('simulador_pago', args=[transaccion.codigo])
        return InicioPago(url=url, token=f'SIM-{transaccion.codigo.hex}')

    def consultar(self, transaccion):
        return ResultadoPago(
            estado=transaccion.estado,
            monto=transaccion.monto_cobrado,
            orden_compra=transaccion.orden_compra or '',
        )

    def reembolsar(self, transaccion, monto):
        return ResultadoReembolso(True, 'Simulador: reembolso aprobado')
