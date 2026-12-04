"""Pruebas de la pasarela: se simulan las APIs de los proveedores."""
import hashlib
import hmac
import io
import json
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from usuarios.models import Usuario
from . import servicios
from .models import EnlacePago, Liquidacion, Transaccion
from .proveedores import ResultadoPago, flow as flow_mod
from .proveedores.base import ErrorProveedor
from .proveedores.mercadopago import firma_valida


def respuesta_commit(orden, monto, estado='AUTHORIZED', codigo=0):
    return {
        'vci': 'TSY', 'amount': monto, 'status': estado, 'buy_order': orden,
        'session_id': 's', 'card_detail': {'card_number': '6623'},
        'accounting_date': '1128', 'transaction_date': '2026-11-28T04:00:00Z',
        'authorization_code': '1213', 'payment_type_code': 'VN',
        'response_code': codigo, 'installments_number': 0,
    }


class BasePasarela(TestCase):

    def setUp(self):
        cache.clear()
        self.comercio = Usuario.objects.create_user(
            email='tienda@x.cl', password='x', nombre_comercio='Tienda', aprobado=True
        )
        self.enlace = EnlacePago.objects.create(
            comercio=self.comercio, descripcion='Polera', monto=Decimal('15000'), moneda='CLP'
        )

    def iniciar(self, proveedor='webpay', email='cliente@x.cl', respuesta=None):
        respuesta = respuesta or {'token': 'tok123', 'url': 'https://webpay3gint.transbank.cl/webpayserver/initTransaction'}
        with mock.patch('pagos.proveedores.webpay.solicitar', return_value=(200, respuesta)):
            return self.client.post(
                reverse('iniciar_pago', args=[self.enlace.codigo]),
                {'proveedor': proveedor, 'email': email},
            )


@override_settings(WEBPAY_AMBIENTE='integracion', NOVAPAY_URL_BASE='https://novapay.test',
                   NOVAPAY_MEDIOS_NUEVOS_COBROS=('webpay',))
