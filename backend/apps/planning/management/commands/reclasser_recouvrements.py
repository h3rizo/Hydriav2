"""Reclasse en recouvrement les activités qui portent des paiements forfaitaires (refonte du planning, lot 2).

Décision de l'utilisateur (2026-12-10) : un paiement forfaitaire est relié à une activité de recouvrement.
- Activité d'une autre catégorie (suivi d'ouvrage, hors ouvrage, absence...) portant des paiements :
  elle devient un recouvrement (même UUID, mêmes employés, mêmes détails et bons) ; une note le dit.
- Réparation portant des paiements : la réparation reste (détails, bons, relances) et elle est
  dédoublée en recouvrement (le recouvrement du jour existant pour l'ouvrage et le collecteur, sinon
  une nouvelle activité) ; ses paiements passent sur ce recouvrement.

Idempotente (seuls les paiements sans recouvrement sont traités). Sans --appliquer : simulation.
Appelée aussi par migrer_planning_activites, après la copie.
"""
import uuid

from django.core.management.base import BaseCommand
from django.db import connection, transaction

R = 'activites_recouvrement'
MARQUE = '[Refonte 2026-12]'
COMMUN = ('date_debut, date_fin, statut, est_validee, remarque, bilan, suite_a_donner, date_signalement, priorite_suivi, '
          'verification, commentaire_verification, photo, prevu_matinee, prevu_apres_midi, prevu_nuitee, created_at, '
          'updated_at, employe_id, fiche_poste_id, ouvrage_id, type_activite_id')
AVEC_CIBLE = {'activites_suivi_ouvrage': 'suiviouvrage', 'activites_hors_ouvrage': 'horsouvrage',
              'activites_chantier': 'chantieractivite', 'activites_entretien': 'entretienouvrage',
              'activites_rehabilitation': 'rehabilitation'}
FICHE_COLLECTE = 'Collecte des paiements forfaitaires'
STATUT_COMMUN = ("CASE x.statut WHEN 'en_cours' THEN 'en_cours' WHEN 'terminee' THEN 'termine' WHEN 'validee' THEN 'termine' "
                 "WHEN 'annulee' THEN 'annule' WHEN 'reportee' THEN 'reporte' ELSE 'planifie' END")
TZ = 'Indian/Antananarivo'


class _Simulation(Exception):
    pass


def reclasser(c):
    """Fait le reclassement avec le curseur c (dans la transaction de l'appelant). Renvoie les comptes."""
    st = {'deplacees': {}, 'reparations': 0, 'recouvrements_crees': 0, 'recouvrements_reutilises': 0,
          'paiements_relies': 0}
    c.execute("SET LOCAL hydria.deplacement_activite = 'on'")
    c.execute("""CREATE TEMP TABLE rc_cible ON COMMIT DROP AS
                 SELECT DISTINCT r.id, r.activite_table FROM paiements_forfaitaires p
                   JOIN activite_registre r ON r.id = p.planning_id
                  WHERE p.recouvrement_id IS NULL AND r.activite_table <> %s""", [R])
    c.execute("SELECT DISTINCT activite_table FROM rc_cible WHERE activite_table <> 'reparations'")
    for (t,) in c.fetchall():
        st['deplacees'][t] = _deplacer(c, t)
    st.update(_dedoubler_reparations(c))
    c.execute("""UPDATE paiements_forfaitaires SET recouvrement_id = planning_id
                  WHERE recouvrement_id IS NULL AND planning_id IN (SELECT id FROM activites_recouvrement)""")
    st['paiements_relies'] += c.rowcount
    # Décision de l'utilisateur (2026-12-13) : un paiement relié à un recouvrement ne compte plus sur la
    # réparation d'origine ; planning_id suit le recouvrement (vide si le recouvrement n'a pas de ligne
    # plannings, colonne retirée au lot 8).
    c.execute("""UPDATE paiements_forfaitaires pf
                    SET planning_id = CASE WHEN EXISTS (SELECT 1 FROM plannings p WHERE p.id = pf.recouvrement_id)
                                           THEN pf.recouvrement_id END
                  WHERE pf.recouvrement_id IS NOT NULL AND pf.planning_id IS NOT NULL
                    AND pf.planning_id <> pf.recouvrement_id""")
    st['paiements_detaches_reparation'] = c.rowcount
    c.execute("DROP TABLE IF EXISTS rc_cible")
    return st


