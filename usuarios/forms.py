from django import forms
from django.contrib.auth.forms import UserCreationForm
from .models import Usuario


def normalizar_rut(rut):
    """Valida un RUT chileno (módulo 11) y lo devuelve como 12345678-K."""
    limpio = rut.replace('.', '').replace('-', '').replace(' ', '').upper()

    if len(limpio) < 2:
        raise forms.ValidationError('Ingresa un RUT válido.')

    cuerpo, dv = limpio[:-1], limpio[-1]

    if not cuerpo.isdigit() or not (dv.isdigit() or dv == 'K'):
        raise forms.ValidationError('El RUT solo puede tener números y K.')

    suma = 0
    factor = 2
    for digito in reversed(cuerpo):
        suma += int(digito) * factor
        factor = 2 if factor == 7 else factor + 1

    resto = 11 - (suma % 11)
    esperado = {11: '0', 10: 'K'}.get(resto, str(resto))

    if dv != esperado:
        raise forms.ValidationError('El RUT ingresado no es válido.')

    return f'{int(cuerpo)}-{dv}'


class RegistroComercioForm(UserCreationForm):

    class Meta:
        model = Usuario

        fields = [
            'email',
            'nombre_comercio',
            'rut',
            'telefono',
        ]

        labels = {
            'email': 'Correo electrónico',
            'nombre_comercio': 'Nombre del comercio',
            'rut': 'RUT del comercio',
            'telefono': 'Teléfono',
        }

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if Usuario.objects.filter(email=email).exists():
            raise forms.ValidationError('Ya existe una cuenta con este correo.')
        return email

    def clean_rut(self):
        rut = self.cleaned_data.get('rut', '').strip()

        if not rut:
            raise forms.ValidationError('El RUT del comercio es obligatorio.')

        rut = normalizar_rut(rut)

        if Usuario.objects.filter(rut=rut).exists():
            raise forms.ValidationError('Ya existe un comercio con este RUT.')

        return rut

    def save(self, commit=True):
        usuario = super().save(commit=False)
        usuario.rol = Usuario.Roles.COMERCIO
        usuario.aprobado = False

        if commit:
            usuario.save()

        return usuario


class PreferenciasLiquidacionForm(forms.ModelForm):

    class Meta:
        model = Usuario

        fields = [
            'modalidad_liquidacion',
            'criptomoneda_preferida',
        ]

        labels = {
            'modalidad_liquidacion': '¿Cómo quieres recibir tu dinero?',
            'criptomoneda_preferida': 'Criptomoneda preferida',
        }

        widgets = {
            'modalidad_liquidacion': forms.Select(
                attrs={'class': 'form-control'}
            ),

            'criptomoneda_preferida': forms.Select(
                attrs={'class': 'form-control'}
            ),
        }