class WebpayTests(BasePasarela):

    def test_iniciar_crea_transaccion_y_envia_token_por_post(self):
        respuesta = self.iniciar()
        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, 'name="token_ws" value="tok123"')

        t = Transaccion.objects.get()
        self.assertEqual(t.estado, 'pendiente')
        self.assertEqual(t.monto_cobrado, Decimal('15000'))
        self.assertEqual(t.token_proveedor, 'tok123')
        self.assertTrue(t.orden_compra.startswith('NP'))
        self.assertLessEqual(len(t.orden_compra), 26)

    def test_retorno_aprobado_marca_pagado_y_avisa(self):
        self.iniciar()
        t = Transaccion.objects.get()
        with mock.patch('pagos.proveedores.webpay.solicitar',
                        return_value=(200, respuesta_commit(t.orden_compra, 15000))):
            with self.captureOnCommitCallbacks(execute=True):
                respuesta = self.client.get(reverse('retorno_webpay'), {'token_ws': 'tok123'})

        self.assertRedirects(respuesta, reverse('comprobante', args=[t.codigo]))
        t.refresh_from_db()
        self.enlace.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')
        self.assertEqual(t.codigo_autorizacion, '1213')
        self.assertEqual(t.ultimos_digitos, '6623')
        self.assertEqual(t.tipo_pago, 'Crédito')
        self.assertEqual(t.comision, Decimal('3750.00'))
        self.assertEqual(self.enlace.estado, 'pagado')
        self.assertEqual(len(mail.outbox), 1)

    def test_retorno_rechazado(self):
        self.iniciar()
        t = Transaccion.objects.get()
        with mock.patch('pagos.proveedores.webpay.solicitar',
                        return_value=(200, respuesta_commit(t.orden_compra, 15000, 'FAILED', -1))):
            self.client.post(reverse('retorno_webpay'), {'token_ws': 'tok123'})
        t.refresh_from_db()
        self.enlace.refresh_from_db()
        self.assertEqual(t.estado, 'rechazada')
        self.assertEqual(self.enlace.estado, 'pendiente')

    def test_monto_distinto_no_se_aprueba(self):
        self.iniciar()
        t = Transaccion.objects.get()
        with mock.patch('pagos.proveedores.webpay.solicitar',
                        return_value=(200, respuesta_commit(t.orden_compra, 10))):
            self.client.get(reverse('retorno_webpay'), {'token_ws': 'tok123'})
        t.refresh_from_db()
        self.assertEqual(t.estado, 'pendiente')
        self.assertTrue(t.requiere_revision)
        self.enlace.refresh_from_db()
        self.assertEqual(self.enlace.estado, 'pendiente')

    def test_doble_retorno_es_idempotente(self):
        self.iniciar()
        t = Transaccion.objects.get()
        with mock.patch('pagos.proveedores.webpay.solicitar',
                        return_value=(200, respuesta_commit(t.orden_compra, 15000))) as api:
            self.client.get(reverse('retorno_webpay'), {'token_ws': 'tok123'})
            self.client.get(reverse('retorno_webpay'), {'token_ws': 'tok123'})
        self.assertEqual(api.call_count, 1)  # el segundo no vuelve a confirmar
        self.assertEqual(Transaccion.objects.get().estado, 'aprobada')

    def test_pagador_anula(self):
        self.iniciar()
        t = Transaccion.objects.get()
        with mock.patch('pagos.proveedores.webpay.solicitar',
                        side_effect=ErrorProveedor('x', status=422)):
            self.client.post(reverse('retorno_webpay'), {
                'TBK_TOKEN': 'tok123', 'TBK_ORDEN_COMPRA': t.orden_compra,
                'TBK_ID_SESION': str(t.codigo),
            })
        t.refresh_from_db()
        self.assertEqual(t.estado, 'anulada')

    def test_token_desconocido_da_404(self):
        respuesta = self.client.get(reverse('retorno_webpay'), {'token_ws': 'inventado'})
        self.assertEqual(respuesta.status_code, 404)

    def test_segundo_pago_aprobado_se_reembolsa_solo(self):
        self.iniciar()
        self.iniciar(respuesta={'token': 'tok456', 'url': 'https://x'})
        t1, t2 = Transaccion.objects.order_by('creado')
        with mock.patch('pagos.proveedores.webpay.solicitar',
                        return_value=(200, respuesta_commit(t1.orden_compra, 15000))):
            self.client.get(reverse('retorno_webpay'), {'token_ws': 'tok123'})

        respuestas = [(200, respuesta_commit(t2.orden_compra, 15000)), (200, {'type': 'REVERSED'})]
        with mock.patch('pagos.proveedores.webpay.solicitar', side_effect=respuestas):
            self.client.get(reverse('retorno_webpay'), {'token_ws': 'tok456'})

        t1.refresh_from_db()
        t2.refresh_from_db()
        self.assertEqual(t1.estado, 'aprobada')
        self.assertEqual(t2.estado, 'reembolsada')
        self.assertTrue(t2.requiere_revision)

    def test_no_se_puede_pagar_enlace_cancelado_o_vencido(self):
        self.enlace.estado = 'cancelado'
        self.enlace.save()
        self.iniciar()
        self.assertEqual(Transaccion.objects.count(), 0)

    def test_falla_del_proveedor_al_iniciar(self):
        with mock.patch('pagos.proveedores.webpay.solicitar', side_effect=ErrorProveedor('caído')):
            respuesta = self.client.post(
                reverse('iniciar_pago', args=[self.enlace.codigo]), {'proveedor': 'webpay'}
            )
        self.assertRedirects(respuesta, reverse('detalle_pago', args=[self.enlace.codigo]))
        self.assertEqual(Transaccion.objects.get().estado, 'rechazada')

    def test_reembolso_desde_el_panel(self):
        self.iniciar()
        t = Transaccion.objects.get()
        with mock.patch('pagos.proveedores.webpay.solicitar',
                        return_value=(200, respuesta_commit(t.orden_compra, 15000))):
            self.client.get(reverse('retorno_webpay'), {'token_ws': 'tok123'})

        otro = Usuario.objects.create_user(email='otro@x.cl', password='x')
        self.client.force_login(otro)
        r = self.client.post(reverse('reembolsar_transaccion', args=[t.codigo]))
        self.assertEqual(r.status_code, 404)

        self.client.force_login(self.comercio)
        with mock.patch('pagos.proveedores.webpay.solicitar',
                        return_value=(200, {'type': 'NULLIFIED', 'response_code': 0})):
            self.client.post(reverse('reembolsar_transaccion', args=[t.codigo]))
        t.refresh_from_db()
        self.assertEqual(t.estado, 'reembolsada')


