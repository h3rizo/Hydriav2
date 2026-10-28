from django.db import migrations


def deplacer_tarifs(apps, schema_editor):
    """La fusion BF + BP (0086) a laissé les tarifs volumétriques sur le type BP désactivé, alors que la
    facturation les cherche par (ouvrage, type du point d'eau) : ils passent sur « Branchement »."""
    TypePointEau = apps.get_model('billing', 'TypePointEau')
    TarifVolumetrique = apps.get_model('billing', 'TarifVolumetrique')
    bp = TypePointEau.objects.filter(nom_type='BP').first()
    branchement = TypePointEau.objects.filter(nom_type='Branchement').first()
    if bp is None or branchement is None:
        return
    TarifVolumetrique.objects.filter(type_point_eau_id=bp.pk).update(type_point_eau_id=branchement.pk)


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0088_remove_pointeau_estbranchementinstitutionnel'),
    ]

    operations = [
        migrations.RunPython(deplacer_tarifs, migrations.RunPython.noop),
    ]
