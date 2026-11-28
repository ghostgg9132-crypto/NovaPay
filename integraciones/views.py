from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages

from pagos import proveedores as pasarela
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
        }
    )