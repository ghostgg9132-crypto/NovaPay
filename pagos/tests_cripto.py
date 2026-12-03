"""Pruebas de Binance Pay y USDT a billetera propia (APIs simuladas)."""
import hashlib
import hmac
import json
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from usuarios.models import Usuario
from . import servicios
from .models import EnlacePago, Transaccion
from .proveedores import binance as binance_mod
from .proveedores.usdt_tron import CONTRATO_USDT_MAINNET, UsdtTron

DIRECCION = 'TXYZabcdefghijkmnopqrstuvwxyz12345'  # 34 caracteres, empieza con T


class BaseCripto(TestCase):

    def setUp(self):
        cache.clear()
        self.comercio = Usuario.objects.create_user(
            email='tienda@x.cl', password='x', nombre_comercio='Tienda', aprobado=True
        )
        self.enlace = EnlacePago.objects.create(
            comercio=self.comercio, descripcion='Curso online', monto=Decimal('20.00'), moneda='USD'
        )


def ok(data):
    return (200, {'status': 'SUCCESS', 'code': '000000', 'data': data})


@override_settings(BINANCE_PAY_API_KEY='clave', BINANCE_PAY_SECRET='secreto',
                   NOVAPAY_URL_BASE='https://novatiendabbl.tech', NOVAPAY_MEDIOS_NUEVOS_COBROS=('binance',))