@override_settings(FLOW_API_KEY='KEY', FLOW_SECRET_KEY='SECRETO', NOVAPAY_URL_BASE='https://novapay.test',
                   NOVAPAY_MEDIOS_NUEVOS_COBROS=('flow',))
class FlowTests(BasePasarela):

    def test_firma(self):
        firma = flow_mod.firmar({'b': '2', 'a': '1'}, 'secreto')
        esperado = hmac.new(b'secreto', b'a1b2', hashlib.sha256).hexdigest()
        self.assertEqual(firma, esperado)

    def test_flujo_completo_con_webhook(self):
        creado = {'url': 'https://sandbox.flow.cl/app/web/pay.php', 'token': 'FTOK', 'flowOrder': 99}
        with mock.patch('pagos.proveedores.flow.solicitar', return_value=(200, creado)) as api:
            r = self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]),
                                 {'proveedor': 'flow', 'email': 'c@x.cl'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r['Location'], 'https://sandbox.flow.cl/app/web/pay.php?token=FTOK')
        enviado = api.call_args.kwargs['form']
        self.assertEqual(enviado['amount'], 15000)
        self.assertIn('s', enviado)

        t = Transaccion.objects.get()
        estado = {'status': 2, 'amount': 15000, 'commerceOrder': t.orden_compra, 'flowOrder': 99,
                  'paymentData': {'media': 'Webpay'}}
        with self.settings(NOVAPAY_MEDIOS_NUEVOS_COBROS=('mercadopago',)), mock.patch(
            'pagos.proveedores.flow.solicitar', return_value=(200, estado),
        ):
            r = self.client.post(reverse('webhook_flow'), {'token': 'FTOK'})
        self.assertEqual(r.status_code, 200)
        t.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')
        self.assertEqual(t.referencia_proveedor, '99')

    def test_flow_exige_correo(self):
        r = self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]), {'proveedor': 'flow'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Transaccion.objects.count(), 0)

    def test_retorno_con_token_ajeno_rechazado(self):
        creado = {'url': 'https://x', 'token': 'FTOK'}
        with mock.patch('pagos.proveedores.flow.solicitar', return_value=(200, creado)):
            self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]),
                             {'proveedor': 'flow', 'email': 'c@x.cl'})
        t = Transaccion.objects.get()
        r = self.client.post(reverse('retorno_flow', args=[t.codigo]), {'token': 'OTRO'})
        self.assertEqual(r.status_code, 400)


@override_settings(MERCADOPAGO_ACCESS_TOKEN='TEST-123', MERCADOPAGO_WEBHOOK_SECRET='sec',
                   NOVAPAY_URL_BASE='https://novapay.test')
