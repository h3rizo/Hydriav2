
import json
from collections import defaultdict
from django.db import connection
c = connection.cursor()
def q(sql, p=None):
    c.execute(sql, p or [])
    return c.fetchall()
TZ = 'Indian/Antananarivo'
MARQUE = '[Refonte 2026-12]'
TABLES = ['reparations','activites_suivi_ouvrage','activites_chantier','activites_conge','activites_recouvrement','activites_entretien','activites_rehabilitation','activites_hors_ouvrage']
AVEC_DEBIT = {'reparations','activites_entretien'}
SANS_CIBLE = {'activites_conge'}
SANS_PARENTE = {'activites_conge'}
parts = []
for t in TABLES:
    if t == 'reparations':
        parts.append("""SELECT id, 'reparations'::text tbl, date_debut_travaux date_debut, date_fin_travaux date_fin, statut, est_validee, remarque, bilan,
          suite_a_donner, date_signalement, priorite AS priorite_suivi, verification, commentaire_verification, photos AS photo,
          prevu_matinee, prevu_apres_midi, prevu_nuitee, created_at, updated_at, fiche_poste_id, ouvrage_id, type_activite_id,
          assigne_a_id employe_id, debit_mesure, equipement_id cible_equipement_id, point_eau_id cible_point_eau_id,
          reparation_parente_id parente_id, phase_id FROM reparations""")
    else:
        deb = 'debit_mesure' if t in AVEC_DEBIT else 'NULL::float8'
        cib = 'NULL::uuid, NULL::uuid' if t in SANS_CIBLE else 'cible_equipement_id, cible_point_eau_id'
        par = 'NULL::uuid, NULL::uuid' if t in SANS_PARENTE else 'activite_parente_id, phase_id'
        parts.append(f"""SELECT id, '{t}'::text, date_debut, date_fin, statut, est_validee, remarque, bilan, suite_a_donner, date_signalement,
          priorite_suivi, verification, commentaire_verification, photo, prevu_matinee, prevu_apres_midi, prevu_nuitee, created_at,
          updated_at, fiche_poste_id, ouvrage_id, type_activite_id, employe_id, {deb}, {cib}, {par} FROM {t}""")
c.execute("CREATE TEMP VIEW v_act AS " + " UNION ALL ".join(parts))

R = {}
R['orig'] = q("SELECT count(*) FROM orig.plannings")[0][0]
R['sans_activite'] = q("SELECT count(*) FROM orig.plannings p LEFT JOIN v_act a USING (id) WHERE a.id IS NULL")[0][0]
R['activites_sans_planning'] = q("SELECT tbl, count(*) FROM v_act a LEFT JOIN orig.plannings p USING (id) WHERE p.id IS NULL GROUP BY 1")
R['doublons'] = q("SELECT count(*) FROM (SELECT id FROM v_act GROUP BY id HAVING count(*) > 1) x")[0][0]
R['par_table'] = q("SELECT tbl, count(*) FROM v_act GROUP BY 1 ORDER BY 2 DESC")

marque_suffixe = "(a.remarque LIKE '%%' || %s || '%%')"
# (colonne plannings, expression comparée, règle de justification SQL ou None)
REP_STATUT = """CASE WHEN p.statut = 'en_cours' THEN 'en_cours' WHEN p.statut = 'termine' AND p.estvalide THEN 'validee'
   WHEN p.statut = 'termine' THEN 'terminee' WHEN p.statut = 'annule' THEN 'annulee' ELSE 'planifiee' END"""
