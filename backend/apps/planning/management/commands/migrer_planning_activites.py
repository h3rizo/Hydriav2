"""Refonte du planning, phase 6 : copie des plannings vers les tables métier.

Idempotent : une activité déjà copiée (présente dans activite_registre) n'est pas recopiée.
Sans --appliquer, tout est fait puis annulé (simulation) ; le rapport est écrit dans les deux cas.

Règles appliquées (PLAN_revise.md, INVENTAIRE_planning.md §8) :
- catégorie = FichePoste.categorie_activite, ou CLASSEMENT_plannings_sans_fiche.csv pour les plannings sans fiche ;
- une journée = [00 h, 24 h) heure de Madagascar ; même UUID que le planning (D4) ;
- réparations : statuts et priorités convertis, cible = equipement / point_eau ;
- tables sans cible (recouvrement, hors ouvrage, suivi, absence) : cible d'origine recopiée dans la remarque ;
- conflits d'occupation (D1, D11, D12) : l'employé qui ne doit pas être occupé est marqué absent de
  l'activité (is_present = false) ; si c'est le seul employé de l'activité, l'activité est annulée
  (statut d'origine recopié dans la remarque). Rien n'est supprimé.
"""
import csv
import json
from collections import defaultdict
from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

TZ = 'Indian/Antananarivo'
TABLE_PAR_CATEGORIE = {
    'reparation': 'reparations',
    'suivi_ouvrage': 'activites_suivi_ouvrage',
    'chantier': 'activites_chantier',
    'absence': 'activites_conge',
    'recouvrement': 'activites_recouvrement',
    'entretien': 'activites_entretien',
    'rehabilitation': 'activites_rehabilitation',
    'hors_ouvrage': 'activites_hors_ouvrage',
}
TABLES_AVEC_CIBLE = {'activites_chantier': 'chantieractivite', 'activites_entretien': 'entretienouvrage',
                     'activites_rehabilitation': 'rehabilitation'}
TYPE_ABSENCE = {
    'conge': 'conge', 'conge demi-journee': 'conge', 'permission': 'permission',
    'permission (demi-journee)': 'permission', 'repos': 'repos', 'repos sur terrain': 'repos',
    'jour ferie': 'ferie', 'recuperation': 'recuperation', 'repos medical': 'repos_medical',
}
TYPES_REPOS = {'repos'}
# Absence gardée en priorité quand deux absences différentes tombent le même jour.
PRIORITE_ABSENCE = ['ferie', 'conge', 'permission', 'repos_medical', 'recuperation', 'repos', 'autre']
MARQUE = '[Refonte 2026-12]'


def _norm(s):
    import unicodedata
    return ' '.join(unicodedata.normalize('NFKD', s or '').encode('ascii', 'ignore').decode().lower().split())