class MercadoPagoTests(BasePasarela):

    def crear(self):
        pref = {'id': 'PREF1', 'init_point': 'https://www.mercadopago.cl/checkout/v1/redirect?pref_id=PREF1'}
        with mock.patch('pagos.proveedores.mercadopago.solicitar', return_value=(200, pref)) as api:
            r = self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]),
                                 {'proveedor': 'mercadopago', 'email': 'c@x.cl'})
        return r, api, Transaccion.objects.get()

    @override_settings(FLOW_API_KEY='KEY', FLOW_SECRET_KEY='SECRETO', WEBPAY_HABILITADO=True,
                       WEBPAY_AMBIENTE='integracion', NOVAPAY_SIMULADOR=True)
    def test_enlace_nuevo_ofrece_solo_mercado_pago(self):
        self.client.force_login(self.comercio)
        respuesta = self.client.post(reverse('crear_enlace'), {
            'descripcion': 'Cobro de prueba', 'monto': '15000', 'moneda': 'CLP',
        })
        self.enlace = EnlacePago.objects.get(descripcion='Cobro de prueba')
        self.assertRedirects(respuesta, reverse('detalle_enlace', args=[self.enlace.codigo]))
        self.client.logout()

        pagina = self.client.get(reverse('detalle_pago', args=[self.enlace.codigo]))
        self.assertContains(pagina, 'Pagar con Mercado Pago')
        self.assertContains(pagina, 'name="proveedor" value="mercadopago"', count=1)
        self.assertNotContains(pagina, 'Flow')
        self.assertNotContains(pagina, 'Webpay')
        self.assertNotContains(pagina, 'Simulador')

        respuesta, _, intento = self.crear()
        self.assertRedirects(
            respuesta, 'https://www.mercadopago.cl/checkout/v1/redirect?pref_id=PREF1',
            fetch_redirect_response=False,
        )
        self.assertEqual(intento.proveedor, 'mercadopago')
        self.assertEqual(intento.token_proveedor, 'PREF1')

    @override_settings(FLOW_API_KEY='KEY', FLOW_SECRET_KEY='SECRETO', WEBPAY_HABILITADO=True,
                       WEBPAY_AMBIENTE='integracion', NOVAPAY_SIMULADOR=True)
    def test_rechaza_proveedores_alternativos_en_el_servidor(self):
        url = reverse('iniciar_pago', args=[self.enlace.codigo])
        with mock.patch('pagos.servicios.monto_a_cobrar') as calcular:
            for clave in ('flow', 'webpay', 'simulador', 'binance', 'bitcoin', 'usdt_tron'):
                with self.subTest(proveedor=clave):
                    r = self.client.post(url, {'proveedor': clave, 'email': 'c@x.cl'}, follow=True)
                    self.assertContains(r, 'El medio de pago seleccionado no está disponible.')
            calcular.assert_not_called()
        self.assertFalse(Transaccion.objects.exists())

    @override_settings(MERCADOPAGO_ACCESS_TOKEN='', FLOW_API_KEY='KEY', FLOW_SECRET_KEY='SECRETO')
    def test_sin_mercado_pago_no_ofrece_otro_medio(self):
        r = self.client.get(reverse('detalle_pago', args=[self.enlace.codigo]))
        self.assertContains(r, 'Este comercio todavía no tiene medios de pago habilitados.')
        self.assertNotContains(r, 'name="proveedor"')

    def test_rechazo_antifraude_encontrado_por_la_orden(self):
        _, _, t = self.crear()
        pago = {'id': 191, 'status': 'rejected', 'status_detail': 'cc_rejected_high_risk',
                'transaction_amount': 15000, 'currency_id': 'CLP', 'external_reference': t.orden_compra}

        def api(metodo, url, *args, **kwargs):
            if '/v1/payments/search' in url:
                return 200, {'results': []}          # la búsqueda aún no lo muestra
            if '/merchant_orders/search' in url:
                self.assertIn('preference_id=PREF1', url)
                return 200, {'elements': [{'payments': [{'id': 191}]}]}
            if '/v1/payments/191' in url:
                return 200, pago
            return 200, {}

        with mock.patch('pagos.proveedores.mercadopago.solicitar', side_effect=api):
            resultado = servicios.proveedores.obtener_cualquiera('mercadopago').consultar(t)
            servicios.aplicar_resultado(t.pk, resultado, 'conciliacion')
        t.refresh_from_db()
        self.assertEqual(t.estado, 'rechazada')
        self.assertEqual(t.referencia_proveedor, '191')
        self.assertIn('seguridad', t.motivo_rechazo)

    def test_eventos_no_se_pueden_borrar(self):
        from django.contrib.admin.sites import site
        from .models import EventoPago
        self.assertFalse(site._registry[EventoPago].has_delete_permission(None))

    def test_crea_preferencia(self):
        r, api, t = self.crear()
        self.assertEqual(r.status_code, 302)
        cuerpo = api.call_args.kwargs['json_body']
        self.assertEqual(cuerpo['external_reference'], t.orden_compra)
        self.assertEqual(cuerpo['items'][0]['unit_price'], 15000)
        self.assertEqual(cuerpo['notification_url'],
                         'https://novapay.test/pagos/webhook/mercadopago/?source_news=webhooks')
        self.assertTrue(cuerpo['expires'])
        self.assertNotIn('payer', cuerpo)  # credenciales de prueba: no se mezclan cuentas

    def test_webhook_firmado(self):
        _, _, t = self.crear()
        pago = {'id': 555, 'status': 'approved', 'transaction_amount': 15000,
                'currency_id': 'CLP', 'external_reference': t.orden_compra}
        manifiesto = 'id:555;request-id:req1;ts:1700;'
        v1 = hmac.new(b'sec', manifiesto.encode(), hashlib.sha256).hexdigest()

        r = self.client.post(reverse('webhook_mercadopago') + '?data.id=555&type=payment',
                             data=json.dumps({'type': 'payment', 'data': {'id': '555'}}),
                             content_type='application/json',
                             HTTP_X_SIGNATURE='ts=1700,v1=malo', HTTP_X_REQUEST_ID='req1')
        self.assertEqual(r.status_code, 401)

        with mock.patch('pagos.proveedores.mercadopago.solicitar', return_value=(200, pago)):
            for _ in range(2):
                r = self.client.post(reverse('webhook_mercadopago') + '?data.id=555&type=payment',
                                     data=json.dumps({'type': 'payment', 'data': {'id': '555'}}),
                                     content_type='application/json',
                                     HTTP_X_SIGNATURE=f'ts=1700,v1={v1}', HTTP_X_REQUEST_ID='req1')
                self.assertEqual(r.status_code, 200)
        t.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')
        self.assertEqual(t.referencia_proveedor, '555')
        self.assertEqual(self.enlace.transacciones.filter(estado='aprobada').count(), 1)

    def test_firma_valida(self):
        v1 = hmac.new(b's', b'id:abc;request-id:r;ts:1;', hashlib.sha256).hexdigest()
        self.assertTrue(firma_valida(f'ts=1,v1={v1}', 'r', 'ABC', 's'))
        self.assertFalse(firma_valida('ts=1,v1=00', 'r', 'ABC', 's'))


