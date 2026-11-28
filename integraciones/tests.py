from django.test import TestCase
from django.urls import reverse

from usuarios.models import Usuario


class ProveedoresTests(TestCase):

    def test_comercio_ve_sus_proveedores(self):
        usuario = Usuario.objects.create_user(email='c@x.cl', password='x')
        self.client.force_login(usuario)
        respuesta = self.client.get(reverse('mis_proveedores'))
        self.assertEqual(respuesta.status_code, 200)

    def test_requiere_login(self):
        respuesta = self.client.get(reverse('mis_proveedores'))
        self.assertEqual(respuesta.status_code, 302)
