from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    """Validation de la demande de fonds par le Directeur avant envoi."""

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('accounting', '0041_ddf_diame'),
    ]

    operations = [
        migrations.AlterField(
            model_name='demandefondsdiame',
            name='statut',
            field=models.CharField(choices=[('brouillon', 'Brouillon'), ('soumise', 'À valider par le Directeur'),
                                            ('validee', 'Validée par le Directeur'), ('envoyee', 'Envoyée')],
                                   default='brouillon', max_length=20),
        ),
        migrations.AddField(
            model_name='demandefondsdiame',
            name='valide_par',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='Validée par'),
        ),
        migrations.AddField(
            model_name='demandefondsdiame',
            name='valide_le',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Validée le'),
        ),
        migrations.AddField(
            model_name='demandefondsdiame',
            name='commentaire_validation',
            field=models.TextField(blank=True, default='', verbose_name='Commentaire du Directeur (motif de refus...)'),
        ),
    ]
