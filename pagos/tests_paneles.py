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

    @override_settings(NOVAPAY_COMISION_PORCENTAJE='3.50')
    def test_portada_sin_textos_de_desarrollo_y_con_comision_real(self):
        r = self.client.get('/')
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, 'EN DESARROLLO')
        self.assertNotContains(r, 'No procesa pagos reales')
        self.assertContains(r, '3.5<small>%</small>')
