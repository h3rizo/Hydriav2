import uuid

import django.contrib.postgres.constraints
import django.contrib.postgres.fields.ranges
import django.contrib.postgres.indexes
import django.db.models.deletion
from django.contrib.postgres.operations import BtreeGistExtension
from django.db import migrations, models


TRIGGER_SQL = """
CREATE OR REPLACE FUNCTION occupation_controle_chevauchement() RETURNS trigger AS $$
DECLARE
    conflit RECORD;
BEGIN
    -- Verrou par employé : deux saisies simultanées ne peuvent pas passer toutes les deux.
    PERFORM pg_advisory_xact_lock(hashtextextended('occupation:' || NEW.employe_id::text, 0));
    SELECT o.id, o.type_activite, o.nature, o.periode INTO conflit
      FROM occupation o
     WHERE o.employe_id = NEW.employe_id
       AND o.id <> NEW.id
       AND o.periode && NEW.periode
       AND (o.nature = 'absence' OR NEW.nature = 'absence')
     LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION USING
            ERRCODE = '23P01',
            MESSAGE = format('Chevauchement interdit : %s (%s) déjà prévu sur %s pour cet employé',
                             conflit.type_activite, conflit.nature, conflit.periode),
            DETAIL = format('occupation_id=%s', conflit.id),
            CONSTRAINT = 'occupation_absence_travail';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER occupation_controle_chevauchement
    BEFORE INSERT OR UPDATE OF employe_id, periode, nature ON occupation
    FOR EACH ROW EXECUTE FUNCTION occupation_controle_chevauchement();
"""

TRIGGER_REVERSE_SQL = """
DROP TRIGGER IF EXISTS occupation_controle_chevauchement ON occupation;
DROP FUNCTION IF EXISTS occupation_controle_chevauchement();
"""


class Migration(migrations.Migration):
    """Refonte du planning, phase 2 : table occupation + contrôles de chevauchement (D1).

    Purement additive : une extension (btree_gist), une table, une fonction et un trigger.
    """

    dependencies = [
        ('employees', '0089_ficheposte_categorie_activite'),
        ('planning', '0072_phases_activites'),
    ]

    operations = [
        BtreeGistExtension(),
        migrations.CreateModel(
            name='Occupation',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('periode', django.contrib.postgres.fields.ranges.DateTimeRangeField(
                    help_text='Période occupée, bornes [début, fin). Journée entière = 00 h-24 h heure de Madagascar.')),
                ('nature', models.CharField(choices=[('absence', 'Absence'), ('travail', 'Travail')], max_length=10)),
                ('type_activite', models.CharField(
                    help_text="Catégorie de l'activité : reparation, conge, recouvrement...", max_length=30)),
                ('source_table', models.CharField(help_text="Table métier d'origine", max_length=60)),
                ('source_id', models.UUIDField(help_text='Identifiant de la ligne dans la table métier')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('employe', models.ForeignKey(
                    db_column='employe_id', on_delete=django.db.models.deletion.PROTECT,
                    related_name='occupations', to='employees.employe')),
            ],
            options={
                'verbose_name': 'Occupation',
                'verbose_name_plural': 'Occupations',
                'db_table': 'occupation',
                'indexes': [django.contrib.postgres.indexes.GistIndex(
                    fields=['employe', 'periode'], name='occupation_employe_periode_gist')],
            },
        ),
        migrations.AddConstraint(
            model_name='occupation',
            constraint=models.UniqueConstraint(
                fields=('source_table', 'source_id', 'employe'), name='occupation_source_employe_unique'),
        ),
        migrations.AddConstraint(
            model_name='occupation',
            constraint=models.CheckConstraint(
                check=models.Q(('nature__in', ['absence', 'travail'])), name='occupation_nature_valide'),
        ),
        migrations.AddConstraint(
            model_name='occupation',
            constraint=django.contrib.postgres.constraints.ExclusionConstraint(
                condition=models.Q(('nature', 'absence')),
                expressions=[('employe', '='), ('periode', '&&')],
                name='occupation_absences_sans_chevauchement'),
        ),
        migrations.RunSQL(TRIGGER_SQL, TRIGGER_REVERSE_SQL),
    ]
