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
    """Cómo y dónde recibe el comercio el dinero de sus liquidaciones."""

    CAMPOS_BANCO = ['banco', 'tipo_cuenta', 'numero_cuenta', 'titular_nombre', 'titular_rut']

    class Meta:
        model = Usuario

        fields = [
            'modalidad_liquidacion',
            'criptomoneda_preferida',
            'titular_nombre',
            'titular_rut',
            'banco',
            'tipo_cuenta',
            'numero_cuenta',
            'correo_abono',
            'red_cripto',
            'billetera_cripto',
        ]

        labels = {
            'modalidad_liquidacion': '¿Cómo quieres recibir tu dinero?',
            'criptomoneda_preferida': 'Criptomoneda preferida',
            'titular_nombre': 'Nombre del titular de la cuenta',
            'titular_rut': 'RUT del titular',
            'banco': 'Banco',
            'tipo_cuenta': 'Tipo de cuenta',
            'numero_cuenta': 'Número de cuenta',
            'correo_abono': 'Correo para el aviso de transferencia',
            'red_cripto': 'Red de tu billetera',
            'billetera_cripto': 'Dirección de tu billetera',
        }

        widgets = {
            'modalidad_liquidacion': forms.Select(attrs={'class': 'form-control'}),
            'criptomoneda_preferida': forms.Select(attrs={'class': 'form-control'}),
            'banco': forms.Select(attrs={'class': 'form-control'}),
            'tipo_cuenta': forms.Select(attrs={'class': 'form-control'}),
            'red_cripto': forms.Select(attrs={'class': 'form-control'}),
            'titular_rut': forms.TextInput(attrs={'placeholder': '12.345.678-9'}),
            'numero_cuenta': forms.TextInput(attrs={'inputmode': 'numeric', 'autocomplete': 'off'}),
            'billetera_cripto': forms.TextInput(attrs={'autocomplete': 'off', 'spellcheck': 'false'}),
        }

    def clean_titular_rut(self):
        rut = self.cleaned_data.get('titular_rut', '').strip()
        return normalizar_rut(rut) if rut else ''

    def clean_numero_cuenta(self):
        numero = self.cleaned_data.get('numero_cuenta', '').replace(' ', '').replace('-', '').replace('.', '')
        if numero and not numero.isdigit():
            raise forms.ValidationError('El número de cuenta solo puede tener números.')
        return numero

    def clean_titular_nombre(self):
        return ' '.join(self.cleaned_data.get('titular_nombre', '').split())

    def clean(self):
        datos = super().clean()
        modalidad = datos.get('modalidad_liquidacion')
        billetera = (datos.get('billetera_cripto') or '').strip()
        red = datos.get('red_cripto')
        datos['billetera_cripto'] = billetera

        banco_completo = all(datos.get(c) for c in self.CAMPOS_BANCO)
        banco_iniciado = any(datos.get(c) for c in self.CAMPOS_BANCO)

        if banco_iniciado and not banco_completo:
            for campo in self.CAMPOS_BANCO:
                if not datos.get(campo) and campo not in self.errors:
                    self.add_error(campo, 'Completa este dato de tu cuenta bancaria.')

        if billetera or red:
            if not (billetera and red):
                self.add_error('billetera_cripto' if not billetera else 'red_cripto',
                               'Indica la red y la dirección de tu billetera.')
            elif not _direccion_valida(billetera, red):
                self.add_error('billetera_cripto', 'La dirección no corresponde a la red elegida. Revísala.')

        if modalidad == Usuario.ModalidadesLiquidacion.CLP and not banco_iniciado:
            raise forms.ValidationError('Para recibir en pesos ingresa los datos de tu cuenta bancaria.')
        if modalidad == Usuario.ModalidadesLiquidacion.CRIPTO and not billetera:
            raise forms.ValidationError('Para recibir en criptomonedas ingresa tu billetera.')
        if modalidad == Usuario.ModalidadesLiquidacion.AMBAS and not banco_iniciado and not billetera:
            raise forms.ValidationError('Ingresa tu cuenta bancaria, tu billetera o ambas.')
        return datos


def _direccion_valida(direccion, red):
    import re
    if red == 'TRC20':
        return bool(re.fullmatch(r'T[1-9A-HJ-NP-Za-km-z]{33}', direccion))
    if red in ('ERC20', 'BEP20'):
        return bool(re.fullmatch(r'0x[0-9a-fA-F]{40}', direccion))
    if red == 'BTC':
        return bool(re.fullmatch(r'(bc1[0-9a-z]{25,62}|[13][1-9A-HJ-NP-Za-km-z]{25,34})', direccion))
    return False
