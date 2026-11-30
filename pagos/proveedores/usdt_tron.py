"""USDT por la red TRON (TRC-20) directo a la billetera de la empresa.

NovaPay solo conoce la DIRECCIÓN PÚBLICA de la billetera: nunca guarda llaves
privadas ni puede mover fondos. Cada cobro recibe un monto único (por ejemplo
10.004217 USDT), reservado en la base de datos para que ningún otro cobro lo
use durante RESERVA_DIAS. NovaPay reconoce el pago leyendo las transferencias
confirmadas que llegan a la billetera (API pública TronGrid), y solo acepta
transferencias hechas dentro de la ventana de tiempo de ese cobro.
"""
import urllib.parse
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from .base import ErrorProveedor, solicitar
from .billetera import (  # noqa: F401  (se reexportan por compatibilidad)
    DECIMALES, FRACCION_MAXIMA, RESERVA_DIAS, VENTANA_TARDIA, BilleteraPropia, ms as _ms,
)

REDES = {
    'mainnet': 'https://api.trongrid.io',
    'nile': 'https://nile.trongrid.io',
    'shasta': 'https://api.shasta.trongrid.io',
}

# Contrato oficial de USDT (Tether) en la red principal de TRON: en mainnet no se puede cambiar
CONTRATO_USDT_MAINNET = 'TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t'

MAX_PAGINAS = 10


class UsdtTron(BilleteraPropia):
    clave = 'usdt_tron'
    nombre = 'USDT (red TRON · TRC-20)'
    descripcion = 'Transfiere USDT desde cualquier billetera o exchange por la red TRON.'
    moneda_cobro = 'USDT'
    red_nombre = 'TRON (TRC-20)'
    tipo_pago = 'USDT TRC-20'
    evento_sin_cobro = 'usdt_sin_cobro'
    explorador_tx = 'https://tronscan.org/#/transaction/{txid}'

    @property
    def red(self):
        return getattr(settings, 'USDT_TRON_RED', 'mainnet')

    @property
    def es_prueba(self):
        return self.red != 'mainnet'

    @property
    def direccion(self):
        return getattr(settings, 'USDT_TRON_DIRECCION', '')

    @property
    def contrato(self):
        if self.red == 'mainnet':
            return CONTRATO_USDT_MAINNET
        return getattr(settings, 'USDT_TRON_CONTRATO', '')

    def disponible(self):
        direccion = self.direccion
        return (
            self.red in REDES
            and bool(self.contrato)
            and len(direccion) == 34 and direccion.startswith('T')
        )

    def transferencias(self, desde, hasta=None):
        """Transferencias confirmadas de USDT a la billetera. Se cachean 10 s para cuidar la cuota."""
        hasta = hasta or timezone.now()
        clave_cache = f'novapay:tron:{self.direccion}:{_ms(desde) // 60000}:{_ms(hasta) // 10000}'
        guardado = cache.get(clave_cache)
        if guardado is not None:
            return guardado

        headers = {}
        clave_api = getattr(settings, 'TRONGRID_API_KEY', '')
        if clave_api:
            headers['TRON-PRO-API-KEY'] = clave_api

        resultado = []
        fingerprint = None
        for _ in range(MAX_PAGINAS):
            parametros = {
                'only_confirmed': 'true',
                'only_to': 'true',
                'limit': 200,
                'contract_address': self.contrato,
                'min_timestamp': _ms(desde),
                'max_timestamp': _ms(hasta),
                'order_by': 'block_timestamp,asc',
            }
            if fingerprint:
                parametros['fingerprint'] = fingerprint
            url = (
                f'{REDES[self.red]}/v1/accounts/{self.direccion}/transactions/trc20?'
                f'{urllib.parse.urlencode(parametros)}'
            )
            _, datos = solicitar('GET', url, headers)
            if datos.get('success') is False:
                raise ErrorProveedor('TronGrid no respondió correctamente.', datos=datos)

            for t in datos.get('data') or []:
                normalizada = self._normalizar(t)
                if normalizada:
                    resultado.append(normalizada)

            fingerprint = (datos.get('meta') or {}).get('fingerprint')
            if not fingerprint:
                break

        cache.set(clave_cache, resultado, 10)
        return resultado

    def _normalizar(self, t):
        """Deja solo transferencias reales de USDT hacia nuestra billetera (descarta las de 0)."""
        token = t.get('token_info') or {}
        if (
            t.get('to') != self.direccion
            or token.get('address') != self.contrato
            or t.get('type', 'Transfer') != 'Transfer'
            or not t.get('transaction_id')
        ):
            return None
        try:
            decimales = int(token.get('decimals', DECIMALES))
            monto = Decimal(str(t.get('value', '0'))) / Decimal(10 ** decimales)
        except Exception:
            return None
        if monto <= 0:
            return None
        return {
            'txid': t['transaction_id'],
            'monto': monto,
            'desde': t.get('from', ''),
            'timestamp': int(t.get('block_timestamp') or 0),
        }

    def verificar_credenciales(self):
        self.transferencias(timezone.now() - timedelta(minutes=1))
        return f'billetera {self.direccion[:6]}…{self.direccion[-4:]} consultada en {self.red}'
