from django.conf import settings


def novapay(request):
    """Datos públicos de la plataforma disponibles en todas las plantillas."""
    from . import proveedores
    from .models import comision_texto

    return {
        'novapay_comision': comision_texto(),
        'novapay_medios': proveedores.disponibles(),
    }
