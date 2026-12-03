def novapay(request):
    """Datos públicos de la plataforma disponibles en todas las plantillas."""
    from .models import comision_texto

    return {
        'novapay_comision': comision_texto(),
    }
