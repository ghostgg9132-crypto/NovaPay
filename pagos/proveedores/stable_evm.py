"""USDT y USDC en Polygon y BNB Smart Chain directo a la billetera de la empresa.

Igual que USDT por TRON: NovaPay solo conoce la dirección pública (la misma
dirección 0x... sirve para ambas redes), cada cobro tiene un monto único y el
pago se reconoce leyendo los eventos Transfer del contrato del token con
JSON-RPC estándar (eth_getLogs). Solo se leen bloques "finalized": un pago
reconocido ya no se puede revertir.

Para no releer la blockchain completa en cada consulta, NovaPay guarda en la
caché hasta qué bloque revisó y las transferencias encontradas; cada consulta
solo lee los bloques nuevos.
"""
import math
import re
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from .base import ErrorProveedor, solicitar
from .billetera import BilleteraPropia, ms

# Evento Transfer(address,address,uint256) de ERC-20
TOPICO_TRANSFER = '0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef'

REDES_EVM = {
    'polygon': {
        'nombre': 'Polygon',
        'chain_id': 137,
        'ajuste_rpc': 'CRIPTO_RPC_POLYGON',
        'rpc': 'https://polygon-bor-rpc.publicnode.com',
        # Algo menos que el tiempo real (~1,5 s): si se equivoca, revisa bloques de más, nunca de menos
        'segundos_bloque': 1.2,
        'margen_sin_finalized': 256,
        'gas': 'POL',
        'explorador': 'https://polygonscan.com/tx/{txid}',
        'tokens': {
            'USDT': ('0xc2132D05D31c914a87C6611C10748AEb04B58e8F', 6),
            'USDC': ('0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359', 6),   # USDC nativo de Circle
        },
    },
    'bsc': {
        'nombre': 'BNB Smart Chain (BEP-20)',
        'chain_id': 56,
        'ajuste_rpc': 'CRIPTO_RPC_BSC',
        'rpc': 'https://bsc-rpc.publicnode.com',
        'segundos_bloque': 0.35,   # real ~0,45 s
        'margen_sin_finalized': 100,
        'gas': 'BNB',
        'explorador': 'https://bscscan.com/tx/{txid}',
        'tokens': {
            'USDT': ('0x55d398326f99059fF775485246999027B3197955', 18),
            'USDC': ('0x8AC76a51cc950d9822D68b83fE1Ad97B32Cd580d', 18),
        },
    },
}

DIRECCION_VALIDA = re.compile(r'^0x[0-9a-fA-F]{40}$')

# Las transferencias encontradas se guardan este tiempo (más que la ventana de pago más larga)
RETENCION = timedelta(days=4)

# Máximo de consultas eth_getLogs por lectura: si falta, se sigue en la próxima
MAX_CONSULTAS = 60


def _lista(valor):
    if isinstance(valor, (list, tuple)):
        return [str(v).strip() for v in valor if str(v).strip()]
    return [v.strip() for v in str(valor or '').split(',') if v.strip()]


