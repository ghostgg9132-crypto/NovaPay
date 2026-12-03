from django.test import TestCase, override_settings
from django.urls import reverse

from usuarios.models import Usuario
from .models import ConexionProveedor


class ProveedoresTests(TestCase):

    @override_settings(MERCADOPAGO_ACCESS_TOKEN='TEST-123', FLOW_API_KEY='KEY', FLOW_SECRET_KEY='SECRETO')
    def test_comercio_ve_solo_mercado_pago(self):
        usuario = Usuario.objects.create_user(email='c@x.cl', password='x')
        ConexionProveedor.objects.create(comercio=usuario, proveedor=ConexionProveedor.Proveedores.FLOW)
        self.client.force_login(usuario)
        respuesta = self.client.get(reverse('mis_proveedores'))
        self.assertContains(respuesta, 'Mercado Pago')
        self.assertNotContains(respuesta, 'Flow')

    def test_requiere_login(self):
        respuesta = self.client.get(reverse('mis_proveedores'))
        self.assertEqual(respuesta.status_code, 302)
