"""Correos de NovaPay: formato, momentos en que se envían y comando de prueba."""
import re
from io import StringIO

from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from config import correo
from .models import Usuario

DATOS = {
    'email': 'nuevo@x.cl', 'nombre_comercio': 'Tienda Nueva', 'rut': '76.086.428-5',
    'telefono': '+56911111111', 'password1': 'ClaveSegura.2026', 'password2': 'ClaveSegura.2026',
}


@override_settings(NOVAPAY_EMAIL_RESPONDER_A='soporte@novapay.cl', NOVAPAY_URL_BASE='https://novapay.test')
class EnvioTests(TestCase):

    def test_correo_con_html_texto_y_responder_a(self):
        self.assertTrue(correo.enviar('Asunto', 'Hola\n\nSegundo párrafo', ['a@x.cl', 'a@x.cl'],
                                      detalles=[('Monto', '100 CLP')], boton_texto='Ver', boton_url='https://x'))
        mensaje = mail.outbox[0]
        self.assertEqual(mensaje.to, ['a@x.cl'])                 # sin duplicados
        self.assertEqual(mensaje.reply_to, ['soporte@novapay.cl'])
        self.assertIn('Monto: 100 CLP', mensaje.body)
        html, tipo = mensaje.alternatives[0]
        self.assertEqual(tipo, 'text/html')
        self.assertIn('nova<span', html)
        self.assertIn('Segundo párrafo', html)

    def test_sin_destinatarios_no_envia(self):
        self.assertFalse(correo.enviar('x', 'y', ['']))
        self.assertEqual(len(mail.outbox), 0)


@override_settings(NOVAPAY_VERIFICAR_CORREO=False, NOVAPAY_URL_BASE='https://novapay.test')
class CuentaCreadaTests(TestCase):

    def test_al_crear_cuenta_bienvenida_y_aviso_a_admin(self):
        Usuario.objects.create_superuser(email='admin@x.cl', password='x')
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('registro'), DATOS)
        asuntos = {m.subject: m.to for m in mail.outbox}
        self.assertIn(['nuevo@x.cl'], asuntos.values())
        self.assertTrue(any('Bienvenido' in a for a in asuntos))
        self.assertTrue(any('por aprobar' in a and destino == ['admin@x.cl'] for a, destino in asuntos.items()))


class ContrasenaTests(TestCase):

    def setUp(self):
        cache.clear()
        Usuario.objects.create_user(email='c@x.cl', password='ClaveVieja.2026')

    def test_link_con_html_y_aviso_al_cambiar(self):
        self.client.post(reverse('password_reset'), {'email': 'c@x.cl'})
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Crear contraseña nueva', mail.outbox[0].alternatives[0][0])
        link = re.search(r'https?://\S+/restablecer/\S+/', mail.outbox[0].body).group(0)
        r = self.client.get(link.split('testserver')[-1], follow=True)
        self.client.post(r.redirect_chain[-1][0], {'new_password1': 'ClaveNueva.2026', 'new_password2': 'ClaveNueva.2026'})
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn('contraseña fue cambiada', mail.outbox[1].subject)


class ComandoPruebaTests(TestCase):

    def test_sin_smtp_explica_que_falta(self):
        with self.assertRaisesMessage(CommandError, 'NOVAPAY_EMAIL_HOST'):
            call_command('probar_correo', 'a@x.cl', stdout=StringIO())

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend', EMAIL_HOST='smtp-relay.brevo.com',
                       EMAIL_PORT=587, EMAIL_HOST_USER='usuario@smtp-brevo.com', EMAIL_HOST_PASSWORD='secreto-largo')
    def test_no_muestra_la_clave(self):
        from unittest import mock
        salida = StringIO()
        with mock.patch('config.correo.EmailMultiAlternatives.send', return_value=1):
            call_command('probar_correo', 'a@x.cl', stdout=salida)
        texto = salida.getvalue()
        self.assertIn('OK', texto)
        self.assertNotIn('secreto-largo', texto)
        self.assertIn('smtp-relay.brevo.com:587', texto)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend', EMAIL_HOST='smtp-relay.brevo.com',
                       EMAIL_PORT=587, NOVAPAY_URL_BASE='https://novapay.test')
    def test_todos_envia_los_seis_correos_sin_tocar_la_base(self):
        from unittest import mock
        enviados = []

        def capturar(mensaje, *args, **kwargs):
            enviados.append(mensaje.subject)
            return 1
        salida = StringIO()
        with mock.patch('django.core.mail.EmailMessage.send', autospec=True, side_effect=capturar):
            call_command('probar_correo', 'prueba@x.cl', '--todos', stdout=salida)
        self.assertEqual(len(enviados), 6, enviados)
        self.assertTrue(any('código' in s for s in enviados))
        self.assertTrue(any('Bienvenido' in s for s in enviados))
        self.assertTrue(any('por aprobar' in s for s in enviados))
        self.assertTrue(any('contraseña' in s.lower() and 'cambiada' not in s for s in enviados))
        self.assertTrue(any('cambiada' in s for s in enviados))
        self.assertTrue(any('aprobado' in s for s in enviados))
        self.assertFalse(Usuario.objects.exists())
        self.assertIn('6 correos de prueba', salida.getvalue())