class Command(BaseCommand):
    help = "Copie les plannings vers les tables métier (refonte du planning, phase 6)."

    def add_arguments(self, parser):
        parser.add_argument('--appliquer', action='store_true', help="Valider la transaction (sinon simulation).")
        parser.add_argument('--classement', required=True, help="CLASSEMENT_plannings_sans_fiche.csv")
        parser.add_argument('--decisions', required=True, help="Fichier CSV des décisions de conflit écrit par la commande.")
        parser.add_argument('--rapport', required=True, help="Rapport de contrôle (Markdown).")

    def handle(self, *args, **opts):
        debut = datetime.now()
        try:
            with transaction.atomic():
                c = connection.cursor()
                stats = self._migrer(c, opts)
                controles = self._controler(c)
                self._ecrire_rapport(opts['rapport'], stats, controles, opts['appliquer'], debut)
                if not opts['appliquer']:
                    raise _Simulation()
        except _Simulation:
            self.stdout.write('[INFO] Simulation : transaction annulée. Rapport : %s' % opts['rapport'])
            return
        self.stdout.write('[OK] Migration validée. Rapport : %s' % opts['rapport'])

    # ------------------------------------------------------------------ migration
    def _migrer(self, c, opts):
        stats = {}
        c.execute("SET CONSTRAINTS ALL DEFERRED")
        # 1. Catégorie de chaque planning.
        c.execute("CREATE TEMP TABLE mig (id uuid PRIMARY KEY, cat text, tbl text, type_absence text, "
                  "annule boolean DEFAULT false, note text DEFAULT '') ON COMMIT DROP")
        c.execute("""INSERT INTO mig (id, cat)
                     SELECT p.id, nullif(f.categorie_activite, '') FROM plannings p
                       LEFT JOIN fiches_poste f ON f.id = p.fiche_poste_id
                      WHERE NOT EXISTS (SELECT 1 FROM activite_registre r WHERE r.id = p.id)""")
        with open(opts['classement'], encoding='utf-8-sig') as fh:
            classement = {r['planning_id']: r['categorie'] for r in csv.DictReader(fh, delimiter=';')}
        for pid, cat in classement.items():
            c.execute("UPDATE mig SET cat = %s WHERE id = %s AND cat IS NULL", [cat, pid])
        c.execute("SELECT count(*) FROM mig WHERE cat IS NULL")
        sans = c.fetchone()[0]
        if sans:
            raise CommandError('%d plannings sans catégorie : classer les fiches ou compléter le CSV.' % sans)
        for cat, tbl in TABLE_PAR_CATEGORIE.items():
            c.execute("UPDATE mig SET tbl = %s WHERE cat = %s", [tbl, cat])
        # Type d'absence d'après la fiche.
        c.execute("""SELECT m.id, coalesce(f.tache, p.remarque, '') FROM mig m JOIN plannings p ON p.id = m.id
                       LEFT JOIN fiches_poste f ON f.id = p.fiche_poste_id WHERE m.cat = 'absence'""")
        for pid, tache in c.fetchall():
            t = _norm(tache)
            typ = TYPE_ABSENCE.get(t) or ('repos' if t.startswith('repos') else 'autre')
            c.execute("UPDATE mig SET type_absence = %s WHERE id = %s", [typ, pid])
        c.execute("SELECT count(*) FROM mig")
        stats['plannings_a_copier'] = c.fetchone()[0]

        # 2. Conflits d'occupation : qui ne doit pas être occupé ce jour-là.
        decisions = self._decider_conflits(c)
        stats['decisions'] = len(decisions)
        with open(opts['decisions'], 'w', newline='', encoding='utf-8-sig') as fh:
            w = csv.writer(fh, delimiter=';')
            w.writerow(['planning_id', 'employe_id', 'employe', 'jour', 'activite_retiree', 'activites_gardees', 'regle', 'a_confirmer'])
            for d in decisions:
                w.writerow([d['pid'], d['emp'], d['nom'], d['jour'], d['tache'], d['gardees'], d['regle'], 'oui' if d['a_confirmer'] else ''])
        c.execute("CREATE TEMP TABLE mig_absent (planning_id uuid, employe_id uuid, note text, "
                  "PRIMARY KEY (planning_id, employe_id)) ON COMMIT DROP")
        for d in decisions:
            c.execute("INSERT INTO mig_absent VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                      [d['pid'], d['emp'], '%s %s' % (MARQUE, d['regle'])])
        # Activité à un seul employé : annulée plutôt que vidée.
        c.execute("""WITH emps AS (
                        SELECT p.id, p.employe_uuid_id AS emp FROM plannings p JOIN mig m ON m.id = p.id
                         WHERE p.employe_uuid_id IS NOT NULL
                        UNION SELECT pe.planning_id, pe.employee_id FROM planning_employees pe JOIN mig m ON m.id = pe.planning_id)
                     UPDATE mig SET annule = true, note = a.note
                       FROM mig_absent a
                      WHERE a.planning_id = mig.id AND (SELECT count(*) FROM emps WHERE emps.id = mig.id) = 1""")
        stats['activites_annulees'] = c.rowcount

        # 3. Cible d'origine des tables sans cible -> remarque.
        c.execute("""UPDATE mig SET note = trim(mig.note || ' ' || %s || ' Cible d''origine :'
                        || coalesce(' équipement ' || p.cible_equipement_id::text, '')
                        || coalesce(' point d''eau ' || p.cible_point_eau_id::text, '')
                        || coalesce(' composants ' || (SELECT string_agg(composanttypeequipement_id::text, ',')
                                                       FROM plannings_composants_equipement x WHERE x.planning_id = p.id), '')
                        || coalesce(' composants PE ' || (SELECT string_agg(composanttypepointeau_id::text, ',')
                                                          FROM plannings_composants_point_eau y WHERE y.planning_id = p.id), ''))
                       FROM plannings p
                      WHERE p.id = mig.id AND mig.tbl NOT IN ('reparations', 'activites_chantier', 'activites_entretien', 'activites_rehabilitation')
                        AND (p.cible_equipement_id IS NOT NULL OR p.cible_point_eau_id IS NOT NULL
                             OR EXISTS (SELECT 1 FROM plannings_composants_equipement x WHERE x.planning_id = p.id)
                             OR EXISTS (SELECT 1 FROM plannings_composants_point_eau y WHERE y.planning_id = p.id))""", [MARQUE])
        stats['cibles_recopiees_en_remarque'] = c.rowcount

        # 4. Insertion des activités (titulaire renseigné à l'étape 6).
        jour = "(p.date AT TIME ZONE '%s')::date" % TZ
        debut = "((%s)::timestamp AT TIME ZONE '%s')" % (jour, TZ)
        fin = "(((%s) + 1)::timestamp AT TIME ZONE '%s')" % (jour, TZ)
        remarque = ("CASE WHEN m.annule THEN concat_ws(E'\\n', p.remarque, m.note || ' (statut d''origine : ' || coalesce(p.statut, 'vide') || ')') "
                    "WHEN m.note <> '' THEN concat_ws(E'\\n', p.remarque, m.note) ELSE p.remarque END")
        statut = "CASE WHEN m.annule THEN 'annule' ELSE p.statut END"
        commun_cols = ("id, date_debut, date_fin, statut, est_validee, remarque, bilan, suite_a_donner, date_signalement, "
                       "priorite_suivi, verification, commentaire_verification, photo, prevu_matinee, prevu_apres_midi, "
                       "prevu_nuitee, created_at, updated_at, fiche_poste_id, ouvrage_id, type_activite_id")
        commun_vals = ("p.id, %s, %s, %s, p.estvalide, %s, p.bilan, p.suiteadonner, p.datesignalementactivite, "
                       "p.priorite_suivi, p.verification, p.commentaire_verification, p.photo, p.prevu_matinee, "
                       "p.prevu_apres_midi, p.prevu_nuitee, coalesce(p.created_at, now()), coalesce(p.updated_at, now()), "
                       "p.fiche_poste_id, p.ouvrage_uuid_id, p.type_activite_uuid_id") % (debut, fin, statut, remarque)
        stats['inserees'] = {}
        for tbl in ['activites_suivi_ouvrage', 'activites_recouvrement', 'activites_hors_ouvrage']:
            c.execute(f"INSERT INTO {tbl} ({commun_cols}) SELECT {commun_vals} FROM plannings p JOIN mig m ON m.id = p.id "
                      f"WHERE m.tbl = %s ON CONFLICT (id) DO NOTHING", [tbl])
            stats['inserees'][tbl] = c.rowcount
        for tbl in TABLES_AVEC_CIBLE:
            extra_c, extra_v = ', cible_equipement_id, cible_point_eau_id', ', p.cible_equipement_id, p.cible_point_eau_id'
            if tbl == 'activites_entretien':
                extra_c, extra_v = extra_c + ', debit_mesure', extra_v + ', p.debitmesure'
            c.execute(f"INSERT INTO {tbl} ({commun_cols}{extra_c}) SELECT {commun_vals}{extra_v} FROM plannings p "
                      f"JOIN mig m ON m.id = p.id WHERE m.tbl = %s ON CONFLICT (id) DO NOTHING", [tbl])
            stats['inserees'][tbl] = c.rowcount
        c.execute(f"""INSERT INTO activites_conge ({commun_cols}, type_absence, jour_ferie_id, recuperation_id)
                      SELECT {commun_vals}, m.type_absence,
                             CASE WHEN m.type_absence = 'ferie' THEN (SELECT jf.id FROM jours_feries jf
                                   WHERE jf.date = {jour} AND jf.actif LIMIT 1) END,
                             (SELECT r.id FROM recuperations r WHERE r.planning_recup_id = p.id LIMIT 1)
                        FROM plannings p JOIN mig m ON m.id = p.id WHERE m.tbl = 'activites_conge'
                      ON CONFLICT (id) DO NOTHING""")
        stats['inserees']['activites_conge'] = c.rowcount
        c.execute(f"""INSERT INTO reparations (id, ouvrage_id, equipement_id, point_eau_id, titre, description,
                          type_reparation, priorite, date_signalement, date_prevue, date_debut_travaux, date_fin_travaux,
                          statut, planning_id, photos, usager_informe, created_at, updated_at,
                          fiche_poste_id, type_activite_id, est_validee, remarque, bilan, suite_a_donner, verification,
                          commentaire_verification, debit_mesure, prevu_matinee, prevu_apres_midi, prevu_nuitee)
                      SELECT p.id, p.ouvrage_uuid_id, p.cible_equipement_id, p.cible_point_eau_id,
                             left(coalesce(f.tache, t.nomtype, ''), 200), '', 'reparation',
                             CASE p.priorite_suivi WHEN 'basse' THEN 'basse' WHEN 'haute' THEN 'haute'
                                  WHEN 'critique' THEN 'urgente' ELSE 'moyenne' END,
                             p.datesignalementactivite, {jour}, {debut}, {fin},
                             CASE WHEN m.annule THEN 'annulee'
                                  WHEN p.statut = 'en_cours' THEN 'en_cours'
                                  WHEN p.statut = 'termine' AND p.estvalide THEN 'validee'
                                  WHEN p.statut = 'termine' THEN 'terminee'
                                  WHEN p.statut = 'annule' THEN 'annulee'
                                  ELSE 'planifiee' END,
                             p.id, p.photo, false, coalesce(p.created_at, now()), coalesce(p.updated_at, now()),
                             p.fiche_poste_id, p.type_activite_uuid_id, p.estvalide, {remarque}, p.bilan, p.suiteadonner,
                             p.verification, p.commentaire_verification, p.debitmesure,
                             p.prevu_matinee, p.prevu_apres_midi, p.prevu_nuitee
                        FROM plannings p JOIN mig m ON m.id = p.id
                        LEFT JOIN fiches_poste f ON f.id = p.fiche_poste_id
                        LEFT JOIN typesactivites t ON t.id = p.type_activite_uuid_id
                       WHERE m.tbl = 'reparations'
                      ON CONFLICT (id) DO NOTHING""")
        stats['inserees']['reparations'] = c.rowcount

        # 5. Composants (réparation, chantier, entretien, réhabilitation).
        stats['composants'] = 0
        for tbl, col in list(TABLES_AVEC_CIBLE.items()) + [('reparations', 'reparation')]:
            for suffixe, comp in (('equipement', 'composanttypeequipement_id'), ('point_eau', 'composanttypepointeau_id')):
                c.execute(f"""INSERT INTO {tbl}_composants_{suffixe} ({col}_id, {comp})
                              SELECT x.planning_id, x.{comp} FROM plannings_composants_{suffixe} x
                                JOIN mig m ON m.id = x.planning_id AND m.tbl = %s
                              ON CONFLICT DO NOTHING""", [tbl])
                stats['composants'] += c.rowcount

        # 6. Employés : titulaire et participants, puis titulaire sur l'activité (déclenche l'occupation).
        c.execute("""INSERT INTO activite_employe (id, activite_table, activite_id, employe_id, role, is_present, notes, created_at, updated_at)
                     SELECT gen_random_uuid(), m.tbl, p.id, p.employe_uuid_id, 'titulaire',
                            coalesce(pe.is_present, true) AND a.planning_id IS NULL,
                            concat_ws(' ', pe.notes, a.note), coalesce(pe.created_at, now()), coalesce(pe.updated_at, now())
                       FROM plannings p JOIN mig m ON m.id = p.id
                       LEFT JOIN planning_employees pe ON pe.planning_id = p.id AND pe.employee_id = p.employe_uuid_id
                       LEFT JOIN mig_absent a ON a.planning_id = p.id AND a.employe_id = p.employe_uuid_id AND NOT m.annule
                      WHERE p.employe_uuid_id IS NOT NULL
                     ON CONFLICT DO NOTHING""")
        stats['titulaires'] = c.rowcount
        c.execute("""INSERT INTO activite_employe (id, activite_table, activite_id, employe_id, role, is_present, notes, created_at, updated_at)
                     SELECT gen_random_uuid(), m.tbl, pe.planning_id, pe.employee_id, 'participant',
                            pe.is_present AND a.planning_id IS NULL,
                            nullif(concat_ws(' ', pe.notes, a.note), ''), pe.created_at, pe.updated_at
                       FROM planning_employees pe JOIN mig m ON m.id = pe.planning_id
                       JOIN plannings p ON p.id = pe.planning_id
                       LEFT JOIN mig_absent a ON a.planning_id = pe.planning_id AND a.employe_id = pe.employee_id AND NOT m.annule
                      WHERE pe.employee_id IS DISTINCT FROM p.employe_uuid_id
                     ON CONFLICT DO NOTHING""")
        stats['participants'] = c.rowcount
        for tbl in TABLE_PAR_CATEGORIE.values():
            col = 'assigne_a_id' if tbl == 'reparations' else 'employe_id'
            c.execute(f"UPDATE {tbl} x SET {col} = p.employe_uuid_id FROM plannings p JOIN mig m ON m.id = p.id "
                      f"WHERE x.id = p.id AND m.tbl = %s AND p.employe_uuid_id IS NOT NULL", [tbl])

        # 7. Liens des tables liées vers l'activité.
        stats['liens'] = {}
        # Paiements forfaitaires : reliés à une activité de recouvrement (lot 2, décision du 2026-12-10).
        from apps.planning.management.commands.reclasser_recouvrements import reclasser
        stats['reclassement_recouvrement'] = reclasser(c)
        for table, col_planning, col_activite in [
            ('planningdetails', 'planning_id', 'activite_id'), ('bons_livraison', 'planning_id', 'activite_id'),
            ('planning_pieces', 'planning_id', 'activite_id'),
            ('indemnites', 'planning_id', 'activite_id'), ('pointages_gps', 'planning_id', 'activite_id'),
            ('recuperations', 'planning_travail_id', 'activite_travail_id'),
            ('recuperations', 'planning_recup_id', 'activite_recup_id'),
            ('actions_correctives', 'planning_genere_id', 'activite_generee_id'),
            ('messaging_relances_reparations', 'reparation_id', 'activite_id'),
        ]:
            c.execute(f"UPDATE {table} SET {col_activite} = {col_planning} WHERE {col_activite} IS NULL "
                      f"AND {col_planning} IN (SELECT id FROM activite_registre)")
            stats['liens'][f'{table}.{col_activite}'] = c.rowcount
        c.execute("""UPDATE fiches_stock fs SET bon_livraison_id = b.id
                       FROM bons_livraison b
                      WHERE fs.bon_livraison_id IS NULL
                        AND b.id::text = substring(fs.notes from 'BonLivraison ID: ?([0-9a-fA-F-]{36})')""")
        stats['liens']['fiches_stock.bon_livraison_id'] = c.rowcount
        c.execute("SET CONSTRAINTS ALL IMMEDIATE")
        return stats

    def _decider_conflits(self, c):
        """Une décision = (planning, employé) qui ne doit pas occuper le jour."""
        c.execute(f"""WITH occ AS (
                        SELECT p.id, p.employe_uuid_id AS emp, p.created_at FROM plannings p
                         WHERE p.employe_uuid_id IS NOT NULL AND coalesce(p.statut, '') <> 'annule'
                        UNION
                        SELECT p.id, pe.employee_id, p.created_at FROM planning_employees pe JOIN plannings p ON p.id = pe.planning_id
                         WHERE pe.is_present AND coalesce(p.statut, '') <> 'annule')
                      SELECT o.id::text, o.emp::text, coalesce(e.surnom, e.nom, ''), (p.date AT TIME ZONE '{TZ}')::date::text,
                             m.cat, coalesce(m.type_absence, ''), coalesce(f.tache, p.remarque, '(sans fiche)'), o.created_at
                        FROM occ o JOIN mig m ON m.id = o.id JOIN plannings p ON p.id = o.id
                        LEFT JOIN fiches_poste f ON f.id = p.fiche_poste_id
                        LEFT JOIN employes e ON e.id = o.emp""")
        par_jour = defaultdict(list)
        for pid, emp, nom, jour, cat, typ, tache, cree in c.fetchall():
            par_jour[(emp, jour)].append({'pid': pid, 'emp': emp, 'nom': nom, 'jour': jour, 'cat': cat,
                                          'typ': typ, 'tache': tache, 'cree': cree or datetime.min})
        decisions = []
        for (emp, jour), rows in par_jour.items():
            absences = [r for r in rows if r['cat'] == 'absence']
            travaux = [r for r in rows if r['cat'] != 'absence']
            if not absences or len(rows) < 2:
                continue
            retirees = []
            types = {r['typ'] for r in absences}
            if 'ferie' in types and types & TYPES_REPOS:
                for r in absences:
                    if r['typ'] in TYPES_REPOS:
                        retirees.append((r, 'Repos remplacé par le jour férié (D11)', False))
            restantes = [r for r in absences if r not in [x[0] for x in retirees]]
            if len(restantes) > 1:
                restantes.sort(key=lambda r: (PRIORITE_ABSENCE.index(r['typ']) if r['typ'] in PRIORITE_ABSENCE else 99, r['cree'], r['pid']))
                gardee = restantes[0]
                for r in restantes[1:]:
                    if r['typ'] == gardee['typ']:
                        retirees.append((r, 'Absence en double', False))
                    elif gardee['typ'] == 'ferie':
                        retirees.append((r, '%s retiré : priorité au jour férié (décision du 2026-12-10)' % r['typ'], False))
                    else:
                        retirees.append((r, 'Deux absences différentes : %s gardé (confirmé le 2026-12-10)' % gardee['typ'], False))
                restantes = [gardee]
            if travaux and restantes:
                r = restantes[0]
                if r['typ'] in TYPES_REPOS:
                    retirees.append((r, 'Travail un jour de repos : repos retiré, sans récupération (D12)', False))
                else:
                    retirees.append((r, 'Absence et travail le même jour : travail gardé (confirmé le 2026-12-10)', False))
            gardees = [x for x in rows if x not in [y[0] for y in retirees]]
            for r, regle, a_confirmer in retirees:
                decisions.append({**r, 'regle': regle, 'a_confirmer': a_confirmer,
                                  'gardees': ' + '.join(g['tache'] for g in gardees)})
        return decisions

    # ------------------------------------------------------------------ contrôles
    def _controler(self, c):
        q = lambda sql: (c.execute(sql), c.fetchall())[1]
        ctl = {}
        ctl['plannings'] = q("SELECT count(*) FROM plannings")[0][0]
        ctl['registre'] = q("SELECT activite_table, count(*) FROM activite_registre GROUP BY 1 ORDER BY 2 DESC")
        ctl['plannings_non_copies'] = q("SELECT count(*) FROM plannings p WHERE NOT EXISTS (SELECT 1 FROM activite_registre r WHERE r.id = p.id)")[0][0]
        ctl['employes_attendus'] = q("""SELECT count(*) FROM (SELECT p.id, p.employe_uuid_id FROM plannings p WHERE p.employe_uuid_id IS NOT NULL
                                         UNION SELECT planning_id, employee_id FROM planning_employees) x""")[0][0]
        ctl['activite_employe'] = q("SELECT role, is_present, count(*) FROM activite_employe GROUP BY 1, 2 ORDER BY 1, 2")
        ctl['occupation'] = q("SELECT nature, count(*) FROM occupation GROUP BY 1 ORDER BY 1")
        ctl['occupation_recalculee'] = q("SELECT occupation_resynchroniser()")[0][0]
        ctl['conflits_restants'] = q("""SELECT count(*) FROM occupation a JOIN occupation b ON a.employe_id = b.employe_id AND a.id < b.id
                                         AND a.periode && b.periode AND (a.nature = 'absence' OR b.nature = 'absence')""")[0][0]
        ctl['titulaire_coherent'] = q("""SELECT count(*) FROM plannings p JOIN activite_registre r ON r.id = p.id
                                          WHERE p.employe_uuid_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM activite_employe ae
                                            WHERE ae.activite_id = p.id AND ae.employe_id = p.employe_uuid_id AND ae.role = 'titulaire')""")[0][0]
        ctl['dates'] = q(f"""SELECT count(*) FROM activite_registre r JOIN plannings p ON p.id = r.id
                              LEFT JOIN occupation o ON o.source_id = r.id
                             WHERE o.id IS NOT NULL AND (lower(o.periode) AT TIME ZONE '{TZ}')::date <> (p.date AT TIME ZONE '{TZ}')::date""")[0][0]
        ctl['remarques'] = q("""SELECT count(*) FROM plannings p JOIN (
                                   SELECT id, remarque FROM activites_suivi_ouvrage UNION ALL SELECT id, remarque FROM activites_recouvrement
                                   UNION ALL SELECT id, remarque FROM activites_hors_ouvrage UNION ALL SELECT id, remarque FROM activites_conge
                                   UNION ALL SELECT id, remarque FROM activites_chantier UNION ALL SELECT id, remarque FROM activites_entretien
                                   UNION ALL SELECT id, remarque FROM activites_rehabilitation UNION ALL SELECT id, remarque FROM reparations) a ON a.id = p.id
                                 WHERE p.remarque IS NOT NULL AND position(p.remarque in coalesce(a.remarque, '')) <> 1""")[0][0]
        ctl['composants'] = q("""SELECT (SELECT count(*) FROM plannings_composants_equipement) + (SELECT count(*) FROM plannings_composants_point_eau),
                                  (SELECT count(*) FROM reparations_composants_equipement) + (SELECT count(*) FROM reparations_composants_point_eau)
                                + (SELECT count(*) FROM activites_chantier_composants_equipement) + (SELECT count(*) FROM activites_chantier_composants_point_eau)
                                + (SELECT count(*) FROM activites_entretien_composants_equipement) + (SELECT count(*) FROM activites_entretien_composants_point_eau)
                                + (SELECT count(*) FROM activites_rehabilitation_composants_equipement) + (SELECT count(*) FROM activites_rehabilitation_composants_point_eau)""")[0]
        ctl['liens'] = q("""SELECT 'planningdetails', count(planning_id), count(activite_id), count(*) FILTER (WHERE planning_id IS DISTINCT FROM activite_id AND planning_id IS NOT NULL) FROM planningdetails
                            UNION ALL SELECT 'bons_livraison', count(planning_id), count(activite_id), count(*) FILTER (WHERE planning_id IS DISTINCT FROM activite_id AND planning_id IS NOT NULL) FROM bons_livraison
                            UNION ALL SELECT 'paiements_forfaitaires (recouvrement)', count(planning_id), count(recouvrement_id), count(*) FILTER (WHERE planning_id IS NOT NULL AND recouvrement_id IS NULL) FROM paiements_forfaitaires
                            UNION ALL SELECT 'pointages_gps', count(planning_id), count(activite_id), count(*) FILTER (WHERE planning_id IS DISTINCT FROM activite_id AND planning_id IS NOT NULL) FROM pointages_gps
                            UNION ALL SELECT 'indemnites', count(planning_id), count(activite_id), count(*) FILTER (WHERE planning_id IS DISTINCT FROM activite_id AND planning_id IS NOT NULL) FROM indemnites
                            UNION ALL SELECT 'messaging_relances_reparations', count(reparation_id), count(activite_id), count(*) FILTER (WHERE reparation_id IS DISTINCT FROM activite_id AND reparation_id IS NOT NULL) FROM messaging_relances_reparations
                            UNION ALL SELECT 'recuperations (travail)', count(planning_travail_id), count(activite_travail_id), count(*) FILTER (WHERE planning_travail_id IS DISTINCT FROM activite_travail_id AND planning_travail_id IS NOT NULL) FROM recuperations
                            UNION ALL SELECT 'actions_correctives', count(planning_genere_id), count(activite_generee_id), count(*) FILTER (WHERE planning_genere_id IS DISTINCT FROM activite_generee_id AND planning_genere_id IS NOT NULL) FROM actions_correctives""")
        ctl['diamex'] = q("""SELECT 'par planning', count(*), coalesce(sum(montant), 0), count("numeroDiameX") FROM planningdetails WHERE planning_id IS NOT NULL
                             UNION ALL SELECT 'par activité', count(*), coalesce(sum(montant), 0), count("numeroDiameX") FROM planningdetails WHERE activite_id IS NOT NULL""")
        ctl['fiches_stock'] = q("""SELECT count(*) FILTER (WHERE notes ~ 'BonLivraison ID:'), count(bon_livraison_id),
                                          count(*) FILTER (WHERE notes ~ 'BonLivraison ID:' AND bon_livraison_id IS NULL) FROM fiches_stock""")
        ctl['stock_hash'] = q("""SELECT md5(string_agg(base_id::text || ':' || coalesce(designation_id::text, '-') || ':' || s::text, '|' ORDER BY base_id, designation_id))
                                   FROM (SELECT base_id, designation_id, sum(quantity) s FROM fiches_stock GROUP BY 1, 2) x""")[0][0]
        ctl['reparations_actives'] = q("""SELECT statut, count(*) FROM reparations GROUP BY 1 ORDER BY 2 DESC""")
        ctl['annulees'] = q("""SELECT 'activités annulées (conflit)', count(*) FROM (
                                 SELECT remarque FROM activites_conge UNION ALL SELECT remarque FROM activites_suivi_ouvrage
                                 UNION ALL SELECT remarque FROM activites_hors_ouvrage UNION ALL SELECT remarque FROM activites_recouvrement
                                 UNION ALL SELECT remarque FROM reparations UNION ALL SELECT remarque FROM activites_entretien
                                 UNION ALL SELECT remarque FROM activites_chantier UNION ALL SELECT remarque FROM activites_rehabilitation) x
                                WHERE remarque LIKE '%%' || '""" + MARQUE + """' || '%%statut d''origine%%'""")
        return ctl

    def _ecrire_rapport(self, chemin, stats, ctl, applique, debut):
        def fmt(n):
            return f'{n:,}'.replace(',', ' ') if isinstance(n, int) else str(n)
        L = [f"# Contrôle de la migration du planning (phase 6)", "",
             f"*{datetime.now():%Y-%m-%d %H:%M}, base `{connection.settings_dict['NAME']}`, "
             f"{'migration VALIDÉE' if applique else 'SIMULATION (transaction annulée)'}, "
             f"durée {int((datetime.now() - debut).total_seconds())} s.*", "",
             "## Copie", "",
             f"- Plannings copiés : **{fmt(stats['plannings_a_copier'])}** sur {fmt(ctl['plannings'])} ; "
             f"plannings non copiés après migration : **{ctl['plannings_non_copies']}**.", "",
             "| Table | Activités |", "|---|---|"]
        L += [f"| {t} | {fmt(n)} |" for t, n in ctl['registre']]
        L += ["", f"- Composants : {fmt(ctl['composants'][0])} lignes d'origine, {fmt(ctl['composants'][1])} copiées.",
              f"- Cibles recopiées dans la remarque (tables sans cible) : {stats['cibles_recopiees_en_remarque']}.",
              f"- Remarques d'origine non retrouvées au début de la remarque copiée : **{ctl['remarques']}**.", "",
              "## Employés et occupation", "",
              f"- Couples (planning, employé) d'origine : {fmt(ctl['employes_attendus'])} ; "
              f"titulaires copiés {fmt(stats['titulaires'])}, participants {fmt(stats['participants'])}.", ""]
        L += ["| Rôle | Présent | Lignes |", "|---|---|---|"] + [f"| {r} | {'oui' if p else 'non'} | {fmt(n)} |" for r, p, n in ctl['activite_employe']]
        L += ["", f"- Titulaires du planning absents de la liaison : **{ctl['titulaire_coherent']}**.",
              f"- Occupations : " + ', '.join(f'{n} {fmt(k)}' for n, k in ctl['occupation']) +
              f" ; après reconstruction complète : {fmt(ctl['occupation_recalculee'])}.",
              f"- Chevauchements interdits restants : **{ctl['conflits_restants']}**.",
              f"- Occupations dont le jour diffère du jour du planning : **{ctl['dates']}**.",
              f"- Décisions de conflit : {stats['decisions']} (fichier des décisions), dont "
              f"{stats['activites_annulees']} activités annulées (seul employé) ; le reste en « absent » sur l'activité.", "",
              "## Tables liées", "",
              "| Table | Lien planning | Lien activité | Écarts |", "|---|---|---|---|"]
        L += [f"| {t} | {fmt(a)} | {fmt(b)} | **{d}** |" for t, a, b, d in ctl['liens']]
        L += ["", "## Comptabilité et stock", "",
              "| Détails (planningdetails) | Lignes | Montant | Numéros DiameX |", "|---|---|---|---|"]
        L += [f"| {t} | {fmt(n)} | {fmt(int(s))} Ar | {fmt(d)} |" for t, n, s, d in ctl['diamex']]
        fs = ctl['fiches_stock'][0]
        L += ["", f"- Fiches de stock avec le repère « BonLivraison ID: » : {fmt(fs[0])} ; reliées par `bon_livraison_id` : {fmt(fs[1])} ; "
                  f"repère vers un bon introuvable : **{fmt(fs[2])}**.",
              f"- Stock calculé par magasin et désignation (empreinte md5) : `{ctl['stock_hash']}` (quantités non modifiées par la migration).", "",
              "## Réparations par statut", "", "| Statut | Réparations |", "|---|---|"]
        L += [f"| {s} | {fmt(n)} |" for s, n in ctl['reparations_actives']]
        L += ["", "Attention : le calcul de fonctionnalité des ouvrages (`services_fonctionnalite`) considère comme "
                  "active toute réparation hors terminee/validee/annulee. À réécrire (D13) avant de migrer en production.", "",
              "## Détail technique", "", "```json", json.dumps(stats, ensure_ascii=False, indent=1, default=str), "```", ""]
        with open(chemin, 'w', encoding='utf-8') as fh:
            fh.write('\n'.join(L))


class _Simulation(Exception):
    pass
