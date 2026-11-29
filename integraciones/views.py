from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages

from pagos import mp_marketplace, proveedores as pasarela
from pagos.models import CuentaMercadoPago
from .models import ConexionProveedor


@login_required
def mis_proveedores(request):

    if request.user.rol != 'comercio':
        return redirect('panel')

    proveedores = ConexionProveedor.objects.filter(
        comercio=request.user
    ).order_by('proveedor')

    return render(
        request,
        'integraciones/mis_proveedores.html',
        {
            'proveedores': proveedores,
            'pasarela': [(p, p.disponible()) for p in pasarela.todos() if p.clave != 'simulador'],
            'split_mp': mp_marketplace.habilitado(),
            'cuenta_mp': CuentaMercadoPago.objects.filter(comercio=request.user).first(),
        }
    )