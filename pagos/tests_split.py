"""Split de Pagos de Mercado Pago: conexión OAuth del comercio y cobro con marketplace_fee."""
import urllib.parse
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from usuarios.models import Usuario
from . import mp_marketplace, servicios
from .models import CuentaMercadoPago, EnlacePago, Transaccion
from .proveedores.base import ErrorProveedor

PLATAFORMA = {'id': 111, 'nickname': 'NOVAPAY', 'site_id': 'MLC', 'tags': ['normal']}
COMERCIO_MP = {'id': 222, 'nickname': 'TIENDA', 'site_id': 'MLC', 'tags': ['normal']}
TOKENS = {'access_token': 'APP_USR-vendedor', 'refresh_token': 'TG-refresh', 'public_key': 'APP_USR-pk',
          'user_id': 222, 'expires_in': 15552000, 'live_mode': True}


def api_falsa(llamadas, tokens=TOKENS, plataforma=PLATAFORMA, perfil=COMERCIO_MP, pref=None):
    """Simula la API de Mercado Pago según la URL y el token usado."""
    def responder(metodo, url, headers=None, json_body=None, **_):
        llamadas.append((metodo, url, dict(headers or {}), json_body))
        if url.endswith('/oauth/token'):
            return 200, dict(tokens)
        if url.endswith('/users/me'):
            vendedor = (headers or {}).get('Authorization') == 'Bearer APP_USR-vendedor'
            return 200, perfil if vendedor else plataforma
        if url.endswith('/checkout/preferences'):
            return 200, pref or {'id': 'P1', 'init_point': 'https://www.mercadopago.cl/checkout/v1/redirect?pref_id=P1'}
        if '/v1/payments/' in url:
            return 200, {'id': 900, 'status': 'approved', 'transaction_amount': 15000,
                         'currency_id': 'CLP', 'external_reference': Transaccion.objects.get().orden_compra}
        raise AssertionError(url)
    return responder


@override_settings(MERCADOPAGO_ACCESS_TOKEN='APP_USR-plataforma', MERCADOPAGO_CLIENT_ID='123',
                   MERCADOPAGO_CLIENT_SECRET='secreto', MERCADOPAGO_WEBHOOK_SECRET='',
                   NOVAPAY_URL_BASE='https://novapay.test', NOVAPAY_PERMITIR_PRUEBAS=False)