@override_settings(NOVAPAY_SIMULADOR=True, NOVAPAY_MEDIOS_NUEVOS_COBROS=('simulador',))
class SimuladorYLiquidacionTests(BasePasarela):

    def pagar_con_simulador(self):
        self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]), {'proveedor': 'simulador'})
        t = Transaccion.objects.get()
        self.client.post(reverse('simulador_pago', args=[t.codigo]), {'decision': 'aprobar'})
        t.refresh_from_db()
        return t

    def test_pago_de_prueba_nunca_se_liquida(self):
        t = self.pagar_con_simulador()
        self.assertEqual(t.estado, 'aprobada')
        self.assertTrue(t.es_prueba)
        self.assertEqual(list(servicios.saldo_por_liquidar(self.comercio)), [])

    def test_liquidacion_de_pago_real(self):
        t = self.pagar_con_simulador()
        Transaccion.objects.filter(pk=t.pk).update(es_prueba=False)  # como si fuera producción

        self.assertEqual(list(servicios.saldo_por_liquidar(self.comercio)), [t])
        call_command('generar_liquidaciones', stdout=io.StringIO())
        liq = Liquidacion.objects.get()
        self.assertEqual(liq.monto, Decimal('11250.00'))
        self.assertEqual(list(servicios.saldo_por_liquidar(self.comercio)), [])

        # Un pago ya liquidado no se puede reembolsar desde el panel
        t.refresh_from_db()
        self.assertFalse(t.puede_reembolsarse)

    @override_settings(NOVAPAY_SIMULADOR=False)
    def test_simulador_apagado(self):
        r = self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]), {'proveedor': 'simulador'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Transaccion.objects.count(), 0)

    def test_comprobante_y_paginas(self):
        t = self.pagar_con_simulador()
        self.assertContains(self.client.get(reverse('comprobante', args=[t.codigo])), 'Pago aprobado')
        self.client.force_login(self.comercio)
        for nombre in ('panel', 'mis_transacciones', 'mis_liquidaciones', 'mis_enlaces', 'mis_proveedores'):
            self.assertEqual(self.client.get(reverse(nombre)).status_code, 200, nombre)
        self.assertEqual(self.client.get(reverse('detalle_transaccion', args=[t.codigo])).status_code, 200)


