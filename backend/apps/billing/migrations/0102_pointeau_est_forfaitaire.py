from django.db import migrations, models


def poser_case_et_derogations(apps, schema_editor):
    """Tarif forfaitaire deja renseigne (montant ou pourcentage) -> case Oui.

    Les pourcentages qui s'ecartent de la regle (public/prive 100 %, institutionnel 50 %) sont
    conserves en derogation : montants et pourcentages existants ne bougent pas.
    """
    PointEau = apps.get_model('billing', 'PointEau')
    qs = PointEau.objects.filter(models.Q(tarifforfaitaire__gt=0) | models.Q(pourcentage_tarif__isnull=False))
    qs.update(est_forfaitaire=True)
    for point in PointEau.objects.filter(est_forfaitaire=True).only('id', 'typeabonne', 'pourcentage_tarif'):
        regle = 50 if point.typeabonne == 'institutionnel' else 100
        actuel = point.pourcentage_tarif
        if actuel is None:
            PointEau.objects.filter(pk=point.pk).update(pourcentage_tarif=regle)
        elif float(actuel) != float(regle):
            PointEau.objects.filter(pk=point.pk).update(pourcentage_derogatoire=actuel)


class Migration(migrations.Migration):

    dependencies = [
        ('billing', '0101_periodicite_semestrielle'),
    ]

    operations = [
        migrations.AddField(
            model_name='pointeau',
            name='est_forfaitaire',
            field=models.BooleanField(default=False, help_text="Oui = point d'eau facture au forfait. Pourcentage deduit du type d'abonne (institutionnel 50 %, sinon 100 %) x tarif plein du type (ConfigTarifForfaitaire).", verbose_name='Tarif forfaitaire'),
        ),
        migrations.AddField(
            model_name='pointeau',
            name='pourcentage_derogatoire',
            field=models.DecimalField(blank=True, decimal_places=4, help_text="Exception a la regle (public/prive 100 %, institutionnel 50 %). Vide = regle du type d'abonne.", max_digits=8, null=True, verbose_name='% dérogatoire du tarif plein'),
        ),
        migrations.AlterField(
            model_name='pointeau',
            name='pourcentage_tarif',
            field=models.DecimalField(blank=True, decimal_places=4, help_text="Calcule : derogation du point, sinon 100 (public/prive) ou 50 (institutionnel), si tarif forfaitaire", max_digits=8, null=True, verbose_name='% du tarif plein'),
        ),
        migrations.RunPython(poser_case_et_derogations, migrations.RunPython.noop),
    ]
