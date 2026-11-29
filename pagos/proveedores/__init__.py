from .base import ErrorProveedor, InicioPago, ResultadoPago, ResultadoReembolso
from .binance import BinancePay
from .flow import Flow
from .mercadopago import MercadoPago
from .simulador import Simulador
from .usdt_tron import UsdtTron
from .webpay import WebpayPlus

_PROVEEDORES = {
    proveedor.clave: proveedor
    for proveedor in (MercadoPago(), WebpayPlus(), Flow(), BinancePay(), UsdtTron(), Simulador())
}


def habilitado(proveedor):
    """Configurado y, si es de pruebas, solo cuando se permiten pagos de prueba."""
    from django.conf import settings
    if not proveedor.disponible():
        return False
    if getattr(proveedor, 'es_prueba', True) and not getattr(settings, 'NOVAPAY_PERMITIR_PRUEBAS', False):
        return False
    return True


def obtener(clave):
    """Devuelve el proveedor si existe y se puede usar para cobrar; si no, None."""
    proveedor = _PROVEEDORES.get(clave)
    if proveedor and habilitado(proveedor):
        return proveedor
    return None


def obtener_cualquiera(clave):
    """Devuelve el proveedor aunque esté deshabilitado (para consultar pagos antiguos)."""
    return _PROVEEDORES.get(clave)


def disponibles():
    return [p for p in _PROVEEDORES.values() if habilitado(p)]


def todos():
    return list(_PROVEEDORES.values())


__all__ = [
    'ErrorProveedor', 'InicioPago', 'ResultadoPago', 'ResultadoReembolso',
    'obtener', 'obtener_cualquiera', 'disponibles', 'todos',
]
