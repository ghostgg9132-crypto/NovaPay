from django.core.management.base import BaseCommand

from pagos import servicios
from usuarios.models import Usuario


class Command(BaseCommand):
    help = 'Genera las liquidaciones pendientes de todos los comercios con saldo.'

    def handle(self, *args, **opciones):
        total = 0
        for comercio in Usuario.objects.filter(rol=Usuario.Roles.COMERCIO):
            for liquidacion in servicios.generar_liquidaciones(comercio):
                total += 1
                self.stdout.write(f'{comercio.email}: {liquidacion.monto} {liquidacion.moneda}')
        self.stdout.write(self.style.SUCCESS(f'Liquidaciones creadas: {total}.'))
