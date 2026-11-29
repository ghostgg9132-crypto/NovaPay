from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from usuarios.models import Usuario
from .models import EnlacePago, Transaccion
from . import views


class TransaccionTests(TestCase):

    def setUp(self):
        self.comercio = Usuario.objects.create_user(email='c@x.cl', password='x')
        self.enlace = EnlacePago.objects.create(
            comercio=self.comercio,
            descripcion='Producto',
            monto=Decimal('10000'),
            moneda='CLP',
        )

    def test_calcula_comision_y_neto(self):
        t = Transaccion.objects.create(enlace=self.enlace, monto=Decimal('10000'))
        self.assertEqual(t.moneda, 'CLP')
        self.assertEqual(t.comision, Decimal('2000.00'))
        self.assertEqual(t.monto_comercio, Decimal('8000.00'))

    def test_recalcula_si_cambia_el_monto(self):
        t = Transaccion.objects.create(enlace=self.enlace, monto=Decimal('10000'))
        t.monto = Decimal('5000')
        t.save()
        t.refresh_from_db()
        self.assertEqual(t.comision, Decimal('1000.00'))
        self.assertEqual(t.monto_comercio, Decimal('4000.00'))

    def test_aprobada_marca_enlace_pagado(self):
        Transaccion.objects.create(
            enlace=self.enlace, monto=Decimal('10000'), estado='aprobada'
        )
        self.enlace.refresh_from_db()
        self.assertEqual(self.enlace.estado, EnlacePago.Estados.PAGADO)

    def test_rechazada_no_cambia_enlace(self):
        Transaccion.objects.create(
            enlace=self.enlace, monto=Decimal('10000'), estado='rechazada'
        )
        self.enlace.refresh_from_db()
        self.assertEqual(self.enlace.estado, EnlacePago.Estados.PENDIENTE)


class EnlaceTests(TestCase):

    def setUp(self):
        self.comercio = Usuario.objects.create_user(email='c@x.cl', password='x', aprobado=True)
        self.otro = Usuario.objects.create_user(email='o@x.cl', password='x', aprobado=True)
        self.enlace = EnlacePago.objects.create(
            comercio=self.comercio, descripcion='P', monto=1000
        )

    def test_crear_enlace(self):
        self.client.force_login(self.comercio)
        respuesta = self.client.post(reverse('crear_enlace'), {
            'descripcion': 'Nuevo', 'monto': '2500', 'moneda': 'CLP'
        })
        nuevo = EnlacePago.objects.get(descripcion='Nuevo')
        self.assertRedirects(respuesta, reverse('detalle_enlace', args=[nuevo.codigo]))

    def test_cancelar_enlace_propio(self):
        self.client.force_login(self.comercio)
        self.client.post(reverse('cancelar_enlace', args=[self.enlace.codigo]))
        self.enlace.refresh_from_db()
        self.assertEqual(self.enlace.estado, EnlacePago.Estados.CANCELADO)

    def test_no_cancela_enlace_ajeno(self):
        self.client.force_login(self.otro)
        respuesta = self.client.post(
            reverse('cancelar_enlace', args=[self.enlace.codigo])
        )
        self.assertEqual(respuesta.status_code, 404)
        self.enlace.refresh_from_db()
        self.assertEqual(self.enlace.estado, EnlacePago.Estados.PENDIENTE)

    def test_no_cancela_enlace_pagado(self):
        self.enlace.estado = EnlacePago.Estados.PAGADO
        self.enlace.save()
        self.client.force_login(self.comercio)
        self.client.post(reverse('cancelar_enlace', args=[self.enlace.codigo]))
        self.enlace.refresh_from_db()
        self.assertEqual(self.enlace.estado, EnlacePago.Estados.PAGADO)

    def test_detalle_publico(self):
        respuesta = self.client.get(
            reverse('detalle_pago', args=[self.enlace.codigo])
        )
        self.assertEqual(respuesta.status_code, 200)


class DolarTests(TestCase):

    def setUp(self):
        cache.clear()

    def test_dolar_se_consulta_una_sola_vez(self):
        with mock.patch.object(
            views, 'consultar_dolar_api',
            return_value=(Decimal('950.50'), '2026-11-27')
        ) as api:
            self.assertEqual(views.obtener_dolar()[0], Decimal('950.50'))
            self.assertEqual(views.obtener_dolar()[0], Decimal('950.50'))
        self.assertEqual(api.call_count, 1)

    def test_conversion_usd_a_clp(self):
        usuario = Usuario.objects.create_user(email='c@x.cl', password='x')
        self.client.force_login(usuario)
        with mock.patch.object(
            views, 'consultar_dolar_api',
            return_value=(Decimal('950'), '2026-11-27')
        ):
            respuesta = self.client.post(
                reverse('conversion_moneda'), {'monto': '10', 'moneda': 'USD'}
            )
        self.assertEqual(respuesta.context['resultado']['convertido'], Decimal('9500'))