class UsdYExpiracionTests(BasePasarela):

    @override_settings(NOVAPAY_SIMULADOR=True, NOVAPAY_MEDIOS_NUEVOS_COBROS=('simulador',))
    def test_usd_se_cobra_en_clp(self):
        enlace = EnlacePago.objects.create(comercio=self.comercio, descripcion='Curso',
                                           monto=Decimal('10.50'), moneda='USD')
        with mock.patch('pagos.views.consultar_dolar_api', return_value=(Decimal('950.10'), 'hoy')):
            from django.core.cache import cache
            cache.clear()
            self.client.post(reverse('iniciar_pago', args=[enlace.codigo]), {'proveedor': 'simulador'})
        t = Transaccion.objects.get()
        self.assertEqual(t.monto_cobrado, Decimal('9977'))  # 10,50 × 950,10 = 9976,05 → hacia arriba
        self.assertEqual(t.moneda, 'USD')

    def test_enlace_vencido_expira(self):
        from django.utils import timezone
        self.enlace.expira = timezone.now()
        self.enlace.save()
        self.client.get(reverse('detalle_pago', args=[self.enlace.codigo]))
        self.enlace.refresh_from_db()
        self.assertEqual(self.enlace.estado, 'expirado')

    def test_clp_sin_decimales(self):
        from .forms import EnlacePagoForm
        form = EnlacePagoForm(data={'descripcion': 'X', 'monto': '100.5', 'moneda': 'CLP'})
        self.assertFalse(form.is_valid())

    def test_conciliacion(self):
        t = Transaccion.objects.create(enlace=self.enlace, monto=Decimal('15000'), monto_cobrado=15000,
                                       proveedor='webpay', token_proveedor='T', orden_compra='NPX')
        Transaccion.objects.filter(pk=t.pk).update(creado=t.creado.replace(year=2025))
        with mock.patch('pagos.proveedores.webpay.solicitar',
                        return_value=(200, respuesta_commit('NPX', 15000))):
            call_command('conciliar_pagos', stdout=io.StringIO())
        t.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')


