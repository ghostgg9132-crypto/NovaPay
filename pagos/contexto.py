from django.conf import settings


def novapay(request):
    """Datos públicos de la plataforma disponibles en todas las plantillas."""
    from . import proveedores

    return {
        'novapay_comision': settings.NOVAPAY_COMISION_PORCENTAJE.rstrip('0').rstrip('.'),
        'novapay_medios': proveedores.disponibles(),
    }
