from decimal import Decimal

from django import forms
from django.test import TestCase
from django.urls import reverse

from pagos.models import EnlacePago, Transaccion
from .forms import normalizar_rut, RegistroComercioForm
from .models import Usuario


class RutTests(TestCase):

    def test_rut_valido_se_normaliza(self):
        self.assertEqual(normalizar_rut('11.111.111-1'), '11111111-1')
        self.assertEqual(normalizar_rut('76.086.428-5'), '76086428-5')

    def test_rut_con_k(self):
        self.assertEqual(normalizar_rut('10.000.013-k'), '10000013-K')

    def test_rut_invalido(self):
        with self.assertRaises(forms.ValidationError):
            normalizar_rut('11.111.111-2')

    def test_registro_rechaza_rut_duplicado(self):
        Usuario.objects.create_user(
            email='a@x.cl', password='x', rut='11111111-1'
        )
        form = RegistroComercioForm(data={
            'email': 'b@x.cl',
            'nombre_comercio': 'B',
            'rut': '11.111.111-1',
            'telefono': '912345678',
            'password1': 'ClaveSegura.2026',
            'password2': 'ClaveSegura.2026',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('rut', form.errors)


class SesionTests(TestCase):

    def setUp(self):
        self.usuario = Usuario.objects.create_user(
            email='comercio@x.cl', password='ClaveSegura.2026'
        )

    def test_registro_crea_comercio_y_entra(self):
        respuesta = self.client.post(reverse('registro'), {
            'email': 'Nuevo@X.cl',
            'nombre_comercio': 'Nuevo',
            'rut': '11.111.111-1',
            'telefono': '912345678',
            'password1': 'ClaveSegura.2026',
            'password2': 'ClaveSegura.2026',
        })
        self.assertRedirects(respuesta, reverse('panel'))
        nuevo = Usuario.objects.get(email='nuevo@x.cl')
        self.assertEqual(nuevo.rol, Usuario.Roles.COMERCIO)
        self.assertEqual(nuevo.rut, '11111111-1')

    def test_login_respeta_next_interno(self):
        respuesta = self.client.post(
            reverse('login') + '?next=/pagos/mis-enlaces/',
            {'email': 'comercio@x.cl', 'password': 'ClaveSegura.2026'}
        )
        self.assertRedirects(respuesta, '/pagos/mis-enlaces/')

    def test_login_ignora_next_externo(self):
        respuesta = self.client.post(reverse('login'), {
            'email': 'comercio@x.cl',
            'password': 'ClaveSegura.2026',
            'next': 'https://sitio-malicioso.com/',
        })
        self.assertRedirects(respuesta, reverse('panel'))

    def test_logout_por_get_no_cierra_sesion(self):
        self.client.force_login(self.usuario)
        respuesta = self.client.get(reverse('logout'))
        self.assertEqual(respuesta.status_code, 405)

    def test_logout_por_post(self):
        self.client.force_login(self.usuario)
        respuesta = self.client.post(reverse('logout'))
        self.assertRedirects(respuesta, reverse('inicio'))
        respuesta = self.client.get(reverse('panel'))
        self.assertEqual(respuesta.status_code, 302)


class PanelTests(TestCase):

    def test_totales_separados_por_moneda(self):
        usuario = Usuario.objects.create_user(email='c@x.cl', password='x')
        clp = EnlacePago.objects.create(
            comercio=usuario, descripcion='A', monto=10000, moneda='CLP'
        )
        usd = EnlacePago.objects.create(
            comercio=usuario, descripcion='B', monto=100, moneda='USD'
        )
        Transaccion.objects.create(enlace=clp, monto=10000, estado='aprobada')
        Transaccion.objects.create(enlace=usd, monto=100, estado='aprobada')

        self.client.force_login(usuario)
        respuesta = self.client.get(reverse('panel'))

        totales = {
            t['moneda']: t['total_procesado']
            for t in respuesta.context['totales_por_moneda']
        }
        self.assertEqual(totales, {
            'CLP': Decimal('10000.00'),
            'USD': Decimal('100.00'),
        })
        self.assertContains(respuesta, '10000,00 CLP')
        self.assertContains(respuesta, '100,00 USD')