REP_PRIO = """CASE p.priorite_suivi WHEN 'basse' THEN 'basse' WHEN 'haute' THEN 'haute' WHEN 'critique' THEN 'urgente' ELSE 'moyenne' END"""
J_ANNUL = "a.statut IN ('annule','annulee') AND a.remarque LIKE '%%statut d''origine : ' || coalesce(p.statut, 'vide') || ')%%'"
COLS = [
 ('date', "p.date = a.date_debut",
   [("D4 : heure ramenée à minuit (même jour à Madagascar)",
     f"(p.date AT TIME ZONE '{TZ}')::date = (a.date_debut AT TIME ZONE '{TZ}')::date AND (a.date_debut AT TIME ZONE '{TZ}')::time = '00:00'")]),
 ('remarque', "p.remarque IS NOT DISTINCT FROM a.remarque",
   [("Note [Refonte 2026-12] ajoutée après la remarque d'origine (conflit ou cible)",
     "(p.remarque IS NULL OR position(p.remarque in a.remarque) = 1) AND substr(a.remarque, coalesce(length(p.remarque), 0) + 1) LIKE '%%[Refonte 2026-12]%%'")]),
 ('statut', "(a.tbl <> 'reparations' AND p.statut IS NOT DISTINCT FROM a.statut) OR (a.tbl = 'reparations' AND a.statut = " + REP_STATUT + " AND p.statut IS NOT NULL)",
   [("Décision de conflit : activité annulée, statut d'origine noté dans la remarque", J_ANNUL),
    ("Réparation : statut vide converti en « planifiee » (correspondance validée, le vide n'est plus distinguable)",
     "a.tbl = 'reparations' AND p.statut IS NULL AND a.statut = 'planifiee'")]),
 ('estvalide', "p.estvalide IS NOT DISTINCT FROM a.est_validee", []),
 ('debitmesure', "p.debitmesure IS NOT DISTINCT FROM a.debit_mesure", []),
 ('bilan', "p.bilan IS NOT DISTINCT FROM a.bilan", []),
 ('suiteadonner', "p.suiteadonner IS NOT DISTINCT FROM a.suite_a_donner", []),
 ('datesignalementactivite', "p.datesignalementactivite IS NOT DISTINCT FROM a.date_signalement", []),
 ('priorite_suivi', "(a.tbl <> 'reparations' AND p.priorite_suivi IS NOT DISTINCT FROM a.priorite_suivi) OR (a.tbl = 'reparations' AND a.priorite_suivi = " + REP_PRIO + " AND p.priorite_suivi IN ('basse','haute','critique'))",
   [("Réparation : priorité « normale » ou vide convertie en « moyenne » (correspondance validée)",
     "a.tbl = 'reparations' AND coalesce(p.priorite_suivi, 'normale') = 'normale' AND a.priorite_suivi = 'moyenne'")]),
 ('verification', "p.verification IS NOT DISTINCT FROM a.verification", []),
 ('commentaire_verification', "p.commentaire_verification IS NOT DISTINCT FROM a.commentaire_verification", []),
 ('photo', "p.photo IS NOT DISTINCT FROM a.photo", []),
 ('prevu_matinee', "p.prevu_matinee IS NOT DISTINCT FROM a.prevu_matinee", []),
 ('prevu_apres_midi', "p.prevu_apres_midi IS NOT DISTINCT FROM a.prevu_apres_midi", []),
 ('prevu_nuitee', "p.prevu_nuitee IS NOT DISTINCT FROM a.prevu_nuitee", []),
 ('created_at', "p.created_at IS NOT DISTINCT FROM a.created_at", [("Vide à l'origine, rempli à la migration", "p.created_at IS NULL")]),
 ('updated_at', "p.updated_at IS NOT DISTINCT FROM a.updated_at", [("Vide à l'origine, rempli à la migration", "p.updated_at IS NULL")]),
 ('employe_uuid_id', "p.employe_uuid_id IS NOT DISTINCT FROM a.employe_id", []),
 ('type_activite_uuid_id', "p.type_activite_uuid_id IS NOT DISTINCT FROM a.type_activite_id", []),
 ('ouvrage_uuid_id', "p.ouvrage_uuid_id IS NOT DISTINCT FROM a.ouvrage_id", []),
 ('fiche_poste_id', "p.fiche_poste_id IS NOT DISTINCT FROM a.fiche_poste_id", []),
 ('cible_equipement_id', "p.cible_equipement_id IS NOT DISTINCT FROM a.cible_equipement_id",
   [("Absence : cible recopiée dans la remarque", "a.tbl = 'activites_conge' AND a.remarque LIKE '%%Cible d''origine%%' || p.cible_equipement_id::text || '%%'")]),
 ('cible_point_eau_id', "p.cible_point_eau_id IS NOT DISTINCT FROM a.cible_point_eau_id",
   [("Absence : cible recopiée dans la remarque", "a.tbl = 'activites_conge' AND a.remarque LIKE '%%Cible d''origine%%' || p.cible_point_eau_id::text || '%%'")]),
 ('reparation_parente_id', "p.reparation_parente_id IS NOT DISTINCT FROM a.parente_id", []),
 ('phase_id', "p.phase_id IS NOT DISTINCT FROM a.phase_id", []),
]
orig_cols = [r[0] for r in q("SELECT column_name FROM information_schema.columns WHERE table_schema='orig' AND table_name='plannings' ORDER BY ordinal_position")]
R['colonnes_non_controlees'] = [x for x in orig_cols if x not in {c_[0] for c_ in COLS} | {'id'}]
res = []
for col, ok, justifs in COLS:
    case = "CASE WHEN " + ok + " THEN 'ok' "
    for i, (lib, cond) in enumerate(justifs):
        case += f"WHEN {cond} THEN 'j{i}' "
    case += "ELSE 'ecart' END"
    rows = q(f"SELECT a.tbl, {case} k, count(*) FROM orig.plannings p JOIN v_act a USING (id) GROUP BY 1, 2")
    for tbl, k, n in rows:
        if k == 'ok':
            continue
        lib = 'ÉCART NON JUSTIFIÉ' if k == 'ecart' else justifs[int(k[1:])][0]
        ex = []
        if k == 'ecart':
            acol = {'date':'date_debut','estvalide':'est_validee','debitmesure':'debit_mesure','suiteadonner':'suite_a_donner','datesignalementactivite':'date_signalement',
                    'employe_uuid_id':'employe_id','type_activite_uuid_id':'type_activite_id','ouvrage_uuid_id':'ouvrage_id','reparation_parente_id':'parente_id'}.get(col, col)
            ex = q(f"SELECT p.id::text, left(p.{col}::text, 80), left(a.{acol}::text, 80) FROM orig.plannings p JOIN v_act a USING (id) WHERE a.tbl = %s AND ({case}) = 'ecart' LIMIT 3", [tbl])
        res.append((col, tbl, lib, n, ex))