class BinancePayTests(BaseCripto):

    def iniciar(self):
        creado = ok({'prepayId': '987', 'checkoutUrl': 'https://pay.binance.com/checkout/abc'})
        with mock.patch('pagos.proveedores.binance.solicitar', return_value=creado) as api:
            r = self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]),
                                 {'proveedor': 'binance'})
        return r, api, Transaccion.objects.get()

    def test_firma_hmac_sha512(self):
        firma = binance_mod.firmar('1611232922428', 'abc', '{"a":1}', 's')
        esperado = hmac.new(b's', b'1611232922428\nabc\n{"a":1}\n', hashlib.sha512).hexdigest().upper()
        self.assertEqual(firma, esperado)

    def test_crea_orden_en_usdt_y_firma_el_cuerpo_exacto(self):
        r, api, t = self.iniciar()
        self.assertRedirects(r, 'https://pay.binance.com/checkout/abc', fetch_redirect_response=False)
        self.assertEqual(t.moneda_cobro, 'USDT')
        self.assertEqual(t.monto_cobrado, Decimal('20.00'))
        self.assertEqual(t.token_proveedor, '987')

        kwargs = api.call_args.kwargs
        cuerpo = json.loads(kwargs['cuerpo_crudo'])
        self.assertEqual(cuerpo['merchantTradeNo'], t.orden_compra)
        self.assertEqual(cuerpo['orderAmount'], '20.00')
        self.assertEqual(cuerpo['currency'], 'USDT')
        self.assertEqual(cuerpo['webhookUrl'], 'https://novatiendabbl.tech/pagos/webhook/binance/')
        headers = api.call_args.args[2]
        self.assertEqual(headers['BinancePay-Signature'], binance_mod.firmar(
            headers['BinancePay-Timestamp'], headers['BinancePay-Nonce'], kwargs['cuerpo_crudo'], 'secreto'))
        self.assertEqual(len(headers['BinancePay-Nonce']), 32)

    def test_webhook_consulta_la_orden_y_aprueba(self):
        _, _, t = self.iniciar()
        pagado = ok({'merchantTradeNo': t.orden_compra, 'status': 'PAID', 'currency': 'USDT',
                     'orderAmount': '20.00', 'transactionId': 'TX1', 'paymentInfo': {'payMethod': 'FUNDING'}})
        aviso = {'bizType': 'PAY', 'bizStatus': 'PAY_SUCCESS',
                 'data': json.dumps({'merchantTradeNo': t.orden_compra})}
        with mock.patch('pagos.proveedores.binance.solicitar', return_value=pagado):
            r = self.client.post(reverse('webhook_binance'), data=json.dumps(aviso),
                                 content_type='application/json')
        self.assertEqual(r.json()['returnCode'], 'SUCCESS')
        t.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')
        self.assertEqual(t.referencia_proveedor, 'TX1')

    def test_webhook_falso_no_aprueba(self):
        _, _, t = self.iniciar()
        # Alguien manda un aviso "pagado", pero Binance dice que la orden sigue pendiente
        pendiente = ok({'merchantTradeNo': t.orden_compra, 'status': 'INITIAL', 'currency': 'USDT',
                        'orderAmount': '20.00'})
        aviso = {'bizType': 'PAY', 'bizStatus': 'PAY_SUCCESS',
                 'data': json.dumps({'merchantTradeNo': t.orden_compra})}
        with mock.patch('pagos.proveedores.binance.solicitar', return_value=pendiente):
            self.client.post(reverse('webhook_binance'), data=json.dumps(aviso),
                             content_type='application/json')
        t.refresh_from_db()
        self.assertEqual(t.estado, 'pendiente')

    def test_monto_distinto_no_se_aprueba(self):
        _, _, t = self.iniciar()
        pagado = ok({'merchantTradeNo': t.orden_compra, 'status': 'PAID', 'currency': 'USDT',
                     'orderAmount': '1.00'})
        with mock.patch('pagos.proveedores.binance.solicitar', return_value=pagado):
            self.client.get(reverse('retorno_binance', args=[t.codigo]))
        t.refresh_from_db()
        self.assertNotEqual(t.estado, 'aprobada')
        self.assertTrue(t.requiere_revision)

    def test_cobro_en_clp_se_convierte_a_usdt(self):
        self.enlace.moneda = 'CLP'
        self.enlace.monto = Decimal('19000')
        self.enlace.save()
        with mock.patch('pagos.views.consultar_dolar_api', return_value=(Decimal('950'), 'hoy')):
            _, _, t = self.iniciar()
        self.assertEqual(t.monto_cobrado, Decimal('20.00'))
        self.assertEqual(t.tasa_cambio, Decimal('950'))

    def test_reembolso_queda_en_proceso(self):
        _, _, t = self.iniciar()
        servicios.aplicar_resultado(t.pk, servicios.proveedores.ResultadoPago(
            estado='aprobada', monto=Decimal('20.00'), orden_compra=t.orden_compra), 'prueba')
        with mock.patch('pagos.proveedores.binance.solicitar', return_value=ok({'refundRequestId': 'R'})):
            servicios.reembolsar(t.pk)
        t.refresh_from_db()
        self.assertTrue(t.reembolso_en_proceso)
        self.assertEqual(t.estado, 'aprobada')

    def test_reembolso_en_curso_no_marca_reembolsado_y_luego_confirma(self):
        _, _, t = self.iniciar()
        servicios.aplicar_resultado(t.pk, servicios.proveedores.ResultadoPago(
            estado='aprobada', monto=Decimal('20.00'), orden_compra=t.orden_compra), 'prueba')
        with mock.patch('pagos.proveedores.binance.solicitar', return_value=ok({'refundRequestId': 'R'})):
            servicios.reembolsar(t.pk)
        refunding = ok({'merchantTradeNo': t.orden_compra, 'status': 'REFUNDING', 'currency': 'USDT',
                        'orderAmount': '20.00'})
        aviso = json.dumps({'bizType': 'PAY_REFUND', 'data': json.dumps({'merchantTradeNo': t.orden_compra})})
        with mock.patch('pagos.proveedores.binance.solicitar', return_value=refunding):
            self.client.post(reverse('webhook_binance'), data=aviso, content_type='application/json')
        t.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')

        refunded = ok({'merchantTradeNo': t.orden_compra, 'status': 'REFUNDED', 'currency': 'USDT',
                       'orderAmount': '20.00'})
        with mock.patch('pagos.proveedores.binance.solicitar', return_value=refunded):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(reverse('webhook_binance'), data=aviso, content_type='application/json')
        t.refresh_from_db()
        self.assertEqual(t.estado, 'reembolsada')
        self.assertFalse(t.reembolso_en_proceso)
        self.assertFalse(t.requiere_revision)

    def test_error_de_binance(self):
        error = (200, {'status': 'FAIL', 'code': '400002', 'errorMessage': 'firma'})
        with mock.patch('pagos.proveedores.binance.solicitar', return_value=error):
            r = self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]), {'proveedor': 'binance'})
        self.assertRedirects(r, reverse('detalle_pago', args=[self.enlace.codigo]))
        self.assertEqual(Transaccion.objects.get().estado, 'rechazada')


