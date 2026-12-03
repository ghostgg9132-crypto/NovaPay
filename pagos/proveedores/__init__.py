from django.conf import settings

from .base import ErrorProveedor, InicioPago, ResultadoPago, ResultadoReembolso
from .binance import BinancePay
from .bitcoin import Bitcoin
from .flow import Flow
from .mercadopago import MercadoPago
from .simulador import Simulador
from .stable_evm import StableEvm
from .usdt_tron import UsdtTron
from .webpay import WebpayPlus

_PROVEEDORES = {
    proveedor.clave: proveedor
    for proveedor in (
        MercadoPago(), WebpayPlus(), Flow(), BinancePay(), UsdtTron(),
        StableEvm('polygon', 'USDT'), StableEvm('polygon', 'USDC'),
        StableEvm('bsc', 'USDT'), StableEvm('bsc', 'USDC'),
        Bitcoin(), Simulador(),
    )
}


def habilitado(proveedor):
    """Configurado y, si es de pruebas, solo cuando se permiten pagos de prueba."""
    if not proveedor.disponible():
        return False
    if getattr(proveedor, 'es_prueba', True) and not getattr(settings, 'NOVAPAY_PERMITIR_PRUEBAS', False):
        return False
    return True


def obtener(clave):
    """Devuelve el proveedor si existe y se puede usar para cobrar; si no, None."""
    if clave not in settings.NOVAPAY_MEDIOS_NUEVOS_COBROS:
        return None
    proveedor = _PROVEEDORES.get(clave)
    if proveedor and habilitado(proveedor):
        return proveedor
    return None


def obtener_cualquiera(clave):
    """Devuelve el proveedor aunque esté deshabilitado (para consultar pagos antiguos)."""
    return _PROVEEDORES.get(clave)


def ofrecidos():
    """Medios previstos para nuevos cobros, aunque falte configurar alguno."""
    return [p for p in _PROVEEDORES.values() if p.clave in settings.NOVAPAY_MEDIOS_NUEVOS_COBROS]


def disponibles():
    return [p for p in ofrecidos() if habilitado(p)]


def todos():
    return list(_PROVEEDORES.values())


def claves_billetera_propia():
    """Proveedores que cobran a una billetera de la empresa y se reconocen leyendo la blockchain."""
    return [p.clave for p in _PROVEEDORES.values() if getattr(p, 'billetera_propia', False)]


__all__ = [
    'ErrorProveedor', 'InicioPago', 'ResultadoPago', 'ResultadoReembolso',
    'obtener', 'obtener_cualquiera', 'ofrecidos', 'disponibles', 'todos',
]
