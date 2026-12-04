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
        self.assertEqual(t.porcentaje_comision, Decimal('25.00'))
        self.assertEqual(t.comision, Decimal('2500.00'))
        self.assertEqual(t.monto_comercio, Decimal('7500.00'))

    def test_pago_de_un_enlace_anterior_conserva_su_comision(self):
        self.enlace.porcentaje_comision = Decimal('20.00')
        self.enlace.save(update_fields=['porcentaje_comision'])
        t = Transaccion.objects.create(enlace=self.enlace, monto=Decimal('10000'))
        self.assertEqual(t.porcentaje_comision, Decimal('20.00'))
        self.assertEqual(t.comision, Decimal('2000.00'))
        self.assertEqual(t.monto_comercio, Decimal('8000.00'))

    def test_recalcula_si_cambia_el_monto(self):
        t = Transaccion.objects.create(enlace=self.enlace, monto=Decimal('10000'))
        t.monto = Decimal('5000')
        t.save()
        t.refresh_from_db()
        self.assertEqual(t.comision, Decimal('1250.00'))
        self.assertEqual(t.monto_comercio, Decimal('3750.00'))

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
        formulario = self.client.get(reverse('crear_enlace'))
        self.assertContains(formulario, 'Comisión NovaPay (25%)')
        self.assertContains(formulario, 'data-comision="25"')
        respuesta = self.client.post(reverse('crear_enlace'), {
            'descripcion': 'Nuevo', 'monto': '2500', 'moneda': 'CLP'
        })
        nuevo = EnlacePago.objects.get(descripcion='Nuevo')
        self.assertRedirects(respuesta, reverse('detalle_enlace', args=[nuevo.codigo]))
        self.assertEqual(nuevo.porcentaje_comision, Decimal('25.00'))
        self.assertEqual(nuevo.comision_objetivo, Decimal('625.00'))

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
