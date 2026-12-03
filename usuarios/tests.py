from decimal import Decimal

from django import forms
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from pagos.models import EnlacePago, Transaccion
from .forms import normalizar_rut, RegistroComercioForm
from .models import RegistroPendiente, Usuario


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


DATOS_REGISTRO = {
    'email': 'Nuevo@X.cl',
    'nombre_comercio': 'Nuevo',
    'rut': '11.111.111-1',
    'telefono': '912345678',
    'password1': 'ClaveSegura.2026',
    'password2': 'ClaveSegura.2026',
}


def codigo_del_correo():
    import re
    from django.core import mail
    return re.search(r'\b(\d{6})\b', mail.outbox[-1].body).group(1)


class RegistroDirectoTests(TestCase):

    def test_registro_sin_verificacion_crea_comercio_en_revision(self):
        respuesta = self.client.post(reverse('registro'), DATOS_REGISTRO)
        self.assertRedirects(respuesta, reverse('panel'))
        nuevo = Usuario.objects.get(email='nuevo@x.cl')
        self.assertEqual(nuevo.rol, Usuario.Roles.COMERCIO)
        self.assertFalse(nuevo.aprobado)
        self.assertEqual(nuevo.rut, '11111111-1')
        self.assertFalse(RegistroPendiente.objects.exists())
        self.assertContains(self.client.get(reverse('panel')), 'en revisión')

    def test_pantalla_de_codigo_redirige(self):
        self.assertRedirects(self.client.get(reverse('verificar_registro')), reverse('registro'))


@override_settings(NOVAPAY_VERIFICAR_CORREO=True)
class VerificacionCorreoTests(TestCase):

    def registrar(self):
        return self.client.post(reverse('registro'), DATOS_REGISTRO)

    def test_registro_no_crea_cuenta_hasta_validar_codigo(self):
        from django.core import mail
        respuesta = self.registrar()
        self.assertRedirects(respuesta, reverse('verificar_registro'))
        self.assertFalse(Usuario.objects.filter(email='nuevo@x.cl').exists())
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['nuevo@x.cl'])
        self.assertRegex(mail.outbox[0].body, r'\b\d{6}\b')

    def test_codigo_correcto_crea_comercio_sin_aprobar(self):
        self.registrar()
        respuesta = self.client.post(reverse('verificar_registro'), {'codigo': codigo_del_correo()})
        self.assertRedirects(respuesta, reverse('panel'))
        nuevo = Usuario.objects.get(email='nuevo@x.cl')
        self.assertEqual(nuevo.rol, Usuario.Roles.COMERCIO)
        self.assertEqual(nuevo.rut, '11111111-1')
        self.assertFalse(nuevo.aprobado)
        self.assertTrue(nuevo.check_password('ClaveSegura.2026'))
        self.assertFalse(RegistroPendiente.objects.exists())
        self.assertContains(self.client.get(reverse('panel')), 'en revisión')

    def test_codigo_incorrecto_y_limite_de_intentos(self):
        self.registrar()
        correcto = codigo_del_correo()
        malo = '000000' if correcto != '000000' else '111111'
        for _ in range(5):
            self.client.post(reverse('verificar_registro'), {'codigo': malo})
        # Después de 5 intentos ni el código correcto sirve
        self.client.post(reverse('verificar_registro'), {'codigo': correcto})
        self.assertFalse(Usuario.objects.filter(email='nuevo@x.cl').exists())

    def test_codigo_vencido(self):
        from datetime import timedelta
        from django.utils import timezone
        self.registrar()
        RegistroPendiente.objects.update(expira=timezone.now() - timedelta(seconds=1))
        self.client.post(reverse('verificar_registro'), {'codigo': codigo_del_correo()})
        self.assertFalse(Usuario.objects.filter(email='nuevo@x.cl').exists())

    def test_reenviar_respeta_espera(self):
        from django.core import mail
        self.registrar()
        self.client.post(reverse('verificar_registro'), {'accion': 'reenviar'})
        self.assertEqual(len(mail.outbox), 1)  # menos de 60 segundos: no reenvía

        from datetime import timedelta
        from django.utils import timezone
        RegistroPendiente.objects.update(ultimo_envio=timezone.now() - timedelta(minutes=2))
        primero = codigo_del_correo()
        self.client.post(reverse('verificar_registro'), {'accion': 'reenviar'})
        self.assertEqual(len(mail.outbox), 2)
        # El código anterior deja de servir
        if primero != codigo_del_correo():
            self.client.post(reverse('verificar_registro'), {'codigo': primero})
            self.assertFalse(Usuario.objects.filter(email='nuevo@x.cl').exists())

    def test_el_codigo_no_se_guarda_en_texto_plano(self):
        self.registrar()
        pendiente = RegistroPendiente.objects.get()
        self.assertNotIn(codigo_del_correo(), pendiente.codigo_hash)
        self.assertNotIn('ClaveSegura', str(pendiente.datos))

    def test_verificar_sin_registro_previo(self):
        respuesta = self.client.get(reverse('verificar_registro'))
        self.assertRedirects(respuesta, reverse('registro'))

    def test_correo_ya_registrado(self):
        Usuario.objects.create_user(email='nuevo@x.cl', password='x')
        respuesta = self.registrar()
        self.assertEqual(respuesta.status_code, 200)
        self.assertFalse(RegistroPendiente.objects.exists())

    @override_settings(DEBUG=False, EMAIL_BACKEND='django.core.mail.backends.console.EmailBackend',
                       NOVAPAY_VERIFICAR_CORREO=True)
    def test_produccion_sin_correo_no_permite_registro(self):
        self.registrar()
        self.assertFalse(RegistroPendiente.objects.exists())


class AprobacionComercioTests(TestCase):

    def setUp(self):
        self.comercio = Usuario.objects.create_user(email='c@x.cl', password='x', rut='11111111-1')

    def test_comercio_sin_aprobar_no_crea_cobros(self):
        self.client.force_login(self.comercio)
        respuesta = self.client.post(reverse('crear_enlace'), {
            'descripcion': 'X', 'monto': '1000', 'moneda': 'CLP'
        })
        self.assertRedirects(respuesta, reverse('panel'))
        self.assertFalse(EnlacePago.objects.exists())

    def test_cobro_de_comercio_suspendido_no_se_puede_pagar(self):
        enlace = EnlacePago.objects.create(comercio=self.comercio, descripcion='X', monto=1000)
        with self.settings(MERCADOPAGO_ACCESS_TOKEN='TEST-123'):
            self.client.post(reverse('iniciar_pago', args=[enlace.codigo]), {'proveedor': 'mercadopago'})
            pagina = self.client.get(reverse('detalle_pago', args=[enlace.codigo]))
        self.assertFalse(Transaccion.objects.exists())
        self.assertContains(pagina, 'no está habilitado')

    def test_accion_aprobar_del_admin(self):
        from django.contrib.admin.sites import site
        from django.core import mail
        from django.test import RequestFactory
        admin_usuarios = site._registry[Usuario]
        peticion = RequestFactory().post('/')
        peticion.user = Usuario.objects.create_superuser(email='admin@x.cl', password='x')
        with mock.patch.object(admin_usuarios, 'message_user'):
            admin_usuarios.aprobar_comercios(peticion, Usuario.objects.filter(pk=self.comercio.pk))
        self.comercio.refresh_from_db()
        self.assertTrue(self.comercio.aprobado)
        self.assertIsNotNone(self.comercio.aprobado_en)
        self.assertIn('c@x.cl', mail.outbox[-1].to)
