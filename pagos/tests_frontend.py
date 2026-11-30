"""Pruebas de lo que llega al navegador: cabeceras de seguridad y nada interno a la vista."""
import re

from django.test import TestCase, override_settings
from django.urls import reverse

from usuarios.models import Usuario
from .models import EnlacePago, EventoPago, Transaccion

SCRIPT_EN_LINEA = re.compile(r'<script(?![^>]*\bsrc=)[^>]*>', re.I)
MANEJADOR_EN_LINEA = re.compile(r'\son[a-z]+\s*=\s*["\']', re.I)


class CabecerasTests(TestCase):

    def test_portada_con_csp_y_cabeceras(self):
        r = self.client.get('/')
        csp = r.headers['Content-Security-Policy']
        self.assertIn("script-src 'self' 'nonce-", csp)
        self.assertIn("object-src 'none'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertNotIn('unsafe-inline', csp)
        self.assertIn('camera=()', r.headers['Permissions-Policy'])

    def test_scripts_llevan_el_nonce_de_la_respuesta(self):
        r = self.client.get('/')
        nonce = re.search(r"'nonce-([^']+)'", r.headers['Content-Security-Policy']).group(1)
        self.assertContains(r, f'nonce="{nonce}"')

    def test_paginas_con_sesion_no_se_guardan_en_cache(self):
        comercio = Usuario.objects.create_user(email='c@x.cl', password='x', aprobado=True)
        self.client.force_login(comercio)
        self.assertIn('no-store', self.client.get(reverse('panel')).headers['Cache-Control'])


class SinCodigoEnLineaTests(TestCase):
    """Ninguna página trae JavaScript en línea ni manejadores onclick (la CSP los bloquearía)."""

    def setUp(self):
        self.comercio = Usuario.objects.create_user(email='c@x.cl', password='x', aprobado=True,
                                                    nombre_comercio='Tienda')
        self.admin = Usuario.objects.create_superuser(email='a@x.cl', password='x')
        self.enlace = EnlacePago.objects.create(comercio=self.comercio, descripcion='Polera', monto=15000)
        self.t = Transaccion.objects.create(enlace=self.enlace, monto=15000, monto_cobrado=15000,
                                            proveedor='usdt_polygon', orden_compra='NP9', estado='aprobada')
        EventoPago.objects.create(transaccion=self.t, proveedor='usdt_polygon', tipo='resultado_conciliacion')

    def revisar(self, url):
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, url)
        html = r.content.decode()
        self.assertIsNone(SCRIPT_EN_LINEA.search(html), url)
        self.assertIsNone(MANEJADOR_EN_LINEA.search(html), url)
        self.assertNotIn('style="', html, url)
        self.assertNotIn('<!--', html, url)
        return html

    def test_paginas_publicas(self):
        for url in ('/', reverse('login'), reverse('registro'), reverse('password_reset'),
                    reverse('detalle_pago', args=[self.enlace.codigo])):
            self.revisar(url)

    def test_paginas_del_comercio(self):
        self.client.force_login(self.comercio)
        for nombre in ('panel', 'mis_enlaces', 'mis_transacciones', 'mis_liquidaciones',
                       'crear_enlace', 'preferencias_liquidacion', 'mis_proveedores', 'conversion_moneda'):
            self.revisar(reverse(nombre))
        self.revisar(reverse('detalle_enlace', args=[self.enlace.codigo]))
        html = self.revisar(reverse('detalle_transaccion', args=[self.t.codigo]))
        # Nombres para personas, no claves internas
        self.assertIn('USDT', html)
        self.assertNotIn('usdt_polygon', html)
        self.assertNotIn('resultado_conciliacion', html)
        self.assertIn('Revisión automática del pago', html)

    def test_panel_de_administracion(self):
        self.client.force_login(self.admin)
        self.revisar(reverse('admin_panel'))


class ErroresTests(TestCase):

    @override_settings(DEBUG=False)
    def test_404_con_diseno_propio(self):
        r = self.client.get('/no-existe/')
        self.assertEqual(r.status_code, 404)
        self.assertContains(r, 'No encontramos esta página', status_code=404)
        self.assertNotContains(r, 'Django', status_code=404)
