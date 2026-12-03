"""Pruebas de USDT/USDC en Polygon y BSC y de Bitcoin a billetera propia (blockchain simulada)."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from . import proveedores, servicios
from .models import DireccionBitcoin, EnlacePago, EventoPago, Transaccion
from .proveedores.base import ErrorProveedor
from .proveedores.stable_evm import REDES_EVM, TOPICO_TRANSFER
from .tests_cripto import BaseCripto

DIRECCION_EVM = '0x' + 'ab' * 20
USDT_POLYGON = REDES_EVM['polygon']['tokens']['USDT'][0]
USDC_BSC = REDES_EVM['bsc']['tokens']['USDC'][0]


def topico(direccion):
    return '0x' + '0' * 24 + direccion[2:].lower()


def log_transfer(monto, txid, bloque, decimales=6, contrato=USDT_POLYGON, a=DIRECCION_EVM, cuando=None):
    cuando = cuando or timezone.now()
    return {
        'address': contrato.lower(),
        'topics': [TOPICO_TRANSFER, topico('0x' + '11' * 20), topico(a)],
        'data': hex(int(Decimal(monto) * 10 ** decimales)),
        'blockNumber': hex(bloque),
        'blockTimestamp': hex(int(cuando.timestamp())),
        'transactionHash': txid,
        'removed': False,
    }


class NodoFalso:
    """Nodo JSON-RPC simulado: responde finalized, eth_getLogs (con límite de rango) y eth_chainId."""

    def __init__(self, logs=(), bloque=10_000_000, chain_id=137, max_rango=None):
        self.logs = list(logs)
        self.bloque = bloque
        self.chain_id = chain_id
        self.max_rango = max_rango
        self.rangos = []

    def __call__(self, metodo, url, headers=None, json_body=None, **kwargs):
        m, p = json_body['method'], json_body['params']
        if m == 'eth_getBlockByNumber':
            return 200, {'result': {'number': hex(self.bloque), 'timestamp': hex(int(timezone.now().timestamp()))}}
        if m == 'eth_getLogs':
            desde, hasta = int(p[0]['fromBlock'], 16), int(p[0]['toBlock'], 16)
            if self.max_rango and hasta - desde + 1 > self.max_rango:
                return 200, {'error': {'code': -32602, 'message': 'query exceeds max block range'}}
            self.rangos.append((desde, hasta))
            return 200, {'result': [
                l for l in self.logs
                if desde <= int(l['blockNumber'], 16) <= hasta
                and l['address'] == p[0]['address'].lower()
                and l['topics'][2] == p[0]['topics'][2]
            ]}
        if m == 'eth_chainId':
            return 200, {'result': hex(self.chain_id)}
        if m == 'eth_call':
            return 200, {'result': hex(6)}
        raise AssertionError(m)


@override_settings(CRIPTO_EVM_DIRECCION=DIRECCION_EVM, CRIPTO_EVM_REDES='polygon,bsc',
                   CRIPTO_EVM_TOKENS='USDT,USDC',
                   NOVAPAY_MEDIOS_NUEVOS_COBROS=('usdt_polygon', 'usdc_polygon', 'usdt_bsc', 'usdc_bsc'))
class StableEvmTests(BaseCripto):

    def iniciar(self, clave='usdt_polygon'):
        r = self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]), {'proveedor': clave})
        return r, Transaccion.objects.order_by('-creado').first()

    def test_medios_disponibles_y_pagina_de_pago(self):
        claves = {p.clave for p in proveedores.disponibles()}
        self.assertTrue({'usdt_polygon', 'usdc_polygon', 'usdt_bsc', 'usdc_bsc'} <= claves)

        r, t = self.iniciar('usdc_polygon')
        self.assertRedirects(r, reverse('pago_usdt', args=[t.codigo]), fetch_redirect_response=False)
        self.assertEqual(t.moneda_cobro, 'USDC')
        self.assertGreater(t.monto_cobrado, Decimal('20'))
        self.assertLess(t.monto_cobrado, Decimal('20.05'))

        with mock.patch('pagos.proveedores.stable_evm.solicitar', NodoFalso()):
            pagina = self.client.get(reverse('pago_usdt', args=[t.codigo]))
        self.assertContains(pagina, DIRECCION_EVM)
        self.assertContains(pagina, 'Polygon')
        self.assertContains(pagina, 'USDC')

    def test_transferencia_exacta_aprueba_con_18_decimales_en_bsc(self):
        _, t = self.iniciar('usdc_bsc')
        nodo = NodoFalso([log_transfer(t.monto_cobrado, '0xpago', 9_999_990, decimales=18, contrato=USDC_BSC)],
                         chain_id=56)
        with mock.patch('pagos.proveedores.stable_evm.solicitar', nodo):
            r = self.client.post(reverse('pago_usdt', args=[t.codigo]))
        self.assertRedirects(r, reverse('comprobante', args=[t.codigo]))
        t.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')
        self.assertEqual(t.referencia_proveedor, '0xpago')
        self.assertEqual(t.url_explorador, 'https://bscscan.com/tx/0xpago')

    def test_otro_monto_otro_token_u_otro_destino_no_cuentan(self):
        _, t = self.iniciar()
        nodo = NodoFalso([
            log_transfer(t.monto_cobrado - Decimal('0.000001'), '0x1', 9_999_990),
            log_transfer(t.monto_cobrado, '0x2', 9_999_991, contrato='0x' + 'cd' * 20),
            log_transfer(t.monto_cobrado, '0x3', 9_999_992, a='0x' + 'ef' * 20),
        ])
        with mock.patch('pagos.proveedores.stable_evm.solicitar', nodo):
            self.client.post(reverse('pago_usdt', args=[t.codigo]))
        t.refresh_from_db()
        self.assertEqual(t.estado, 'pendiente')

    def test_usdt_de_polygon_no_paga_un_cobro_de_bsc(self):
        _, t = self.iniciar('usdt_bsc')
        # Mismo monto, pero con el contrato de USDT de Polygon: no es el token de esta red
        nodo = NodoFalso([log_transfer(t.monto_cobrado, '0xotra', 9_999_990, decimales=18)], chain_id=56)
        with mock.patch('pagos.proveedores.stable_evm.solicitar', nodo):
            self.client.post(reverse('pago_usdt', args=[t.codigo]))
        t.refresh_from_db()
        self.assertEqual(t.estado, 'pendiente')

    def test_divide_el_rango_si_el_nodo_lo_limita_y_luego_lee_solo_bloques_nuevos(self):
        _, t = self.iniciar()
        nodo = NodoFalso(max_rango=1000)
        evm = proveedores.obtener('usdt_polygon')
        desde = t.creado - timedelta(hours=2)   # ~6.000 bloques de Polygon
        with mock.patch('pagos.proveedores.stable_evm.solicitar', nodo):
            evm.transferencias(desde)
            self.assertGreater(len(nodo.rangos), 5)
            self.assertTrue(all(h - d + 1 <= 1000 for d, h in nodo.rangos))
            ultimo = nodo.rangos[-1][1]
            self.assertEqual(ultimo, nodo.bloque)

            # Llega un bloque nuevo con el pago: solo se lee ese bloque
            nodo.rangos.clear()
            nodo.bloque += 1
            nodo.logs.append(log_transfer(t.monto_cobrado, '0xnuevo', nodo.bloque))
            cache.delete('novapay:evm:bloque:polygon')
            encontradas = evm.transferencias(desde)
        self.assertEqual(nodo.rangos, [(ultimo + 1, ultimo + 1)])
        self.assertEqual([x['txid'] for x in encontradas], ['0xnuevo'])

    def test_conciliacion_aprueba_y_registra_transferencias_sin_cobro(self):
        _, t = self.iniciar()
        hace_rato = timezone.now() - timedelta(minutes=20)
        nodo = NodoFalso([
            log_transfer(t.monto_cobrado, '0xbueno', 9_999_990),
            log_transfer(Decimal('7.5'), '0xhuerfano', 9_999_980, cuando=hace_rato),
        ])
        Transaccion.objects.filter(pk=t.pk).update(creado=timezone.now() - timedelta(minutes=30))
        with mock.patch('pagos.proveedores.stable_evm.solicitar', nodo):
            servicios.conciliar_pendientes()
            servicios.conciliar_pendientes()
        t.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')
        eventos = EventoPago.objects.filter(tipo='cripto_sin_cobro', proveedor='usdt_polygon')
        self.assertEqual(eventos.count(), 1)
        self.assertEqual(eventos.get().datos['txid'], '0xhuerfano')

    def test_reutiliza_el_cobro_abierto(self):
        _, t1 = self.iniciar()
        _, t2 = self.iniciar()
        self.assertEqual(t1.pk, t2.pk)

    @override_settings(CRIPTO_EVM_DIRECCION='0x123')
    def test_direccion_invalida_desactiva(self):
        self.assertIsNone(proveedores.obtener('usdt_polygon'))

    @override_settings(CRIPTO_EVM_REDES='polygon', CRIPTO_EVM_TOKENS='USDT')
    def test_solo_las_redes_y_tokens_configurados(self):
        self.assertIsNotNone(proveedores.obtener('usdt_polygon'))
        self.assertIsNone(proveedores.obtener('usdc_polygon'))
        self.assertIsNone(proveedores.obtener('usdt_bsc'))

    def test_verificar_detecta_nodo_de_otra_red(self):
        evm = proveedores.obtener('usdt_polygon')
        with mock.patch('pagos.proveedores.stable_evm.solicitar', NodoFalso(chain_id=56)):
            with self.assertRaises(ErrorProveedor):
                evm.verificar_credenciales()
        with mock.patch('pagos.proveedores.stable_evm.solicitar', NodoFalso()):
            self.assertIn('Polygon', evm.verificar_credenciales())


# Vector de prueba oficial BIP84 (frase "abandon ... about"): solo la parte pública
ZPUB = 'zpub6rFR7y4Q2AijBEqTUquhVz398htDFrtymD9xYYfG1m4wAcvPhXNfE3EfH1r1ADqtfSdVCToUG868RvUUkgDKf31mGDtKsAYz2oz2AGutZYs'
DIRECCION_0 = 'bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu'
DIRECCION_1 = 'bc1qnjg0jd8228aq7egyzacy8cys3knf9xvrerkf9g'


class ApiBitcoinFalsa:
    def __init__(self, precio=50000, altura=900_000):
        self.precio = precio
        self.altura = altura
        self.txs = {}

    def pagar(self, direccion, satoshis, txid, confirmado=True, altura=None, cuando=None):
        cuando = cuando or timezone.now()
        estado = {'confirmed': False}
        if confirmado:
            estado = {'confirmed': True, 'block_height': altura or self.altura, 'block_time': int(cuando.timestamp())}
        self.txs.setdefault(direccion, []).append({
            'txid': txid, 'status': estado,
            'vout': [{'scriptpubkey_address': direccion, 'value': satoshis},
                     {'scriptpubkey_address': 'bc1qvuelto', 'value': 12345}],
        })

    def __call__(self, metodo, url, headers=None, **kwargs):
        if url.endswith('/v1/prices'):
            return 200, {'USD': self.precio}
        if url.endswith('/blocks/tip/height'):
            return 200, {'valor': self.altura}
        if '/address/' in url:
            direccion = url.split('/address/')[1].split('/')[0]
            return 200, list(self.txs.get(direccion, []))
        raise AssertionError(url)


@override_settings(BITCOIN_ZPUB=ZPUB, BITCOIN_RED='mainnet', BITCOIN_CONFIRMACIONES=1,
                   NOVAPAY_MEDIOS_NUEVOS_COBROS=('bitcoin',))
class BitcoinTests(BaseCripto):

    def setUp(self):
        super().setUp()
        self.api = ApiBitcoinFalsa()
        parche = mock.patch('pagos.proveedores.bitcoin.solicitar', self.api)
        parche.start()
        self.addCleanup(parche.stop)

    def iniciar(self, enlace=None):
        enlace = enlace or self.enlace
        r = self.client.post(reverse('iniciar_pago', args=[enlace.codigo]), {'proveedor': 'bitcoin'})
        return r, Transaccion.objects.filter(enlace=enlace).order_by('-creado').first()

    def sats(self, t):
        return int(t.monto_cobrado * 100_000_000)

    def test_direccion_unica_por_cobro_y_monto_en_btc(self):
        r, t = self.iniciar()
        self.assertRedirects(r, reverse('pago_usdt', args=[t.codigo]), fetch_redirect_response=False)
        self.assertEqual(t.moneda_cobro, 'BTC')
        self.assertEqual(t.monto_cobrado, Decimal('0.0004'))   # 20 USD / 50.000
        self.assertEqual(t.direccion_bitcoin.direccion, DIRECCION_0)

        otro = EnlacePago.objects.create(comercio=self.comercio, descripcion='Otro', monto=Decimal('10'), moneda='USD')
        _, t2 = self.iniciar(otro)
        self.assertEqual(t2.direccion_bitcoin.direccion, DIRECCION_1)

        pagina = self.client.get(reverse('pago_usdt', args=[t.codigo]))
        self.assertContains(pagina, DIRECCION_0)
        self.assertContains(pagina, '0.0004 BTC')

    def test_reutiliza_el_cobro_abierto_sin_gastar_direcciones(self):
        _, t1 = self.iniciar()
        _, t2 = self.iniciar()
        self.assertEqual(t1.pk, t2.pk)
        self.assertEqual(DireccionBitcoin.objects.count(), 1)

    def test_pago_confirmado_aprueba(self):
        _, t = self.iniciar()
        self.api.pagar(DIRECCION_0, self.sats(t), 'txbtc')
        r = self.client.post(reverse('pago_usdt', args=[t.codigo]))
        self.assertRedirects(r, reverse('comprobante', args=[t.codigo]))
        t.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')
        self.assertEqual(t.referencia_proveedor, 'txbtc')
        self.assertEqual(t.url_explorador, 'https://mempool.space/tx/txbtc')

    def test_pago_sin_confirmar_queda_pendiente_y_se_avisa(self):
        _, t = self.iniciar()
        self.api.pagar(DIRECCION_0, self.sats(t), 'txmempool', confirmado=False)
        pagina = self.client.get(reverse('pago_usdt', args=[t.codigo]))
        self.assertContains(pagina, 'esperando confirmación')
        t.refresh_from_db()
        self.assertEqual(t.estado, 'pendiente')

    def test_pocas_confirmaciones_no_aprueban(self):
        _, t = self.iniciar()
        self.api.pagar(DIRECCION_0, self.sats(t), 'tx1conf', altura=self.api.altura)
        with self.settings(BITCOIN_CONFIRMACIONES=3):
            servicios.conciliar_pendientes()
        t.refresh_from_db()
        self.assertEqual(t.estado, 'pendiente')

    def test_pago_incompleto_vencido_queda_en_revision(self):
        _, t = self.iniciar()
        self.api.pagar(DIRECCION_0, self.sats(t) - 1000, 'txcorto')
        servicios.conciliar_pendientes()
        t.refresh_from_db()
        self.assertEqual(t.estado, 'pendiente')   # todavía puede completar

        Transaccion.objects.filter(pk=t.pk).update(creado=timezone.now() - timedelta(minutes=45))
        servicios.conciliar_pendientes()
        t.refresh_from_db()
        self.assertNotEqual(t.estado, 'aprobada')
        self.assertTrue(t.requiere_revision)

    def test_pago_tardio_va_a_revision_y_el_admin_lo_libera(self):
        _, t = self.iniciar()
        Transaccion.objects.filter(pk=t.pk).update(creado=timezone.now() - timedelta(hours=10))
        self.api.pagar(DIRECCION_0, self.sats(t), 'txtarde')   # confirmado ahora: 9 h después del plazo
        servicios.conciliar_pendientes()
        t.refresh_from_db()
        self.assertNotEqual(t.estado, 'aprobada')
        self.assertTrue(t.requiere_revision)
        self.assertEqual(EventoPago.objects.filter(transaccion=t, tipo='bitcoin_revision').count(), 1)

        # El administrador revisa el precio, lo acepta y marca la transacción como revisada
        Transaccion.objects.filter(pk=t.pk).update(requiere_revision=False)
        servicios.conciliar_pendientes()
        t.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')
        self.assertEqual(t.referencia_proveedor, 'txtarde')

    def test_sin_pago_vence(self):
        _, t = self.iniciar()
        Transaccion.objects.filter(pk=t.pk).update(creado=timezone.now() - timedelta(minutes=45))
        servicios.conciliar_pendientes()
        t.refresh_from_db()
        self.assertEqual(t.estado, 'anulada')

    def test_monto_minimo(self):
        barato = EnlacePago.objects.create(comercio=self.comercio, descripcion='B', monto=Decimal('2'), moneda='USD')
        self.iniciar(barato)
        self.assertFalse(Transaccion.objects.filter(enlace=barato, estado='pendiente').exists())
        self.assertEqual(DireccionBitcoin.objects.count(), 0)

    def test_claves_invalidas_desactivan_bitcoin(self):
        xprv = 'xprv9s21ZrQH143K3QTDL4LXw2F7HEK3wJUD2nW2nRk4stbPy6cq3jPPqjiChkVvvNKmPGJxWUtg6LnF5kejMRNNU3TGtRBeJgk33yuGBxrMPHi'
        for valor in ('', 'zpub-no-valida', xprv, 'xpub6CUGRUonZSQ4TWtTMmzXdrXDtypWKiKrhko4egpiMZbpiaQL2jkwSB1icqYh2cfDfVxdx4df189oLKnC5fSwqPfgyP3hooxujYzAu3fDVmz'):
            with self.settings(BITCOIN_ZPUB=valor):
                self.assertIsNone(proveedores.obtener('bitcoin'), valor)

    def test_verificar_credenciales(self):
        texto = proveedores.obtener('bitcoin').verificar_credenciales()
        self.assertIn('bc1qcr8te4', texto)
        self.assertIn('50000', texto)
