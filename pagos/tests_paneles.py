"""Pruebas del link de pago, los paneles y la portada."""
from decimal import Decimal

from django.test import TestCase, override_settings
from django.urls import reverse

from usuarios.models import Usuario
from .models import EnlacePago, Liquidacion, Transaccion


class LinkDePagoTests(TestCase):

    def setUp(self):
        self.comercio = Usuario.objects.create_user(email='c@x.cl', password='x', aprobado=True,
                                                    nombre_comercio='Tienda')
        self.enlace = EnlacePago.objects.create(comercio=self.comercio, descripcion='Polera', monto=15000)

    def test_pagina_del_link_con_qr_y_whatsapp(self):
        self.client.force_login(self.comercio)
        r = self.client.get(reverse('detalle_enlace', args=[self.enlace.codigo]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, '<svg')
        self.assertContains(r, 'https://wa.me/?text=')
        self.assertContains(r, f'/pagos/pagar/{self.enlace.codigo}/')

    def test_link_ajeno_da_404(self):
        otro = Usuario.objects.create_user(email='o@x.cl', password='x', aprobado=True)
        self.client.force_login(otro)
        r = self.client.get(reverse('detalle_enlace', args=[self.enlace.codigo]))
        self.assertEqual(r.status_code, 404)

    def test_panel_muestra_actividad(self):
        Transaccion.objects.create(enlace=self.enlace, monto=15000, monto_cobrado=15000,
                                   proveedor='mercadopago', orden_compra='NP1', estado='aprobada')
        self.client.force_login(self.comercio)
        r = self.client.get(reverse('panel'))
        self.assertContains(r, 'Últimos cobros')
        self.assertContains(r, 'Polera')
        self.assertContains(r, 'Habilitado para cobrar')
        # El medio de pago se muestra por su nombre, nunca por la clave interna
        self.assertContains(r, 'Mercado Pago')
        self.assertNotContains(r, '>mercadopago<')


class PanelMonedasTests(TestCase):
    """Panel del comercio: cambio de divisas, medio de pago de cada cliente y moneda en que recibe."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.comercio = Usuario.objects.create_user(
            email='m@x.cl', password='x', aprobado=True, nombre_comercio='Tienda',
            banco='santander', tipo_cuenta='vista', numero_cuenta='12345678',
            titular_nombre='Ana Pérez', titular_rut='11.111.111-1')
        enlace = EnlacePago.objects.create(comercio=self.comercio, descripcion='Polera', monto=19000)
        Transaccion.objects.create(enlace=enlace, monto=19000, monto_cobrado=Decimal('20.04'),
                                   moneda_cobro='USDT', tasa_cambio=Decimal('948.32'),
                                   proveedor='usdt_tron', orden_compra='NPM1', estado='aprobada')
        Transaccion.objects.create(enlace=enlace, monto=19000, monto_cobrado=19000,
                                   proveedor='webpay', orden_compra='NPM2', estado='aprobada')
        self.client.force_login(self.comercio)

    def _panel(self):
        from unittest import mock
        with mock.patch('pagos.views.consultar_dolar_api', return_value=(Decimal('948.32'), '2026-11-30T03:00:00.000Z')):
            return self.client.get(reverse('panel'))

    def test_muestra_cambio_de_divisas_con_dolar_del_dia(self):
        r = self._panel()
        self.assertContains(r, 'Cambio de divisas')
        self.assertContains(r, '1 USD = $948,32 CLP')
        self.assertContains(r, 'del 30/11/2026')
        self.assertContains(r, 'pagó 20.04 USDT')

    def test_muestra_medio_de_pago_de_cada_cliente(self):
        r = self._panel()
        self.assertContains(r, 'Cómo te pagan tus clientes')
        self.assertContains(r, 'pagaron en USDT')
        self.assertContains(r, '1 pago · 50%')
        self.assertContains(r, 'Pagos en pesos chilenos (CLP)')
        self.assertNotContains(r, 'Pagos en criptomonedas')

    def test_muestra_que_recibe_en_pesos_y_dolares(self):
        r = self._panel()
        self.assertContains(r, 'Lo que vendes en pesos chilenos')
        self.assertContains(r, 'Lo que vendes en dólares estadounidenses')
        self.assertContains(r, 'Santander · Cuenta vista / CuentaRUT terminada en 5678')
        self.assertNotContains(r, '12345678')       # el número completo no se muestra

    def test_sin_dolar_disponible_el_panel_igual_funciona(self):
        from unittest import mock
        with mock.patch('pagos.views.consultar_dolar_api', side_effect=OSError('sin red')) as consulta:
            r = self.client.get(reverse('panel'))
            self.client.get(reverse('panel'))
        self.assertContains(r, 'No disponible ahora')
        self.assertEqual(consulta.call_count, 1)    # no reintenta en cada visita


class PanelAdministracionTests(TestCase):

    def setUp(self):
        self.admin = Usuario.objects.create_superuser(email='admin@x.cl', password='x')
        self.comercio = Usuario.objects.create_user(email='c@x.cl', password='x', nombre_comercio='Tienda')
        self.client.force_login(self.admin)

    def test_muestra_comercios_por_aprobar_y_sin_textos_de_desarrollo(self):
        r = self.client.get(reverse('admin_panel'))
        self.assertContains(r, 'Comercios por aprobar')
        self.assertContains(r, 'Tienda')
        self.assertNotContains(r, 'desarrollo')

    def test_aprobar_y_suspender_desde_el_panel(self):
        self.client.post(reverse('admin_panel'), {'accion': 'aprobar', 'comercio': self.comercio.pk})
        self.comercio.refresh_from_db()
        self.assertTrue(self.comercio.aprobado)
        self.client.post(reverse('admin_panel'), {'accion': 'suspender', 'comercio': self.comercio.pk})
        self.comercio.refresh_from_db()
        self.assertFalse(self.comercio.aprobado)

    def test_liquidar_desde_el_panel(self):
        self.comercio.aprobado = True
        self.comercio.save()
        enlace = EnlacePago.objects.create(comercio=self.comercio, descripcion='X', monto=10000,
                                           porcentaje_comision=Decimal('20'))
        Transaccion.objects.create(enlace=enlace, monto=10000, porcentaje_comision=Decimal('20'),
                                   monto_cobrado=10000, proveedor='mercadopago', orden_compra='NP2',
                                   estado='aprobada')
        r = self.client.get(reverse('admin_panel'))
        self.assertContains(r, 'Saldos por liquidar')
        self.client.post(reverse('admin_panel'), {'accion': 'liquidar', 'comercio': self.comercio.pk})
        self.assertEqual(Liquidacion.objects.get().monto, Decimal('8000.00'))

    def test_comercio_no_entra_al_panel_admin(self):
        self.client.force_login(self.comercio)
        r = self.client.post(reverse('admin_panel'), {'accion': 'aprobar', 'comercio': self.comercio.pk})
        self.assertEqual(r.status_code, 302)
        self.comercio.refresh_from_db()
        self.assertFalse(self.comercio.aprobado)


class PortadaTests(TestCase):

    def test_portada_muestra_la_tarifa_y_el_ejemplo_actualizados(self):
        r = self.client.get('/')
        self.assertContains(r, '25<small>%</small>')
        self.assertContains(r, 'Comisión NovaPay (25%)')
        self.assertEqual(r.context['ejemplo_comision'], Decimal('8000'))
        self.assertEqual(r.context['ejemplo_recibes'], Decimal('24000'))

    @override_settings(NOVAPAY_COMISION_PORCENTAJE='3.50')
    def test_portada_sin_textos_de_desarrollo_y_con_comision_real(self):
        r = self.client.get('/')
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'EN DESARROLLO')
        self.assertNotContains(r, 'No procesa pagos reales')
        self.assertContains(r, '3.5<small>%</small>')

    def test_comision_entera_no_pierde_el_cero(self):
        # Con «20» en el .env (sin decimales) antes se mostraba «2%»
        for valor in ('20', '20.0', '20.00', '10'):
            with self.subTest(valor=valor), override_settings(NOVAPAY_COMISION_PORCENTAJE=valor):
                esperado = valor.split('.')[0]
                self.assertContains(self.client.get('/'), f'{esperado}<small>%</small>')
                self.assertContains(self.client.get('/'), f'Comisión NovaPay ({esperado}%)')