R['colonnes'] = res
# Période : date_fin = date_debut + 1 jour (Madagascar)
R['periode'] = q(f"""SELECT a.tbl, count(*) FROM v_act a JOIN orig.plannings p USING (id)
   WHERE a.date_fin IS DISTINCT FROM (((a.date_debut AT TIME ZONE '{TZ}')::date + 1)::timestamp AT TIME ZONE '{TZ}') GROUP BY 1""")

# Participants
c.execute("""CREATE TEMP TABLE att AS
  SELECT p.id act, p.employe_uuid_id emp, 'titulaire'::text role, coalesce(pe.is_present, true) is_present, pe.notes, pe.created_at pe_created, pe.updated_at pe_updated, pe.id IS NOT NULL a_pe
    FROM orig.plannings p LEFT JOIN orig.planning_employees pe ON pe.planning_id = p.id AND pe.employee_id = p.employe_uuid_id
   WHERE p.employe_uuid_id IS NOT NULL
  UNION ALL
  SELECT pe.planning_id, pe.employee_id, 'participant', pe.is_present, pe.notes, pe.created_at, pe.updated_at, true
    FROM orig.planning_employees pe JOIN orig.plannings p ON p.id = pe.planning_id
   WHERE pe.employee_id IS DISTINCT FROM p.employe_uuid_id""")
P = {}
P['attendus'] = q("SELECT role, count(*) FROM att GROUP BY 1")
P['absents_liaison'] = q("SELECT t.role, count(*) FROM att t LEFT JOIN activite_employe ae ON ae.activite_id = t.act AND ae.employe_id = t.emp WHERE ae.id IS NULL GROUP BY 1")
P['absents_ex'] = q("SELECT t.act::text, t.emp::text, t.role FROM att t LEFT JOIN activite_employe ae ON ae.activite_id = t.act AND ae.employe_id = t.emp WHERE ae.id IS NULL LIMIT 5")
P['en_trop'] = q("SELECT ae.role, count(*) FROM activite_employe ae JOIN orig.plannings p ON p.id = ae.activite_id LEFT JOIN att t ON t.act = ae.activite_id AND t.emp = ae.employe_id WHERE t.act IS NULL GROUP BY 1")
P['role'] = q("SELECT count(*) FROM att t JOIN activite_employe ae ON ae.activite_id = t.act AND ae.employe_id = t.emp WHERE ae.role <> t.role")[0][0]
P['presence'] = q("""SELECT t.role, CASE WHEN ae.notes LIKE '%%[Refonte 2026-12]%%' AND t.is_present AND NOT ae.is_present THEN 'justifie' ELSE 'ecart' END, count(*)
   FROM att t JOIN activite_employe ae ON ae.activite_id = t.act AND ae.employe_id = t.emp WHERE ae.is_present IS DISTINCT FROM t.is_present GROUP BY 1, 2""")
