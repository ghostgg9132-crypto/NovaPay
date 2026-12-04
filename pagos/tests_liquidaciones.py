"""Datos de abono del comercio, liquidación con copia de la cuenta y aviso al transferir."""
from decimal import Decimal

from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from usuarios.models import Usuario
from . import servicios
from .models import EnlacePago, Liquidacion, Transaccion

DATOS = {
    'modalidad_liquidacion': 'clp', 'criptomoneda_preferida': 'USDT',
    'titular_nombre': 'Ana  Pérez', 'titular_rut': '11.111.111-1', 'banco': 'banco_estado',
    'tipo_cuenta': 'vista', 'numero_cuenta': '11 111 111', 'correo_abono': 'pagos@tienda.cl',
    'red_cripto': '', 'billetera_cripto': '',
}


@override_settings(NOVAPAY_URL_BASE='https://novapay.test')
class LiquidacionesTests(TestCase):

    def setUp(self):
        self.comercio = Usuario.objects.create_user(email='tienda@x.cl', password='x', aprobado=True,
                                                    nombre_comercio='Tienda')
        self.admin = Usuario.objects.create_superuser(email='admin@x.cl', password='x')
        enlace = EnlacePago.objects.create(comercio=self.comercio, descripcion='Polera',
                                           monto=Decimal('10000'), moneda='CLP')
        self.pago = Transaccion.objects.create(enlace=enlace, monto=Decimal('10000'), monto_cobrado=10000,
                                               proveedor='flow', orden_compra='NPLIQ1',
                                               estado=Transaccion.Estados.APROBADA)

    def guardar_datos(self, **cambios):
        self.client.force_login(self.comercio)
        return self.client.post(reverse('preferencias_liquidacion'), {**DATOS, **cambios})

    def test_guarda_y_normaliza_cuenta_bancaria(self):
        r = self.guardar_datos()
        self.assertRedirects(r, reverse('preferencias_liquidacion'), fetch_redirect_response=False)
        self.comercio.refresh_from_db()
        self.assertEqual(self.comercio.titular_rut, '11111111-1')
        self.assertEqual(self.comercio.numero_cuenta, '11111111')
        self.assertEqual(self.comercio.titular_nombre, 'Ana Pérez')
        self.assertIn('Banco: BancoEstado', self.comercio.datos_abono())

    def test_rut_invalido_y_cuenta_incompleta(self):
        r = self.guardar_datos(titular_rut='11.111.111-2', numero_cuenta='')
        self.assertContains(r, 'El RUT ingresado no es válido')
        self.assertContains(r, 'Completa este dato')

    def test_billetera_de_red_equivocada(self):
        r = self.guardar_datos(modalidad_liquidacion='cripto', red_cripto='TRC20',
                               billetera_cripto='0x' + 'a' * 40)
        self.assertContains(r, 'no corresponde a la red')

    def test_detalle_del_pago_muestra_a_donde_se_liquida(self):
        self.client.force_login(self.comercio)
        r = self.client.get(reverse('detalle_transaccion', args=[self.pago.codigo]))
        self.assertContains(r, 'Ingresar mis datos de abono')
        self.guardar_datos()
        r = self.client.get(reverse('detalle_transaccion', args=[self.pago.codigo]))
        self.assertContains(r, 'Se transferirá en tu próxima liquidación')
        self.assertContains(r, '7500')

    def test_liquidar_guarda_datos_y_marcar_transferida_avisa(self):
        self.guardar_datos()
        self.client.force_login(self.admin)
        self.client.post(reverse('admin_panel'), {'accion': 'liquidar', 'comercio': self.comercio.pk})
        liquidacion = Liquidacion.objects.get()
        self.assertIn('Número de cuenta: 11111111', liquidacion.datos_abono)

        r = self.client.get(reverse('admin_panel'))
        self.assertContains(r, 'Copiar datos')

        # Sin referencia no se marca
        self.client.post(reverse('admin_panel'), {'accion': 'marcar_transferida', 'liquidacion': liquidacion.pk})
        liquidacion.refresh_from_db()
        self.assertEqual(liquidacion.estado, Liquidacion.Estados.PENDIENTE)

        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('admin_panel'), {'accion': 'marcar_transferida',
                                                      'liquidacion': liquidacion.pk, 'referencia': 'TEF 123'})
        liquidacion.refresh_from_db()
        self.assertEqual(liquidacion.estado, Liquidacion.Estados.PAGADA)
        self.assertEqual(liquidacion.referencia_transferencia, 'TEF 123')
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('pagos@tienda.cl', mail.outbox[0].to)
        self.assertIn('TEF 123', mail.outbox[0].body)

        # Si el comercio cambia su cuenta, la liquidación conserva la original
        self.guardar_datos(numero_cuenta='999')
        liquidacion.refresh_from_db()
        self.assertIn('11111111', liquidacion.datos_abono)

    def test_marcar_dos_veces_no_duplica_aviso(self):
        self.guardar_datos()
        liquidacion = servicios.generar_liquidaciones(self.comercio)[0]
        with self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(servicios.marcar_liquidacion_pagada(liquidacion.pk, 'A'))
            self.assertFalse(servicios.marcar_liquidacion_pagada(liquidacion.pk, 'B'))
        self.assertEqual(len(mail.outbox), 1)
