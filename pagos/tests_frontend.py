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
        html = self.revisar(reverse('admin_panel'))
        # El administrador de Django solo se abre desde el correo del administrador
        self.assertIn('data-ayuda="Panel de administrador"', html)
        self.assertNotIn('>Registros<', html)

    def test_comercio_no_ve_acceso_al_administrador(self):
        self.client.force_login(self.comercio)
        html = self.revisar(reverse('panel'))
        self.assertNotIn('Panel de administrador', html)
        self.assertNotIn(reverse('admin:index'), html)


class GuiasTests(TestCase):

    def test_comercio_nuevo_ve_primeros_pasos(self):
        comercio = Usuario.objects.create_user(email='n@x.cl', password='x', aprobado=True)
        self.client.force_login(comercio)
        r = self.client.get(reverse('panel'))
        self.assertContains(r, 'Primeros pasos')
        self.assertContains(r, '1 de 4 listos')
        self.assertContains(r, 'Agregar datos de abono')

    def test_admin_busca_y_filtra_comercios(self):
        admin = Usuario.objects.create_superuser(email='a@x.cl', password='x')
        Usuario.objects.create_user(email='uno@x.cl', password='x', nombre_comercio='Panadería Uno', aprobado=True)
        Usuario.objects.create_user(email='dos@x.cl', password='x', nombre_comercio='Ferretería Dos')
        self.client.force_login(admin)
        r = self.client.get(reverse('admin_panel'), {'q': 'panad'})
        self.assertContains(r, 'Panadería Uno')
        # Solo aparece en «Comercios por aprobar», no en la lista filtrada por la búsqueda
        self.assertContains(r, 'Ferretería Dos', count=1)
        r = self.client.get(reverse('admin_panel'), {'filtro': 'revision'})
        self.assertContains(r, 'Tienes 1 tarea pendiente')

    def test_link_de_clave_sin_codigo_en_linea(self):
        admin = Usuario.objects.create_superuser(email='a@x.cl', password='x')
        self.client.force_login(admin)
        r = self.client.post(reverse('admin_panel'), {'accion': 'link_clave', 'email': 'a@x.cl'}, follow=True)
        html = r.content.decode()
        self.assertIn('data-seleccionar', html)
        self.assertIsNone(MANEJADOR_EN_LINEA.search(html))
        self.assertNotIn('style="', html)


class TableroTests(TestCase):

    def test_tablero_con_grafico_e_indicadores(self):
        from django.utils import timezone
        admin = Usuario.objects.create_superuser(email='a@x.cl', password='x')
        comercio = Usuario.objects.create_user(email='c@x.cl', password='x', aprobado=True, nombre_comercio='Tienda Uno')
        enlace = EnlacePago.objects.create(comercio=comercio, descripcion='Polera', monto=15000)
        Transaccion.objects.create(enlace=enlace, monto=15000, monto_cobrado=15000, proveedor='webpay',
                                   orden_compra='NPT1', estado='aprobada', es_prueba=False,
                                   autorizado=timezone.now())
        self.client.force_login(admin)
        html = self.client.get(reverse('admin_panel')).content.decode()
        self.assertIn('Ingresos por día', html)
        self.assertIn('class="grafico-valor"', html)
        self.assertIn('Webpay Plus', html)           # medio de pago con su nombre
        self.assertIn('Tienda Uno', html)            # comercios que más venden
        # Las coordenadas del SVG usan punto decimal (la coma regional rompe el gráfico)
        coordenadas = re.findall(r'<rect[^>]*>', html)
        self.assertTrue(coordenadas)
        for rect in coordenadas:
            self.assertNotRegex(rect, r'(x|y|width|height)="[^"]*,', rect)


class TableroAdministradorDjangoTests(TestCase):

    def test_inicio_del_admin_con_tablero_y_pendientes(self):
        admin = Usuario.objects.create_superuser(email='a@x.cl', password='x')
        Usuario.objects.create_user(email='n@x.cl', password='x', nombre_comercio='Nuevo')
        self.client.force_login(admin)
        r = self.client.get(reverse('admin:index'))
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn('Ingresos por día', html)
        self.assertIn('Pendientes', html)
        self.assertIn('1 asunto por revisar', html)
        self.assertIn(reverse('admin:usuarios_usuario_changelist') + '?aprobado__exact=0', html)
        self.assertIn('admin_novapay.css', html)
        # Los registros de siempre siguen debajo del tablero
        self.assertIn('Transacciones', html)

    def test_comercio_no_ve_el_admin(self):
        comercio = Usuario.objects.create_user(email='c@x.cl', password='x', aprobado=True)
        self.client.force_login(comercio)
        r = self.client.get(reverse('admin:index'))
        self.assertEqual(r.status_code, 302)


class ErroresTests(TestCase):

    @override_settings(DEBUG=False)
    def test_404_con_diseno_propio(self):
        r = self.client.get('/no-existe/')
        self.assertEqual(r.status_code, 404)
        self.assertContains(r, 'No encontramos esta página', status_code=404)
        self.assertNotContains(r, 'Django', status_code=404)