P['presence_ex'] = q("""SELECT t.act::text, t.role, t.is_present, ae.is_present, left(ae.notes, 80) FROM att t JOIN activite_employe ae ON ae.activite_id = t.act AND ae.employe_id = t.emp
   WHERE ae.is_present IS DISTINCT FROM t.is_present AND NOT (ae.notes LIKE '%%[Refonte 2026-12]%%' AND t.is_present AND NOT ae.is_present) LIMIT 5""")
P['notes'] = q("""SELECT t.role, CASE WHEN (nullif(t.notes, '') IS NULL OR position(t.notes in ae.notes) = 1) AND ae.notes LIKE '%%[Refonte 2026-12]%%' THEN 'justifie'
     WHEN nullif(t.notes, '') IS NULL AND nullif(ae.notes, '') IS NULL THEN 'ok' ELSE 'ecart' END k, count(*)
   FROM att t JOIN activite_employe ae ON ae.activite_id = t.act AND ae.employe_id = t.emp WHERE ae.notes IS DISTINCT FROM t.notes GROUP BY 1, 2""")
P['notes_ex'] = q("""SELECT t.act::text, t.role, left(t.notes, 60), left(ae.notes, 60) FROM att t JOIN activite_employe ae ON ae.activite_id = t.act AND ae.employe_id = t.emp
   WHERE ae.notes IS DISTINCT FROM t.notes AND NOT ((nullif(t.notes, '') IS NULL OR position(t.notes in ae.notes) = 1) AND ae.notes LIKE '%%[Refonte 2026-12]%%')
     AND NOT (nullif(t.notes, '') IS NULL AND nullif(ae.notes, '') IS NULL) LIMIT 5""")
P['dates_pe'] = q("""SELECT t.role, count(*) FILTER (WHERE ae.created_at IS DISTINCT FROM t.pe_created), count(*) FILTER (WHERE ae.updated_at IS DISTINCT FROM t.pe_updated)
   FROM att t JOIN activite_employe ae ON ae.activite_id = t.act AND ae.employe_id = t.emp WHERE t.a_pe GROUP BY 1""")
P['sans_titulaire_orig'] = q("SELECT count(*) FROM orig.plannings WHERE employe_uuid_id IS NULL")[0][0]
R['participants'] = P

# Composants
c.execute("""CREATE TEMP VIEW v_comp AS
  SELECT reparation_id act, 'E' k, composanttypeequipement_id comp FROM reparations_composants_equipement
  UNION ALL SELECT reparation_id, 'P', composanttypepointeau_id FROM reparations_composants_point_eau
  UNION ALL SELECT chantieractivite_id, 'E', composanttypeequipement_id FROM activites_chantier_composants_equipement
  UNION ALL SELECT chantieractivite_id, 'P', composanttypepointeau_id FROM activites_chantier_composants_point_eau
  UNION ALL SELECT entretienouvrage_id, 'E', composanttypeequipement_id FROM activites_entretien_composants_equipement
  UNION ALL SELECT entretienouvrage_id, 'P', composanttypepointeau_id FROM activites_entretien_composants_point_eau
  UNION ALL SELECT rehabilitation_id, 'E', composanttypeequipement_id FROM activites_rehabilitation_composants_equipement
  UNION ALL SELECT rehabilitation_id, 'P', composanttypepointeau_id FROM activites_rehabilitation_composants_point_eau
  UNION ALL SELECT suiviouvrage_id, 'E', composanttypeequipement_id FROM activites_suivi_ouvrage_composants_equipement
  UNION ALL SELECT suiviouvrage_id, 'P', composanttypepointeau_id FROM activites_suivi_ouvrage_composants_point_eau
  UNION ALL SELECT recouvrement_id, 'E', composanttypeequipement_id FROM activites_recouvrement_composants_equipement
  UNION ALL SELECT recouvrement_id, 'P', composanttypepointeau_id FROM activites_recouvrement_composants_point_eau
  UNION ALL SELECT horsouvrage_id, 'E', composanttypeequipement_id FROM activites_hors_ouvrage_composants_equipement
  UNION ALL SELECT horsouvrage_id, 'P', composanttypepointeau_id FROM activites_hors_ouvrage_composants_point_eau""")
c.execute("""CREATE TEMP VIEW v_comp_orig AS SELECT planning_id act, 'E' k, composanttypeequipement_id comp FROM orig.plannings_composants_equipement
  UNION ALL SELECT planning_id, 'P', composanttypepointeau_id FROM orig.plannings_composants_point_eau""")
