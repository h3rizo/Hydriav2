from django.db import migrations, models


class Migration(migrations.Migration):
    """Refonte du planning, phase 2 : catégorie métier sur les fiches de poste.

    Purement additive : une colonne texte, vide par défaut (= à classer).
    """

    dependencies = [
        ('employees', '0088_employe_village_base'),
    ]

    operations = [
        migrations.AddField(
            model_name='ficheposte',
            name='categorie_activite',
            field=models.CharField(
                blank=True, default='', max_length=20,
                choices=[
                    ('absence', 'Absence (congé, repos, férié, récupération)'),
                    ('recouvrement', 'Recouvrement forfaitaire'),
                    ('reparation', 'Réparation'),
                    ('entretien', 'Entretien'),
                    ('suivi_ouvrage', 'Suivi ouvrage (Fanarahamaso, contre-visite, relève au volume)'),
                    ('rehabilitation', 'Réhabilitation'),
                    ('chantier', 'Chantier / construction'),
                    ('hors_ouvrage', 'Hors ouvrage (bureau, logistique, réunions)'),
                ],
                verbose_name="Catégorie d'activité",
                help_text="Table métier qui reçoit les activités de cette fiche. Vide : à classer.",
            ),
        ),
    ]
