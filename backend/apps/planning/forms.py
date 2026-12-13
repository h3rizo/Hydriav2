from django import forms
from .models import Indemnite


class IndemniteForm(forms.ModelForm):
    class Meta:
        model = Indemnite
        fields = ['indemnite_type', 'indemnite_amount', 'indemnite_date', 'indemnite_description', 'indemnite_status', 'employee']
        widgets = {
            'indemnite_type': forms.Select(attrs={
                'class': 'select select-bordered w-full'
            }),
            'indemnite_amount': forms.NumberInput(attrs={
                'class': 'input input-bordered w-full',
                'step': '0.01',
                'placeholder': '0.00'
            }),
            'indemnite_date': forms.DateInput(attrs={
                'type': 'date',
                'class': 'input input-bordered w-full'
            }),
            'indemnite_description': forms.Textarea(attrs={
                'class': 'textarea textarea-bordered w-full',
                'rows': 3,
                'placeholder': 'Description de l\'indemnité'
            }),
            'indemnite_status': forms.Select(attrs={
                'class': 'select select-bordered w-full'
            }),
            'employee': forms.Select(attrs={
                'class': 'select select-bordered w-full'
            }),
        }