def transferencia(monto, txid='abc123', a=DIRECCION, contrato=CONTRATO_USDT_MAINNET, cuando=None):
    cuando = cuando or timezone.now()
    return {
        'transaction_id': txid, 'from': 'TOrigen1111111111111111111111111111', 'to': a,
        'type': 'Transfer', 'value': str(int(Decimal(monto) * 10 ** 6)),
        'token_info': {'address': contrato, 'decimals': 6, 'symbol': 'USDT'},
        'block_timestamp': int(cuando.timestamp() * 1000),
    }


@override_settings(USDT_TRON_DIRECCION=DIRECCION, USDT_TRON_RED='mainnet',
                   NOVAPAY_MEDIOS_NUEVOS_COBROS=('usdt_tron',))
class UsdtTronTests(BaseCripto):

    def iniciar(self):
        r = self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]), {'proveedor': 'usdt_tron'})
        return r, Transaccion.objects.order_by('-creado').first()

    def test_monto_unico_y_pagina_de_pago(self):
        r, t = self.iniciar()
        self.assertRedirects(r, reverse('pago_usdt', args=[t.codigo]), fetch_redirect_response=False)
        self.assertEqual(t.moneda_cobro, 'USDT')
        self.assertGreater(t.monto_cobrado, Decimal('20'))
        self.assertLess(t.monto_cobrado, Decimal('20.05'))
        self.assertFalse(t.es_prueba)

        with mock.patch('pagos.proveedores.usdt_tron.solicitar', return_value=(200, {'data': []})):
            pagina = self.client.get(reverse('pago_usdt', args=[t.codigo]))
        self.assertContains(pagina, DIRECCION)
        self.assertContains(pagina, format(t.monto_cobrado.normalize(), 'f'))
        self.assertContains(pagina, '<svg')

    def test_dos_cobros_nunca_tienen_el_mismo_monto(self):
        montos = []
        for i in range(30):
            t = Transaccion.objects.create(enlace=self.enlace, monto=20, monto_cobrado=Decimal('20.00'),
                                           proveedor='usdt_tron', moneda_cobro='USDT', orden_compra=f'NPU{i}')
            montos.append(UsdtTron().reservar_monto(t))
        self.assertEqual(len(set(montos)), 30)
        from .models import ReservaMontoUsdt
        self.assertEqual(ReservaMontoUsdt.objects.count(), 30)

    def test_transferencia_exacta_aprueba(self):
        _, t = self.iniciar()
        datos = {'data': [transferencia(t.monto_cobrado, 'tx-ok')]}
        with mock.patch('pagos.proveedores.usdt_tron.solicitar', return_value=(200, datos)):
            r = self.client.post(reverse('pago_usdt', args=[t.codigo]))
        self.assertRedirects(r, reverse('comprobante', args=[t.codigo]))
        t.refresh_from_db()
        self.enlace.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')
        self.assertEqual(t.referencia_proveedor, 'tx-ok')
        self.assertEqual(self.enlace.estado, 'pagado')

    def test_monto_distinto_otra_billetera_u_otro_token_no_cuentan(self):
        _, t = self.iniciar()
        datos = {'data': [
            transferencia(t.monto_cobrado - Decimal('0.000001'), 'tx1'),
            transferencia(t.monto_cobrado, 'tx2', a='TOtraBilletera1111111111111111111'),
            transferencia(t.monto_cobrado, 'tx3', contrato='TTokenFalso111111111111111111111'),
        ]}
        with mock.patch('pagos.proveedores.usdt_tron.solicitar', return_value=(200, datos)):
            self.client.post(reverse('pago_usdt', args=[t.codigo]))
        t.refresh_from_db()
        self.assertEqual(t.estado, 'pendiente')

    def test_cobro_viejo_no_se_queda_con_pago_nuevo(self):
        # Cobro anulado hace 4 días con el mismo monto que uno de hoy
        viejo_enlace = EnlacePago.objects.create(comercio=self.comercio, descripcion='V', monto=20, moneda='USD')
        viejo = Transaccion.objects.create(enlace=viejo_enlace, monto=20, monto_cobrado=Decimal('20.004217'),
                                           moneda_cobro='USDT', proveedor='usdt_tron', orden_compra='NPVIEJO',
                                           estado='anulada')
        Transaccion.objects.filter(pk=viejo.pk).update(creado=timezone.now() - timedelta(days=4))
        datos = {'data': [transferencia(Decimal('20.004217'), 'tx-hoy')]}
        with mock.patch('pagos.proveedores.usdt_tron.solicitar', return_value=(200, datos)):
            self.client.post(reverse('pago_usdt', args=[viejo.codigo]))
            servicios.conciliar_pendientes()
        viejo.refresh_from_db()
        self.assertEqual(viejo.estado, 'anulada')
        self.assertEqual(viejo.referencia_proveedor, '')

    def test_transferencia_anterior_al_cobro_no_cuenta(self):
        _, t = self.iniciar()
        antes = timezone.now() - timedelta(hours=3)
        datos = {'data': [transferencia(t.monto_cobrado, 'tx-antigua', cuando=antes)]}
        with mock.patch('pagos.proveedores.usdt_tron.solicitar', return_value=(200, datos)):
            self.client.post(reverse('pago_usdt', args=[t.codigo]))
        t.refresh_from_db()
        self.assertEqual(t.estado, 'pendiente')

    def test_referencia_duplicada_bloqueada_en_base_de_datos(self):
        from django.db import IntegrityError, transaction as db_tx
        a = Transaccion.objects.create(enlace=self.enlace, monto=20, monto_cobrado=1, proveedor='usdt_tron',
                                       orden_compra='NPA', referencia_proveedor='tx-x')
        with self.assertRaises(IntegrityError), db_tx.atomic():
            Transaccion.objects.create(enlace=self.enlace, monto=20, monto_cobrado=2, proveedor='usdt_tron',
                                       orden_compra='NPB', referencia_proveedor='tx-x')
        self.assertTrue(a.pk)

    def test_aplicar_resultado_rechaza_referencia_usada(self):
        a = Transaccion.objects.create(enlace=self.enlace, monto=20, monto_cobrado=Decimal('20.1'),
                                       proveedor='usdt_tron', orden_compra='NPA', referencia_proveedor='tx-y',
                                       estado='aprobada')
        otro = EnlacePago.objects.create(comercio=self.comercio, descripcion='X', monto=20, moneda='USD')
        b = Transaccion.objects.create(enlace=otro, monto=20, monto_cobrado=Decimal('20.1'),
                                       proveedor='usdt_tron', orden_compra='NPB')
        servicios.aplicar_resultado(b.pk, servicios.proveedores.ResultadoPago(
            estado='aprobada', monto=Decimal('20.1'), orden_compra='NPB', referencia='tx-y'), 'prueba')
        b.refresh_from_db()
        self.assertEqual(b.estado, 'pendiente')
        self.assertTrue(a.pk)

    def test_reutiliza_el_cobro_abierto_del_mismo_enlace(self):
        _, t1 = self.iniciar()
        _, t2 = self.iniciar()
        self.assertEqual(t1.pk, t2.pk)
        self.assertEqual(Transaccion.objects.count(), 1)

    def test_limite_de_intentos_por_ip(self):
        for _ in range(20):
            self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]), {'proveedor': 'binance'})
        r = self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]), {'proveedor': 'usdt_tron'})
        self.assertRedirects(r, reverse('detalle_pago', args=[self.enlace.codigo]))
        self.assertEqual(Transaccion.objects.filter(proveedor='usdt_tron').count(), 0)

    def test_transferencia_sin_cobro_queda_registrada(self):
        from .models import EventoPago
        _, t = self.iniciar()
        hace_rato = timezone.now() - timedelta(minutes=20)
        datos = {'data': [transferencia(Decimal('5.5'), 'tx-huerfana', cuando=hace_rato)]}
        with mock.patch('pagos.proveedores.usdt_tron.solicitar', return_value=(200, datos)):
            Transaccion.objects.filter(pk=t.pk).update(creado=timezone.now() - timedelta(minutes=30))
            servicios.conciliar_pendientes()
            cache.clear()
            servicios.conciliar_pendientes()
        self.assertEqual(EventoPago.objects.filter(tipo='usdt_sin_cobro').count(), 1)

    def test_paginacion_y_transferencias_de_cero(self):
        _, t = self.iniciar()
        pagina1 = {'data': [transferencia(Decimal('0'), 'tx-cero')], 'meta': {'fingerprint': 'sig'}}
        pagina2 = {'data': [transferencia(t.monto_cobrado, 'tx-pag2')], 'meta': {}}
        with mock.patch('pagos.proveedores.usdt_tron.solicitar',
                        side_effect=[(200, pagina1), (200, pagina2)]):
            self.client.post(reverse('pago_usdt', args=[t.codigo]))
        t.refresh_from_db()
        self.assertEqual(t.referencia_proveedor, 'tx-pag2')

    def test_en_mainnet_no_se_acepta_otro_contrato(self):
        with self.settings(USDT_TRON_CONTRATO='TTokenFalso111111111111111111111'):
            self.assertEqual(UsdtTron().contrato, CONTRATO_USDT_MAINNET)

    def test_una_transferencia_no_paga_dos_cobros(self):
        _, t1 = self.iniciar()
        datos = {'data': [transferencia(t1.monto_cobrado, 'tx-unica')]}
        with mock.patch('pagos.proveedores.usdt_tron.solicitar', return_value=(200, datos)):
            self.client.post(reverse('pago_usdt', args=[t1.codigo]))
        # Otro cobro al que se le forzó el mismo monto no puede reutilizar esa transferencia
        otro = EnlacePago.objects.create(comercio=self.comercio, descripcion='X', monto=20, moneda='USD')
        t2 = Transaccion.objects.create(enlace=otro, monto=20, monto_cobrado=t1.monto_cobrado,
                                        moneda_cobro='USDT', proveedor='usdt_tron', orden_compra='NPOTRO')
        cache.clear()
        t1.refresh_from_db()
        self.assertEqual(t1.referencia_proveedor, 'tx-unica')
        with mock.patch('pagos.proveedores.usdt_tron.solicitar', return_value=(200, datos)):
            self.client.post(reverse('pago_usdt', args=[t2.codigo]))
        t2.refresh_from_db()
        self.assertEqual(t2.estado, 'pendiente')

    def test_vence_y_luego_se_acredita_pago_tardio(self):
        _, t = self.iniciar()
        Transaccion.objects.filter(pk=t.pk).update(creado=timezone.now() - timedelta(minutes=90))
        with mock.patch('pagos.proveedores.usdt_tron.solicitar', return_value=(200, {'data': []})):
            servicios.conciliar_pendientes()
        t.refresh_from_db()
        self.assertEqual(t.estado, 'anulada')

        cache.clear()
        datos = {'data': [transferencia(t.monto_cobrado, 'tx-tarde')]}
        with mock.patch('pagos.proveedores.usdt_tron.solicitar', return_value=(200, datos)):
            servicios.conciliar_pendientes()
        t.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')

    def test_reembolso_es_manual(self):
        _, t = self.iniciar()
        datos = {'data': [transferencia(t.monto_cobrado, 'tx-r')]}
        with mock.patch('pagos.proveedores.usdt_tron.solicitar', return_value=(200, datos)):
            self.client.post(reverse('pago_usdt', args=[t.codigo]))
        servicios.reembolsar(t.pk)
        t.refresh_from_db()
        self.assertTrue(t.reembolso_en_proceso)
        self.assertIn('manual', t.detalle_estado.lower())

    @override_settings(USDT_TRON_DIRECCION='no-es-una-direccion')
    def test_direccion_invalida_desactiva_el_medio(self):
        from . import proveedores
        self.assertIsNone(proveedores.obtener('usdt_tron'))

    @override_settings(USDT_TRON_RED='nile', USDT_TRON_CONTRATO='TContratoNile11111111111111111111',
                       NOVAPAY_PERMITIR_PRUEBAS=False)
    def test_red_de_pruebas_bloqueada_en_produccion(self):
        from . import proveedores
        self.assertIsNone(proveedores.obtener('usdt_tron'))