R['composants'] = {
 'orig': q("SELECT k, count(*) FROM v_comp_orig GROUP BY 1"),
 'manquants': q("SELECT o.act::text, o.k, o.comp::text, a.tbl FROM v_comp_orig o LEFT JOIN v_comp n USING (act, k, comp) LEFT JOIN v_act a ON a.id = o.act WHERE n.act IS NULL"),
 'en_trop': q("SELECT count(*) FROM v_comp n JOIN orig.plannings p ON p.id = n.act LEFT JOIN v_comp_orig o USING (act, k, comp) WHERE o.act IS NULL")[0][0],
}

# Tables liées : ligne complète identique (hors colonnes ajoutées), lien activite_id = planning_id
LIEES = [('planningdetails', ['planning_id']), ('bons_livraison', ['planning_id']), ('paiements_forfaitaires', ['planning_id']),
         ('planning_pieces', ['planning_id']), ('pointages_gps', ['planning_id']), ('indemnites', ['planning_id']),
         ('recuperations', ['planning_travail_id', 'planning_recup_id']), ('actions_correctives', ['planning_genere_id']),
         ('messaging_relances_reparations', ['reparation_id']), ('fiches_stock', []),
         ('core_intervention_widget_states', ['current_planning_id']), ('core_intervention_widget_reads', ['planning_id']),
         ('planningdetail_deplacements', []), ('historique_reparations', []), ('phases_activites', []),
         ('planning_fusion_fiche_poste_log', []), ('explications_paiements_forfaitaires', [])]
ACT_COL = {'planning_id': 'activite_id', 'planning_travail_id': 'activite_travail_id', 'planning_recup_id': 'activite_recup_id',
           'planning_genere_id': 'activite_generee_id', 'reparation_id': 'activite_id'}
L = []
for t, pcols in LIEES:
    ajout = [r[0] for r in q("""SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s
        AND column_name NOT IN (SELECT column_name FROM information_schema.columns WHERE table_schema='orig' AND table_name=%s)""", [t, t])]
    retire = [r[0] for r in q("""SELECT column_name FROM information_schema.columns WHERE table_schema='orig' AND table_name=%s
        AND column_name NOT IN (SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s)""", [t, t])]
    moins = ''.join(f" - '{x}'" for x in ajout)
    n_o = q(f"SELECT count(*) FROM orig.{t}")[0][0]
    n_p = q(f"SELECT count(*) FROM public.{t}")[0][0]
    manq = q(f"SELECT count(*) FROM orig.{t} o LEFT JOIN public.{t} n USING (id) WHERE n.id IS NULL")[0][0]
    diff = q(f"SELECT count(*) FROM orig.{t} o JOIN public.{t} n USING (id) WHERE (to_jsonb(n){moins}) <> to_jsonb(o)")[0][0]
    diff_ex = []
    if diff:
        rows = q(f"SELECT to_jsonb(o)::text, (to_jsonb(n){moins})::text FROM orig.{t} o JOIN public.{t} n USING (id) WHERE (to_jsonb(n){moins}) <> to_jsonb(o) LIMIT 3")
        for a_, b_ in rows:
            ja, jb = json.loads(a_), json.loads(b_)
            diff_ex.append({k: (ja.get(k), jb.get(k)) for k in set(ja) | set(jb) if ja.get(k) != jb.get(k)})
        cols_diff = defaultdict(int)
        for a_, b_ in q(f"SELECT to_jsonb(o)::text, (to_jsonb(n){moins})::text FROM orig.{t} o JOIN public.{t} n USING (id) WHERE (to_jsonb(n){moins}) <> to_jsonb(o)"):
            ja, jb = json.loads(a_), json.loads(b_)
            for k in set(ja) | set(jb):
                if ja.get(k) != jb.get(k):
                    cols_diff[k] += 1
        diff_ex.insert(0, dict(cols_diff))
    liens = []
    for pc in pcols:
        ac = ACT_COL.get(pc)
        tot = q(f"SELECT count(*) FROM orig.{t} WHERE {pc} IS NOT NULL")[0][0]
        if ac and ac in ajout:
            ko = q(f"SELECT count(*) FROM orig.{t} o JOIN public.{t} n USING (id) WHERE o.{pc} IS NOT NULL AND n.{ac} IS DISTINCT FROM o.{pc}")[0][0]
        else:
            ko = None
        hors_registre = q(f"SELECT count(*) FROM orig.{t} o WHERE o.{pc} IS NOT NULL AND NOT EXISTS (SELECT 1 FROM activite_registre r WHERE r.id = o.{pc})")[0][0]
        liens.append((pc, tot, ac if ac in ajout else None, ko, hors_registre))
    L.append((t, n_o, n_p, manq, diff, diff_ex, ajout, retire, liens))
