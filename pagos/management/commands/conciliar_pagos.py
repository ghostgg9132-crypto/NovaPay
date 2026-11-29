from django.core.management.base import BaseCommand

from pagos import servicios


class Command(BaseCommand):
    help = (
        'Consulta a los proveedores los pagos que quedaron pendientes y marca '
        'como expirados los enlaces vencidos. Conviene ejecutarlo cada 15 minutos.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--minutos', type=int, default=15,
                            help='Antigüedad mínima de los pagos pendientes a revisar.')

    def handle(self, *args, **opciones):
        from usuarios.verificacion import limpiar_vencidos
        limpiar_vencidos()
        expirados = servicios.expirar_enlaces()
        revisados = servicios.conciliar_pendientes(opciones['minutos'])
        from pagos import mp_marketplace
        mp_marketplace.renovar_por_vencer()
        self.stdout.write(self.style.SUCCESS(
            f'Enlaces expirados: {expirados}. Pagos pendientes revisados: {revisados}.'
        ))
