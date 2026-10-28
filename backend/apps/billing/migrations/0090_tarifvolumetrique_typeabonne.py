from django.db import migrations, models


def copier_institutionnel(apps, schema_editor):
    """Les tarifs « institutionnel » deviennent des tarifs du type d'abonné Institutionnel ;
    les autres restent des tarifs ordinaires (type d'abonné vide)."""
    TarifVolumetrique = apps.get_model('billing', 'TarifVolumetrique')
    TarifVolumetrique.objects.filter(institutionnel=True).update(typeabonne='institutionnel')


def restaurer_institutionnel(apps, schema_editor):
    TarifVolumetrique = apps.get_model('billing', 'TarifVolumetrique')
    TarifVolumetrique.objects.filter(typeabonne='institutionnel').update(institutionnel=True)


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0089_tarifs_volumetriques_vers_branchement'),
    ]

    operations = [
        migrations.AddField(
            model_name='tarifvolumetrique',
            name='typeabonne',
            field=models.CharField(
                blank=True, null=True, max_length=255, verbose_name="Type d'abonné",
                choices=[('particulier', 'Particulier'), ('boutique', 'Boutique'), ('prive', 'Privé'),
                         ('public', 'Public'), ('institutionnel', 'Institutionnel')],
                help_text="Vide = tarif ordinaire du type de point d'eau. Renseigné (ex. Institutionnel) : appliqué aux points d'eau de ce type d'abonné ; à défaut de tarif dédié, ils prennent le tarif ordinaire.",
            ),
        ),
        migrations.RunPython(copier_institutionnel, restaurer_institutionnel),
        migrations.RemoveField(
            model_name='tarifvolumetrique',
            name='institutionnel',
        ),
    ]
