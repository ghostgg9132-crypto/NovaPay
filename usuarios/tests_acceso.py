"""Pruebas del aviso de clave incorrecta, bloqueo por intentos y restablecimiento de contraseña."""
import re

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Usuario


class LoginTests(TestCase):

    def setUp(self):
        cache.clear()
        self.usuario = Usuario.objects.create_user(email='c@x.cl', password='ClaveSegura.2026', aprobado=True)

    def intentar(self, clave='mala'):
        return self.client.post(reverse('login'), {'email': 'c@x.cl', 'password': clave}, follow=True)

    def test_clave_incorrecta_muestra_aviso_visible_con_enlace(self):
        r = self.intentar()
        self.assertContains(r, 'form-message error')
        self.assertContains(r, 'El correo o la contraseña están incorrectos')
        self.assertContains(r, reverse('password_reset'))
        self.assertContains(r, 'value="c@x.cl"')  # no hay que volver a escribir el correo

    def test_login_muestra_olvide_mi_clave(self):
        self.assertContains(self.client.get(reverse('login')), '¿Olvidaste tu contraseña?')

    def test_bloqueo_despues_de_5_intentos(self):
        for _ in range(5):
            self.intentar()
        r = self.intentar('ClaveSegura.2026')  # ni la clave correcta entra durante el bloqueo
        self.assertContains(r, 'Demasiados intentos fallidos')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_login_correcto_limpia_los_intentos(self):
        self.intentar()
        self.intentar('ClaveSegura.2026')
        self.assertIn('_auth_user_id', self.client.session)


class RestablecerTests(TestCase):

    def setUp(self):
        cache.clear()
        self.usuario = Usuario.objects.create_user(email='c@x.cl', password='ClaveVieja.2026')

    def test_flujo_completo_por_correo(self):
        r = self.client.post(reverse('password_reset'), {'email': 'c@x.cl'})
        self.assertRedirects(r, reverse('password_reset_done'))
        self.assertEqual(len(mail.outbox), 1)
        link = re.search(r'https?://\S+/restablecer/\S+/', mail.outbox[0].body).group(0)
        ruta = link.split('testserver')[-1]

        r = self.client.get(ruta, follow=True)
        self.assertContains(r, 'Crea tu contraseña')
        r = self.client.post(r.redirect_chain[-1][0], {
            'new_password1': 'ClaveNueva.2026', 'new_password2': 'ClaveNueva.2026'
        })
        self.assertRedirects(r, reverse('password_reset_complete'))
        self.usuario.refresh_from_db()
        self.assertTrue(self.usuario.check_password('ClaveNueva.2026'))

        # El link no se puede usar dos veces
        r = self.client.get(ruta, follow=True)
        self.assertContains(r, 'Este link ya no sirve')

    def test_correo_inexistente_no_revela_nada(self):
        r = self.client.post(reverse('password_reset'), {'email': 'nadie@x.cl'})
        self.assertRedirects(r, reverse('password_reset_done'))
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(DEBUG=False, EMAIL_BACKEND='django.core.mail.backends.console.EmailBackend',
                       NOVAPAY_CORREO_CONTACTO='soporte@novatiendabbl.tech')
    def test_sin_correo_configurado_indica_contacto(self):
        r = self.client.get(reverse('password_reset'))
        self.assertContains(r, 'soporte@novatiendabbl.tech')
        r = self.client.post(reverse('password_reset'), {'email': 'c@x.cl'})
        self.assertEqual(r.status_code, 200)

    def test_admin_genera_link_que_funciona(self):
        admin = Usuario.objects.create_superuser(email='admin@x.cl', password='x')
        self.client.force_login(admin)
        r = self.client.post(reverse('admin_panel'), {'accion': 'link_clave', 'email': 'c@x.cl'}, follow=True)
        link = re.search(r'value="([^"]+/restablecer/[^"]+)"', r.content.decode()).group(1)
        self.client.logout()
        ruta = '/' + link.split('/', 3)[3]
        r = self.client.get(ruta, follow=True)
        self.client.post(r.redirect_chain[-1][0], {
            'new_password1': 'OtraClave.2026', 'new_password2': 'OtraClave.2026'
        })
        self.usuario.refresh_from_db()
        self.assertTrue(self.usuario.check_password('OtraClave.2026'))