class StableEvm(BilleteraPropia):

    def __init__(self, red, token):
        self.red = red
        self.token = token
        config = REDES_EVM[red]
        self.config = config
        self.clave = f'{token.lower()}_{red}'
        self.nombre = f'{token} (red {config["nombre"]})'
        self.descripcion = (
            f'Transfiere {token} por la red {config["nombre"]}. Necesitas un poco de '
            f'{config["gas"]} para la comisión de la red.'
        )
        self.moneda_cobro = token
        self.red_nombre = config['nombre']
        self.explorador_tx = config['explorador']
        self.contrato, self.decimales = config['tokens'][token]
        self.aviso_red = (
            f'Necesitas un poco de {config["gas"]} en tu billetera para pagar la comisión de la red.'
        )

    # ------------------------------------------------------------------
    # Configuración
    # ------------------------------------------------------------------

    @property
    def direccion(self):
        return (getattr(settings, 'CRIPTO_EVM_DIRECCION', '') or '').strip()

    @property
    def url_rpc(self):
        return getattr(settings, self.config['ajuste_rpc'], '') or self.config['rpc']

    def disponible(self):
        redes = [r.lower() for r in _lista(getattr(settings, 'CRIPTO_EVM_REDES', ''))]
        tokens = [t.upper() for t in _lista(getattr(settings, 'CRIPTO_EVM_TOKENS', 'USDT,USDC'))]
        return (
            self.red in redes
            and self.token in tokens
            and bool(DIRECCION_VALIDA.match(self.direccion))
        )

    @property
    def _topico_destino(self):
        return '0x' + '0' * 24 + self.direccion[2:].lower()

    # ------------------------------------------------------------------
    # JSON-RPC
    # ------------------------------------------------------------------

    def rpc(self, metodo, parametros):
        _, datos = solicitar('POST', self.url_rpc, json_body={
            'jsonrpc': '2.0', 'id': 1, 'method': metodo, 'params': parametros,
        })
        if not isinstance(datos, dict):
            raise ErrorProveedor(f'Respuesta inválida del nodo {self.red_nombre}.', datos={'respuesta': datos})
        if datos.get('error'):
            raise ErrorProveedor(
                f'El nodo de {self.red_nombre} respondió con error en {metodo}.', datos=datos,
            )
        return datos.get('result')

    def bloque_seguro(self):
        """(número, timestamp en segundos) del último bloque que ya no se puede revertir."""
        clave = f'novapay:evm:bloque:{self.red}'
        guardado = cache.get(clave)
        if guardado:
            return guardado

        bloque = None
        try:
            bloque = self.rpc('eth_getBlockByNumber', ['finalized', False])
        except ErrorProveedor:
            bloque = None
        if bloque:
            resultado = (int(bloque['number'], 16), int(bloque['timestamp'], 16))
        else:
            # Nodo sin la etiqueta "finalized": se usa un margen de bloques fijo
            ultimo = self.rpc('eth_getBlockByNumber', ['latest', False])
            if not ultimo:
                raise ErrorProveedor(f'El nodo de {self.red_nombre} no entregó el último bloque.')
            numero = int(ultimo['number'], 16) - self.config['margen_sin_finalized']
            margen_segundos = int(self.config['margen_sin_finalized'] * self.config['segundos_bloque'] * 2)
            resultado = (numero, int(ultimo['timestamp'], 16) - margen_segundos)

        cache.set(clave, resultado, 10)
        return resultado

    # ------------------------------------------------------------------
    # Lectura de transferencias
    # ------------------------------------------------------------------

    def transferencias(self, desde, hasta=None):
        ahora = timezone.now()
        hasta = hasta or ahora
        clave = f'novapay:evm:{self.clave}:{self.direccion.lower()}'
        estado = cache.get(clave)

        numero, ts = self.bloque_seguro()
        desde_ms = ms(desde)

        if not estado or estado.get('contrato') != self.contrato.lower() or estado['desde_ms'] > desde_ms:
            # Primera lectura (o se necesita más historia): se estima el bloque inicial
            segundos_atras = max(0, ts - desde_ms // 1000)
            inicio = max(0, numero - math.ceil(segundos_atras / self.config['segundos_bloque']) - 20)
            estado = {
                'contrato': self.contrato.lower(),
                'desde_ms': desde_ms,
                'hasta_bloque': inicio - 1,
                'lista': [],
            }

        nuevas, ultimo_leido, error = self._leer_logs(estado['hasta_bloque'] + 1, numero)
        if error and ultimo_leido == estado['hasta_bloque']:
            raise error

        vistos = {t['txid'] for t in estado['lista']}
        lista = estado['lista'] + [t for t in nuevas if t['txid'] not in vistos]

        limite = ms(ahora - RETENCION)
        estado = {
            'contrato': estado['contrato'],
            'desde_ms': max(estado['desde_ms'], limite),
            'hasta_bloque': ultimo_leido,
            'lista': [t for t in lista if t['timestamp'] >= limite],
        }
        cache.set(clave, estado, int(timedelta(days=7).total_seconds()))

        hasta_ms = ms(hasta)
        return [t for t in estado['lista'] if desde_ms <= t['timestamp'] <= hasta_ms]

    def _leer_logs(self, desde_bloque, hasta_bloque):
        """Devuelve (transferencias, último bloque leído, error o None)."""
        tamano = int(getattr(settings, 'CRIPTO_EVM_BLOQUES_POR_CONSULTA', 5000))
        bloque = desde_bloque
        resultado = []
        tiempos = {}
        consultas = 0

        while bloque <= hasta_bloque and consultas < MAX_CONSULTAS:
            fin = min(bloque + tamano - 1, hasta_bloque)
            consultas += 1
            try:
                logs = self.rpc('eth_getLogs', [{
                    'fromBlock': hex(bloque),
                    'toBlock': hex(fin),
                    'address': self.contrato,
                    'topics': [TOPICO_TRANSFER, None, self._topico_destino],
                }])
                for log in logs or []:
                    normalizada = self._normalizar(log, tiempos)
                    if normalizada:
                        resultado.append(normalizada)
            except ErrorProveedor as exc:
                sin_respuesta = exc.status is None and not exc.datos
                if not sin_respuesta and (exc.status is None or exc.status < 500) and tamano > 100:
                    # Lo más común: el nodo limita cuántos bloques se piden de una vez
                    tamano = max(100, tamano // 2)
                    continue
                return resultado, bloque - 1, exc
            bloque = fin + 1

        return resultado, bloque - 1, None

    def _normalizar(self, log, tiempos):
        temas = log.get('topics') or []
        if (
            log.get('removed')
            or str(log.get('address', '')).lower() != self.contrato.lower()
            or len(temas) != 3
            or str(temas[0]).lower() != TOPICO_TRANSFER
            or str(temas[2]).lower() != self._topico_destino
            or not log.get('transactionHash')
        ):
            return None
        try:
            valor = int(log.get('data') or '0x0', 16)
            numero = int(log['blockNumber'], 16)
        except (TypeError, ValueError):
            return None
        if valor <= 0:
            return None

        if log.get('blockTimestamp'):
            segundos = int(log['blockTimestamp'], 16)
        else:
            if numero not in tiempos:
                bloque = self.rpc('eth_getBlockByNumber', [hex(numero), False])
                tiempos[numero] = int(bloque['timestamp'], 16)
            segundos = tiempos[numero]

        return {
            'txid': log['transactionHash'],
            'monto': Decimal(valor) / Decimal(10 ** self.decimales),
            'desde': '0x' + str(temas[1])[-40:],
            'timestamp': segundos * 1000,
        }

    def verificar_credenciales(self):
        cadena = int(self.rpc('eth_chainId', []), 16)
        if cadena != self.config['chain_id']:
            raise ErrorProveedor(
                f'el nodo {self.url_rpc} es de la red {cadena}, no de {self.red_nombre} ({self.config["chain_id"]}).'
            )
        decimales = int(self.rpc('eth_call', [{'to': self.contrato, 'data': '0x313ce567'}, 'latest']), 16)
        if decimales != self.decimales:
            raise ErrorProveedor(f'el contrato de {self.token} informa {decimales} decimales.')
        numero, _ = self.bloque_seguro()
        self.transferencias(timezone.now() - timedelta(minutes=2))
        return (
            f'billetera {self.direccion[:6]}…{self.direccion[-4:]} consultada en '
            f'{self.red_nombre} (bloque {numero})'
        )