class SplitMercadoPagoTests(TestCase):

    def setUp(self):
        cache.clear()
        self.comercio = Usuario.objects.create_user(
            email='tienda@x.cl', password='x', nombre_comercio='Tienda', aprobado=True
        )
        self.enlace = EnlacePago.objects.create(
            comercio=self.comercio, descripcion='Polera', monto=Decimal('15000'), moneda='CLP'
        )
        self.client.force_login(self.comercio)

    def conectar(self, **api):
        r = self.client.post(reverse('mp_conectar'))
        url = urllib.parse.urlparse(r['Location'])
        parametros = dict(urllib.parse.parse_qsl(url.query))
        llamadas = []
        with mock.patch('pagos.mp_marketplace.solicitar', side_effect=api_falsa(llamadas, **api)), \
             mock.patch('pagos.proveedores.mercadopago.solicitar', side_effect=api_falsa(llamadas, **api)):
            respuesta = self.client.get(reverse('mp_conectado'),
                                        {'code': 'TG-codigo', 'state': parametros['state']})
        return parametros, llamadas, respuesta

    def test_conexion_guarda_cuenta_con_tokens_cifrados(self):
        parametros, llamadas, r = self.conectar()
        self.assertEqual(parametros['client_id'], '123')
        self.assertEqual(parametros['redirect_uri'], 'https://novapay.test/pagos/mercadopago/conectado/')
        self.assertEqual(parametros['code_challenge_method'], 'S256')
        self.assertRedirects(r, reverse('mis_proveedores'), fetch_redirect_response=False)

        cuenta = CuentaMercadoPago.objects.get()
        self.assertEqual(cuenta.mp_user_id, '222')
        self.assertNotIn('APP_USR-vendedor', cuenta.access_token)  # cifrado en la base
        self.assertEqual(mp_marketplace.descifrar(cuenta.access_token), 'APP_USR-vendedor')

        canje = next(c for c in llamadas if c[1].endswith('/oauth/token'))[3]
        self.assertEqual(canje['grant_type'], 'authorization_code')
        self.assertIn('code_verifier', canje)

    def test_state_invalido_no_conecta(self):
        self.client.post(reverse('mp_conectar'))
        with mock.patch('pagos.mp_marketplace.solicitar') as api:
            self.client.get(reverse('mp_conectado'), {'code': 'TG-codigo', 'state': 'falso'})
        api.assert_not_called()
        self.assertFalse(CuentaMercadoPago.objects.exists())

    def test_no_permite_conectar_la_cuenta_de_novapay(self):
        self.conectar(tokens={**TOKENS, 'user_id': 111})
        self.assertFalse(CuentaMercadoPago.objects.exists())

    def test_no_permite_cuenta_de_prueba(self):
        self.conectar(tokens={**TOKENS, 'live_mode': False})
        self.assertFalse(CuentaMercadoPago.objects.exists())

    def test_cobro_con_cuenta_conectada_usa_token_del_comercio_y_comision(self):
        self.conectar()
        llamadas = []
        with mock.patch('pagos.proveedores.mercadopago.solicitar', side_effect=api_falsa(llamadas)):
            self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]), {'proveedor': 'mercadopago'})
        _, _, headers, cuerpo = next(c for c in llamadas if c[1].endswith('/checkout/preferences'))
        self.assertEqual(headers['Authorization'], 'Bearer APP_USR-vendedor')
        self.assertEqual(cuerpo['marketplace_fee'], 3750)  # 25 % de 15.000
        t = Transaccion.objects.get()
        self.assertEqual(t.mp_vendedor_id, '222')

        # Aprobado: no entra en las liquidaciones porque el comercio ya recibió su dinero
        t.estado = Transaccion.Estados.APROBADA
        t.save()
        self.assertFalse(servicios.saldo_por_liquidar(self.comercio).exists())

    def test_sin_cuenta_conectada_cobra_novapay(self):
        llamadas = []
        with mock.patch('pagos.proveedores.mercadopago.solicitar', side_effect=api_falsa(llamadas)):
            self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]), {'proveedor': 'mercadopago'})
        _, _, headers, cuerpo = next(c for c in llamadas if c[1].endswith('/checkout/preferences'))
        self.assertEqual(headers['Authorization'], 'Bearer APP_USR-plataforma')
        self.assertNotIn('marketplace_fee', cuerpo)
        self.assertEqual(Transaccion.objects.get().mp_vendedor_id, '')

    def test_webhook_de_pago_split_consulta_con_token_del_comercio(self):
        self.conectar()
        llamadas = []
        with mock.patch('pagos.proveedores.mercadopago.solicitar', side_effect=api_falsa(llamadas)):
            self.client.post(reverse('iniciar_pago', args=[self.enlace.codigo]), {'proveedor': 'mercadopago'})
            self.client.post(reverse('webhook_mercadopago'),
                             data={'type': 'payment', 'data': {'id': '900'}, 'user_id': 222},
                             content_type='application/json')
        consulta = next(c for c in llamadas if '/v1/payments/900' in c[1])
        self.assertEqual(consulta[2]['Authorization'], 'Bearer APP_USR-vendedor')
        self.assertEqual(Transaccion.objects.get().estado, Transaccion.Estados.APROBADA)

    def test_desconectar_vuelve_a_cobrar_novapay(self):
        self.conectar()
        self.client.post(reverse('mp_desconectar'))
        self.assertIsNone(mp_marketplace.cuenta_para_cobrar(self.comercio))
        self.assertTrue(CuentaMercadoPago.objects.exists())  # se conserva para reembolsos

    def test_token_revocado_desactiva_la_cuenta(self):
        self.conectar()
        cuenta = CuentaMercadoPago.objects.get()
        cuenta.expira = timezone.now() + timedelta(days=1)
        cuenta.save()
        with mock.patch('pagos.mp_marketplace.solicitar',
                        side_effect=ErrorProveedor('invalid_grant', status=400)):
            mp_marketplace.renovar_por_vencer()
        cuenta.refresh_from_db()
        self.assertFalse(cuenta.activa)
        self.assertTrue(cuenta.error)

    def test_pagina_muestra_boton_conectar(self):
        r = self.client.get(reverse('mis_proveedores'))
        self.assertContains(r, 'Conectar mi Mercado Pago')

    def test_verificar_proveedores_valida_app_marketplace(self):
        from io import StringIO
        from django.core.management import call_command
        salida = StringIO()
        llamadas = []
        with mock.patch('pagos.mp_marketplace.solicitar',
                        return_value=(200, {'access_token': 'APP_USR-app', 'user_id': 111})), \
             mock.patch('pagos.proveedores.mercadopago.solicitar', side_effect=api_falsa(llamadas)):
            call_command('verificar_proveedores', stdout=salida)
        self.assertIn('OK Split de Pagos', salida.getvalue())

    def test_verificar_proveedores_detecta_app_de_otra_cuenta(self):
        from io import StringIO
        from django.core.management import call_command
        salida = StringIO()
        llamadas = []
        with mock.patch('pagos.mp_marketplace.solicitar',
                        return_value=(200, {'access_token': 'APP_USR-app', 'user_id': 999})), \
             mock.patch('pagos.proveedores.mercadopago.solicitar', side_effect=api_falsa(llamadas)):
            call_command('verificar_proveedores', stdout=salida)
        self.assertIn('otra cuenta', salida.getvalue())
