from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.shortcuts import render


# Cobro de ejemplo que se muestra en la portada (claramente marcado como ejemplo)
MONTO_EJEMPLO = Decimal('32000')


def inicio(request):
    try:
        porcentaje = Decimal(str(settings.NOVAPAY_COMISION_PORCENTAJE))
    except (InvalidOperation, ValueError):
        porcentaje = Decimal('0')
    comision = (MONTO_EJEMPLO * porcentaje / 100).quantize(Decimal('1'))

    from pagos import proveedores
    medios = proveedores.disponibles()
    return render(request, 'index.html', {
        'ejemplo_monto': MONTO_EJEMPLO,
        'ejemplo_comision': comision,
        'ejemplo_recibes': MONTO_EJEMPLO - comision,
        'medios_tarjeta': [m for m in medios if m.metodo != 'criptomoneda' and not m.es_prueba],
        'medios_cripto': [m for m in medios if m.metodo == 'criptomoneda'],
    })