@override_settings(NOVAPAY_MEDIOS_NUEVOS_COBROS=('webpay',))
class RevisionSeguridadTests(BasePasarela):
    """Casos encontrados en la revisión independiente."""

    def transaccion(self, estado='pendiente', **extra):
        datos = dict(enlace=self.enlace, monto=Decimal('15000'), monto_cobrado=15000,
                     proveedor='webpay', token_proveedor='T1', orden_compra='NPORDEN1', estado=estado)
        datos.update(extra)
        return Transaccion.objects.create(**datos)

    def aprobado(self, orden='NPORDEN1', monto=15000):
        return ResultadoPago(estado='aprobada', monto=Decimal(monto), orden_compra=orden)

    @override_settings(NOVAPAY_PERMITIR_PRUEBAS=False)
    def test_produccion_bloquea_credenciales_de_prueba(self):
        from . import proveedores
        self.assertIsNone(proveedores.obtener('webpay'))       # integración = prueba
        r = self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]), {'proveedor': 'webpay'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Transaccion.objects.count(), 0)

    @override_settings(NOVAPAY_PERMITIR_PRUEBAS=False, WEBPAY_AMBIENTE='produccion',
                       WEBPAY_CODIGO_COMERCIO='597000000001', WEBPAY_API_KEY='clave')
    def test_produccion_con_credenciales_reales(self):
        from . import proveedores
        webpay = proveedores.obtener('webpay')
        self.assertIsNotNone(webpay)
        self.assertFalse(webpay.es_prueba)
        self.assertIn('webpay3g.transbank.cl', webpay._url())

    def test_pago_tardio_reabre_transaccion_anulada(self):
        t = self.transaccion('anulada')
        servicios.aplicar_resultado(t.pk, self.aprobado(), 'webhook')
        t.refresh_from_db()
        self.enlace.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')
        self.assertEqual(self.enlace.estado, 'pagado')

    def test_contracargo_despues_de_aprobar(self):
        t = self.transaccion()
        servicios.aplicar_resultado(t.pk, self.aprobado(), 'retorno')
        servicios.aplicar_resultado(t.pk, ResultadoPago(estado='reembolsada', orden_compra='NPORDEN1'), 'webhook')
        t.refresh_from_db()
        self.assertEqual(t.estado, 'reembolsada')
        self.assertTrue(t.requiere_revision)

    def test_resultado_de_otra_orden_se_ignora(self):
        t = self.transaccion()
        servicios.aplicar_resultado(t.pk, self.aprobado(orden='NPAJENA'), 'retorno')
        t.refresh_from_db()
        self.assertEqual(t.estado, 'pendiente')
        self.assertFalse(t.requiere_revision)  # no se puede "congelar" el pago de otro

    def test_aprobacion_sin_orden_no_se_acepta(self):
        t = self.transaccion()
        servicios.aplicar_resultado(t.pk, self.aprobado(orden=''), 'retorno')
        t.refresh_from_db()
        self.assertNotEqual(t.estado, 'aprobada')

    def test_retorno_webpay_sin_sesion_rechazado(self):
        t = self.transaccion()
        r = self.client.post(reverse('retorno_webpay'), {'TBK_ORDEN_COMPRA': t.orden_compra})
        self.assertEqual(r.status_code, 400)
        t.refresh_from_db()
        self.assertEqual(t.estado, 'pendiente')

    def test_tiempo_agotado_reciente_no_anula(self):
        t = self.transaccion()
        with mock.patch('pagos.proveedores.webpay.solicitar',
                        return_value=(200, {'status': 'INITIALIZED', 'buy_order': 'NPORDEN1'})):
            self.client.post(reverse('retorno_webpay'), {
                'TBK_ORDEN_COMPRA': t.orden_compra, 'TBK_ID_SESION': str(t.codigo),
            })
        t.refresh_from_db()
        self.assertEqual(t.estado, 'pendiente')

    def test_commit_aunque_este_anulada(self):
        t = self.transaccion('anulada')
        with mock.patch('pagos.proveedores.webpay.solicitar',
                        return_value=(200, respuesta_commit('NPORDEN1', 15000))):
            self.client.get(reverse('retorno_webpay'), {'token_ws': 'T1'})
        t.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')

    def test_reembolso_sin_respuesta_queda_bloqueado(self):
        t = self.transaccion()
        servicios.aplicar_resultado(t.pk, self.aprobado(), 'retorno')
        Transaccion.objects.filter(pk=t.pk).update(es_prueba=False)
        with mock.patch('pagos.proveedores.webpay.solicitar', side_effect=ErrorProveedor('timeout')):
            with self.assertRaises(servicios.ErrorPago):
                servicios.reembolsar(t.pk)
        t.refresh_from_db()
        self.assertTrue(t.reembolso_en_proceso)
        self.assertTrue(t.requiere_revision)
        self.assertEqual(list(servicios.saldo_por_liquidar(self.comercio)), [])
        with self.assertRaises(servicios.ErrorPago):
            servicios.reembolsar(t.pk)  # no se puede intentar dos veces

    @override_settings(FLOW_API_KEY='K', FLOW_SECRET_KEY='S')
    def test_reembolso_flow_creado_queda_en_proceso(self):
        t = self.transaccion(proveedor='flow')
        servicios.aplicar_resultado(t.pk, self.aprobado(), 'webhook')
        with mock.patch('pagos.proveedores.flow.solicitar', return_value=(200, {'status': 'created'})):
            servicios.reembolsar(t.pk)
        t.refresh_from_db()
        self.assertEqual(t.estado, 'aprobada')
        self.assertTrue(t.reembolso_en_proceso)
        servicios.confirmar_reembolso(t.pk)
        t.refresh_from_db()
        self.assertEqual(t.estado, 'reembolsada')

    @override_settings(MERCADOPAGO_ACCESS_TOKEN='TEST-1')
    def test_retorno_mp_con_payment_id_ajeno(self):
        t = self.transaccion(proveedor='mercadopago')
        ajeno = {'id': 9, 'status': 'approved', 'transaction_amount': 15000,
                 'currency_id': 'CLP', 'external_reference': 'NPOTRA'}
        busqueda = {'results': []}
        with mock.patch('pagos.proveedores.mercadopago.solicitar',
                        side_effect=[(200, ajeno), (200, busqueda), (200, {'elements': []})]):
            self.client.get(reverse('retorno_mercadopago', args=[t.codigo]), {'payment_id': '9'})
        t.refresh_from_db()
        self.assertEqual(t.estado, 'pendiente')
        self.assertFalse(t.requiere_revision)

    def test_dolar_fuera_de_rango(self):
        enlace = EnlacePago.objects.create(comercio=self.comercio, descripcion='X', monto=10, moneda='USD')  # noqa
        from django.core.cache import cache
        cache.clear()
        with mock.patch('pagos.views.consultar_dolar_api', return_value=(Decimal('9.5'), 'hoy')):
            with self.assertRaises(servicios.ErrorPago):
                servicios.monto_en_clp(enlace)

    def test_admin_no_permite_editar_estado_de_liquidacion(self):
        from django.contrib.admin.sites import site
        self.assertIn('estado', site._registry[Liquidacion].readonly_fields)