def _deplacer(c, t):
    ids = "(SELECT id FROM rc_cible WHERE activite_table = '%s')" % t
    c.execute(f"SELECT count(*) FROM {ids} x")
    n = c.fetchone()[0]
    # 1. Employés (titulaire et participants) vers la nouvelle table ; occupations de l'ancienne retirées
    #    avant l'insertion (une absence reclassée en travail ne doit pas se heurter à elle-même).
    c.execute(f"UPDATE activite_employe SET activite_table = %s WHERE activite_table = %s AND activite_id IN {ids}", [R, t])
    c.execute(f"DELETE FROM occupation WHERE source_table = %s AND source_id IN {ids}", [t])
    # 2. Même ligne dans activites_recouvrement (même UUID ; registre mis à jour par 0084).
    cible = ', cible_equipement_id, cible_point_eau_id, activite_parente_id, phase_id' if t in AVEC_CIBLE else ''
    note = f"{MARQUE} Reclassé en recouvrement (paiements forfaitaires), ancienne table : {t}."
    # Expression calculée hors du f-string : Python < 3.12 refuse « \\ » dans une expression de f-string.
    colonnes_avec_note = COMMUN.replace('remarque', "concat_ws(E'\\n', remarque, %s)")
    c.execute(f"""INSERT INTO {R} (id, {COMMUN}{cible})
                  SELECT id, {colonnes_avec_note}{cible} FROM {t} WHERE id IN {ids}""",
              [note])
    # 3. Composants, puis suppression de l'ancienne ligne (le registre et le miroir sont gardés par 0084).
    if t in AVEC_CIBLE:
        col = AVEC_CIBLE[t]
        for suffixe, comp in (('equipement', 'composanttypeequipement_id'), ('point_eau', 'composanttypepointeau_id')):
            c.execute(f"""INSERT INTO {R}_composants_{suffixe} (recouvrement_id, {comp})
                          SELECT {col}_id, {comp} FROM {t}_composants_{suffixe} WHERE {col}_id IN {ids} ON CONFLICT DO NOTHING""")
            c.execute(f"DELETE FROM {t}_composants_{suffixe} WHERE {col}_id IN {ids}")
    c.execute(f"DELETE FROM {t} WHERE id IN {ids}")
    return n


def _dedoubler_reparations(c):
    st = {'reparations': 0, 'recouvrements_crees': 0, 'recouvrements_reutilises': 0, 'paiements_relies': 0}
    c.execute("SELECT id, type_activites_id FROM fiches_poste WHERE tache = %s ORDER BY id LIMIT 1", [FICHE_COLLECTE])
    fiche = c.fetchone()
    c.execute(f"""SELECT x.id, x.ouvrage_id, x.assigne_a_id, x.date_debut_travaux, x.date_fin_travaux
                    FROM reparations x JOIN rc_cible k ON k.id = x.id ORDER BY x.date_debut_travaux""")
    for rep_id, ouvrage_id, emp, debut, fin in c.fetchall():
        st['reparations'] += 1
        c.execute(f"""SELECT id FROM {R} WHERE ouvrage_id IS NOT DISTINCT FROM %s AND employe_id IS NOT DISTINCT FROM %s
                        AND (date_debut AT TIME ZONE '{TZ}')::date = (%s::timestamptz AT TIME ZONE '{TZ}')::date
                      ORDER BY created_at LIMIT 1""", [ouvrage_id, emp, debut])
        row = c.fetchone()
        if row:
            nouvel_id = row[0]
            st['recouvrements_reutilises'] += 1
        else:
            nouvel_id = uuid.uuid4()
            note = f"{MARQUE} Recouvrement dédoublé de la réparation {rep_id} (paiements forfaitaires)."
            c.execute(f"""INSERT INTO {R} (id, date_debut, date_fin, statut, est_validee, remarque, bilan, suite_a_donner,
                              date_signalement, verification, commentaire_verification, prevu_matinee, prevu_apres_midi,
                              prevu_nuitee, created_at, updated_at, employe_id, fiche_poste_id, ouvrage_id, type_activite_id)
                          SELECT %s, x.date_debut_travaux, coalesce(x.date_fin_travaux, x.date_debut_travaux + interval '1 day'),
                                 {STATUT_COMMUN}, x.est_validee, %s, NULL, NULL, x.date_signalement, NULL, NULL,
                                 x.prevu_matinee, x.prevu_apres_midi, x.prevu_nuitee, now(), now(), x.assigne_a_id,
                                 %s, x.ouvrage_id, %s
                            FROM reparations x WHERE x.id = %s""",
                      [nouvel_id, note, fiche[0] if fiche else None, fiche[1] if fiche else None, rep_id])
            # participants de la réparation, aussi sur le recouvrement
            c.execute(f"""INSERT INTO activite_employe (id, activite_table, activite_id, employe_id, role, is_present, notes, created_at, updated_at)
                          SELECT gen_random_uuid(), %s, %s, employe_id, 'participant', is_present, notes, now(), now()
                            FROM activite_employe WHERE activite_table = 'reparations' AND activite_id = %s AND role = 'participant'
                          ON CONFLICT DO NOTHING""", [R, nouvel_id, rep_id])
            st['recouvrements_crees'] += 1
        c.execute("UPDATE paiements_forfaitaires SET recouvrement_id = %s WHERE planning_id = %s AND recouvrement_id IS NULL",
                  [nouvel_id, rep_id])
        st['paiements_relies'] += c.rowcount
    return st


class Command(BaseCommand):
    help = "Reclasse en recouvrement les activités qui portent des paiements forfaitaires (refonte, lot 2)."

    def add_arguments(self, parser):
        parser.add_argument('--appliquer', action='store_true', help="Valider (sinon simulation).")

    def handle(self, *args, **opts):
        try:
            with transaction.atomic():
                c = connection.cursor()
                st = reclasser(c)
                c.execute("""SELECT count(*), count(recouvrement_id), count(*) FILTER (WHERE planning_id IS NOT NULL AND recouvrement_id IS NULL)
                               FROM paiements_forfaitaires""")
                total, relies, orphelins = c.fetchone()
                self.stdout.write('[INFO] %s' % st)
                self.stdout.write('[INFO] paiements : %d, reliés à un recouvrement : %d, avec planning mais sans recouvrement : %d'
                                  % (total, relies, orphelins))
                if not opts['appliquer']:
                    raise _Simulation()
        except _Simulation:
            self.stdout.write('[INFO] Simulation : transaction annulée.')
            return
        self.stdout.write('[OK] Reclassement validé.')