R['liees'] = L
R['diamex'] = q("""SELECT 'origine', count(*), sum(montant), count("numeroDiameX"), count("numeroDiameXAvance"), md5(string_agg(id::text||':'||coalesce(montant::text,'')||':'||coalesce("numeroDiameX"::text,'')||':'||coalesce("BaseDiameX",''), '|' ORDER BY id)) FROM orig.planningdetails
   UNION ALL SELECT 'copie', count(*), sum(montant), count("numeroDiameX"), count("numeroDiameXAvance"), md5(string_agg(id::text||':'||coalesce(montant::text,'')||':'||coalesce("numeroDiameX"::text,'')||':'||coalesce("BaseDiameX",''), '|' ORDER BY id)) FROM public.planningdetails""")
R['pf_recouvrement'] = q("""SELECT count(*) FILTER (WHERE planning_id IS NOT NULL),
     count(*) FILTER (WHERE planning_id IS NOT NULL AND recouvrement_id IS NULL),
     count(*) FILTER (WHERE recouvrement_id = planning_id),
     count(*) FILTER (WHERE recouvrement_id IS DISTINCT FROM planning_id AND recouvrement_id IS NOT NULL
                        AND planning_id IN (SELECT id FROM reparations)),
     count(*) FILTER (WHERE recouvrement_id IS DISTINCT FROM planning_id AND recouvrement_id IS NOT NULL
                        AND planning_id NOT IN (SELECT id FROM reparations))
   FROM public.paiements_forfaitaires""")
R['reclassees'] = q("""SELECT count(*) FROM activites_recouvrement WHERE remarque LIKE '%%Reclassé en recouvrement%%'""")[0][0]
R['dedoublees'] = q("""SELECT count(*) FROM activites_recouvrement WHERE remarque LIKE '%%Recouvrement dédoublé de la réparation%%'""")[0][0]
R['pf'] = q("""SELECT 'origine', count(*), sum(montant), count("numeroDiameX") FROM orig.paiements_forfaitaires UNION ALL SELECT 'copie', count(*), sum(montant), count("numeroDiameX") FROM public.paiements_forfaitaires""")
R['recup_conge'] = q("""SELECT count(*), count(*) FILTER (WHERE a.recuperation_id = r.id) FROM orig.recuperations r LEFT JOIN activites_conge a ON a.id = r.planning_recup_id WHERE r.planning_recup_id IS NOT NULL""")
R['fs_bl'] = q("""SELECT count(*) FILTER (WHERE notes ~ 'BonLivraison ID:'), count(bon_livraison_id), count(*) FILTER (WHERE notes ~ 'BonLivraison ID:' AND bon_livraison_id IS NULL),
   count(*) FILTER (WHERE planning_detail_id IS NOT NULL AND planning_detail_id <> ''), count(*) FILTER (WHERE planning_detail_id IS NOT NULL AND planning_detail_id <> '' AND NOT EXISTS (SELECT 1 FROM planningdetails d WHERE d.id::text = fiches_stock.planning_detail_id)) FROM public.fiches_stock""")
R['fs_bl_coherent'] = q("""SELECT count(*) FROM public.fiches_stock f WHERE f.bon_livraison_id IS NOT NULL AND f.notes !~ ('BonLivraison ID:\s*' || f.bon_livraison_id::text)""")[0][0]
R['fusion_ids'] = q("""SELECT count(DISTINCT m[1]), count(DISTINCT m[1]) FILTER (WHERE EXISTS (SELECT 1 FROM activite_registre r WHERE r.id::text = m[1]))
   FROM orig.planning_fusion_fiche_poste_log l, regexp_matches(l.donnees::text, '([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})', 'g') m""")
R['fk_vers_plannings'] = q("""SELECT conrelid::regclass::text, a.attname, confdeltype FROM pg_constraint k JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = k.conkey[1]
   WHERE k.contype = 'f' AND k.confrelid = 'public.plannings'::regclass ORDER BY 1""")
print('JSONRES' + json.dumps(R, default=str, ensure_ascii=False))
