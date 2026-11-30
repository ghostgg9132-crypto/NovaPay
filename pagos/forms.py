from datetime import timedelta
from decimal import Decimal

from django import forms
from django.conf import settings
from django.utils import timezone

from .models import EnlacePago


class EnlacePagoForm(forms.ModelForm):

    dias_vigencia = forms.IntegerField(
        required=False,
        min_value=1,
        max_value=365,
        label='Vigencia (días)',
        help_text='Opcional. Si lo dejas vacío, el enlace no vence.',
        widget=forms.NumberInput(attrs={
            'class': 'form-control',
            'placeholder': 'Ej: 7',
        }),
    )

    class Meta:
        model = EnlacePago
        fields = [
            'descripcion',
            'monto',
            'moneda',
        ]

        labels = {
            'descripcion': 'Descripción del cobro',
            'monto': 'Monto a cobrar',
            'moneda': 'Moneda',
        }

        widgets = {
            'descripcion': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Ej: Torta tres leches 2 kg',
            }),
            'monto': forms.NumberInput(attrs={
                'class': 'form-control',
                'placeholder': 'Ej: 15000',
                'inputmode': 'decimal',
                'min': '1',
                'step': '0.01',
            }),
            'moneda': forms.Select(attrs={
                'class': 'form-control',
            }),
        }

    def clean_monto(self):
        monto = self.cleaned_data['monto']

        if monto <= 0:
            raise forms.ValidationError(
                'El monto debe ser mayor que cero.'
            )

        return monto

    def clean(self):
        datos = super().clean()
        monto = datos.get('monto')
        moneda = datos.get('moneda')

        if monto is not None and moneda == EnlacePago.Monedas.CLP:
            if monto != monto.to_integral_value():
                self.add_error('monto', 'Los pesos chilenos no tienen decimales.')

            minimo = Decimal(str(getattr(settings, 'NOVAPAY_MONTO_MINIMO_CLP', 50)))
            if monto < minimo:
                self.add_error('monto', f'El monto mínimo es ${minimo:,.0f} CLP.'.replace(',', '.'))

        return datos

    def save(self, commit=True):
        enlace = super().save(commit=False)
        dias = self.cleaned_data.get('dias_vigencia')
        enlace.expira = timezone.now() + timedelta(days=dias) if dias else None

        if commit:
            enlace.save()

        return enlace