@override_settings(MERCADOPAGO_ACCESS_TOKEN='APP_USR-123', NOVAPAY_PERMITIR_PRUEBAS=False)
class MercadoPagoCuentaPruebaTests(BasePasarela):

    def setUp(self):
        super().setUp()
        from django.core.cache import cache
        cache.clear()

    def test_token_app_usr_de_cuenta_de_prueba_queda_bloqueado(self):
        from . import proveedores
        cuenta = {'id': 1, 'nickname': 'TESTUSER123456', 'email': 'test_user_1@testuser.com',
                  'site_id': 'MLC', 'tags': ['normal', 'test_user']}
        with mock.patch('pagos.proveedores.mercadopago.solicitar', return_value=(200, cuenta)):
            self.assertIsNone(proveedores.obtener('mercadopago'))
            with self.assertRaises(ErrorProveedor) as error:
                proveedores.obtener_cualquiera('mercadopago').verificar_credenciales()
        self.assertIn('CUENTA DE PRUEBA', str(error.exception))

    def test_cuenta_real_chilena_habilitada(self):
        from . import proveedores
        cuenta = {'id': 2, 'nickname': 'NOVATIENDA', 'email': 'pagos@empresa.cl', 'site_id': 'MLC',
                  'tags': ['normal']}
        with mock.patch('pagos.proveedores.mercadopago.solicitar', return_value=(200, cuenta)):
            self.assertIsNotNone(proveedores.obtener('mercadopago'))

    def test_cuenta_real_envia_datos_del_pagador_y_device_id(self):
        cuenta = {'id': 2, 'nickname': 'NOVATIENDA', 'site_id': 'MLC', 'tags': ['normal']}
        pref = {'id': 'P', 'init_point': 'https://www.mercadopago.cl/checkout/v1/redirect?pref_id=P'}
        with mock.patch('pagos.proveedores.mercadopago.solicitar',
                        side_effect=[(200, cuenta), (200, pref)]) as api:
            self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]), {
                'proveedor': 'mercadopago', 'email': 'cliente@gmail.com',
                'nombre': '  Ana  María Pérez ', 'device_id': 'armor.abc123',
            })
        cuerpo = api.call_args.kwargs['json_body']
        headers = api.call_args.args[2]
        self.assertEqual(cuerpo['payer'], {'email': 'cliente@gmail.com', 'name': 'Ana', 'surname': 'María Pérez'})
        self.assertEqual(cuerpo['items'][0]['category_id'], 'others')
        self.assertEqual(headers['X-meli-session-id'], 'armor.abc123')

    def test_device_id_invalido_se_ignora(self):
        cuenta = {'id': 2, 'nickname': 'NOVATIENDA', 'site_id': 'MLC', 'tags': ['normal']}
        pref = {'id': 'P', 'init_point': 'https://www.mercadopago.cl/checkout/v1/redirect?pref_id=P'}
        with mock.patch('pagos.proveedores.mercadopago.solicitar',
                        side_effect=[(200, cuenta), (200, pref)]) as api:
            self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]),
                             {'proveedor': 'mercadopago', 'device_id': '<script>'})
        self.assertNotIn('X-meli-session-id', api.call_args.args[2])

    def test_pagina_de_pago_incluye_script_de_seguridad(self):
        cuenta = {'id': 2, 'nickname': 'NOVATIENDA', 'site_id': 'MLC', 'tags': ['normal']}
        with mock.patch('pagos.proveedores.mercadopago.solicitar', return_value=(200, cuenta)):
            r = self.client.get(reverse('detalle_pago', args=[self.enlace.codigo]))
        self.assertContains(r, 'mercadopago.com/v2/security.js')

    def test_comprobante_explica_rechazo_por_seguridad(self):
        t = Transaccion.objects.create(
            enlace=self.enlace, monto=Decimal('15000'), monto_cobrado=15000, proveedor='mercadopago',
            orden_compra='NPRECHAZO1', estado=Transaccion.Estados.RECHAZADA,
            detalle_estado='Mercado Pago: rejected (cc_rejected_high_risk)')
        r = self.client.get(reverse('comprobante', args=[t.codigo]))
        self.assertContains(r, 'sistema de seguridad')
