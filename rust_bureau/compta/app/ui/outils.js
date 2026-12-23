const $ = (id) => document.getElementById(id);
const appeler = (commande, donnees) => window.__TAURI_INTERNALS__.invoke(commande, donnees);
const nombre = (n) => Number(n).toLocaleString("fr-FR", { maximumFractionDigits: 2 });

/** Élément HTML ; les textes viennent d'Access et des noms de fichiers, donc jamais de innerHTML. */
const el = (nom, proprietes = {}, ...enfants) => remplir(Object.assign(document.createElement(nom), proprietes), ...enfants);

/** Remplace le contenu ; les parties sans objet (null) sont omises. */
function remplir(e, ...enfants) {
  if (enfants.length) e.replaceChildren(...enfants.filter((x) => x !== null));
  return e;
}

// --- onglets
function onglet() {
  const choix = location.hash === "#etat" ? "etat" : "scans";
  for (const nom of ["scans", "etat"]) {
    $("ecran-" + nom).hidden = nom !== choix;
    document.querySelector(`nav a[href="#${nom}"]`).toggleAttribute("aria-current", nom === choix);
  }
  if (choix === "etat") afficherEtat();
}
addEventListener("hashchange", onglet);

// --- état du moteur
async function afficherEtat() {
  const liste = $("etat");
  liste.replaceChildren(el("dt", { textContent: "Vérification…" }));
  const e = await appeler("etat");
  const ligne = (titre, bon, texte) => [el("dt", { textContent: titre }), el("dd", { textContent: texte, className: bon ? "bon" : "doute" })];
  liste.replaceChildren(
    ...ligne("Moteur DiameX", !e.obstacle, e.obstacle
      ? `Remplacé par un autre programme : ${e.obstacle}. Les pages continuent de marcher avec lui. Fermez-le et l'appli prendra le relais en quelques secondes.`
      : "En marche. L'ancien agent n'est plus nécessaire."),
    ...ligne("Pilote Access", e.pilote, e.pilote ? "Installé" : "Absent : installez « Microsoft Access Database Engine » 64 bits."),
    ...ligne("Session Hydria", !e.session, e.session || "Connectée"),
    ...ligne("Compta avant 2025", e.historique, e.historique ? e.dossier_historique : `Dossier absent : ${e.dossier_historique}`),
    ...ligne("Travail en cours", true, e.occupe ? "Oui" : "Aucun"),
    ...ligne("Version", true, `${e.version} (serveur ${e.serveur})`),
  );
}
$("actualiser").onclick = afficherEtat;

// --- rangement des scans
const CHAMPS = ["dossier", "base", "mois"];
let analyse = null;

const demande = () => ({ dossier: $("dossier").value.trim(), base: $("base").value, mois: $("mois").value, exclure: $("exclure").value });

function ajouterBase(chemin, libelle) {
  if (![...$("base").options].some((o) => o.value === chemin)) $("base").append(el("option", { value: chemin, textContent: libelle }));
}

async function chargerBases() {
  const derniere = localStorage.base;
  if (derniere) ajouterBase(derniere, derniere.split(/[\\/]/).pop());
  try {
    for (const b of await appeler("bases")) ajouterBase(b.path, b.nom);
    if (!$("base").options.length) erreur("Aucune base DiameX déclarée dans Hydria n'existe sur ce PC. Utilisez « Autre base… ».");
  } catch (e) {
    erreur(e);
  }
  if (derniere) $("base").value = derniere;
}

function erreur(texte) {
  $("erreur").textContent = texte ? String(texte) : "";
  $("erreur").hidden = !texte;
}

/** Bloque le formulaire pendant un travail ; rend la main même en cas d'erreur. */
async function occuper(texte, travail) {
  const boutons = [...document.querySelectorAll("#ecran-scans button, #ecran-scans input, #ecran-scans select")];
  boutons.forEach((b) => (b.disabled = true));
  $("attente").textContent = texte;
  erreur("");
  try {
    return await travail();
  } catch (e) {
    erreur(e);
  } finally {
    boutons.forEach((b) => (b.disabled = false));
    $("attente").textContent = "";
  }
}

function tableau(lignes, titreFichier) {
  const dossier = analyse.demande.dossier.replace(/[\\/]+$/, "");
  const corps = lignes.map((l) => {
    const fichier = titreFichier === "Scan"
      ? el("button", { type: "button", textContent: l.fichier, title: "Ouvrir le scan", onclick: () => appeler("ouvrir", { chemin: `${dossier}\\${l.fichier}` }).catch(erreur) })
      : l.fichier;
    return el("tr", {}, el("td", { textContent: l.rec }), el("td", { textContent: l.description }), el("td", { className: "droite", textContent: nombre(l.montant) }), titreFichier ? el("td", {}, fichier) : null);
  });
  const titres = el("tr", {}, el("th", { textContent: "Rec" }), el("th", { textContent: "Description" }), el("th", { textContent: "Montant", className: "droite" }), titreFichier ? el("th", { textContent: titreFichier }) : null);
  return el("div", { className: "defilement" }, el("table", {}, el("thead", {}, titres), el("tbody", {}, ...corps)));
}

function rubrique(titre, contenu, ouvert = false) {
  return el("details", { open: ouvert }, el("summary", { textContent: titre }), contenu);
}

const liste = (textes) => el("ul", {}, ...textes.map((t) => el("li", { textContent: t })));
const compte = (titre, n) => el("div", {}, el("dt", { textContent: titre }), el("dd", { textContent: nombre(n) }));

function afficherAnalyse(a) {
  const aFaire = a.a_rattacher.length || a.a_recopier.length || a.a_envoyer.length || a.serveur;
  const bloque = a.bloquants.length > 0;
  const lancer = el("button", { className: "fort", textContent: "Ranger les scans", onclick: ranger });
  remplir($("resultat"),
    el("dl", { className: "comptes" },
      compte("Scans reconnus", a.scans), compte("À rattacher", a.a_rattacher.length), compte("À recopier", a.a_recopier.length),
      compte("À envoyer au serveur", a.a_rattacher.length + a.a_envoyer.length), compte("Déjà liés", a.deja), compte("Sans justificatif", a.sans_justificatif.length)),
    bloque ? el("p", { className: "alerte", textContent: `Des scans différents sont déjà en place (Rec ${a.bloquants.join(", ")}). Vérifiez la base et le mois : le rangement est bloqué.` }) : null,
    el("div", { className: "boutons" },
      aFaire && !bloque ? lancer : null,
      el("span", { className: aFaire ? "doux" : "bon", id: "suite", textContent: aFaire ? (bloque ? "" : "Une copie de la base est faite avant toute modification.") : "Tout est déjà rangé, lié et envoyé." })),
    a.serveur ? el("p", { className: "doute", textContent: `Serveur non vérifié : ${a.serveur}` }) : null,
    a.problemes.length ? el("div", {}, el("h2", { className: "doute", textContent: "Fichiers à corriger" }), liste(a.problemes)) : null,
    a.identiques.length ? el("div", {}, el("h2", { className: "doute", textContent: "Même contenu sous plusieurs numéros : à rescanner" }), liste(a.identiques.map((g) => "Rec " + g.join(" et ")))) : null,
    a.sans_ligne.length ? el("p", { className: "doute", textContent: `Aucune écriture ce mois-ci pour le Rec ${a.sans_ligne.join(", ")}` }) : null,
    a.autre_lien.length ? rubrique(`Déjà liés à un autre fichier, laissés tels quels (${nombre(a.autre_lien.length)})`, tableau(a.autre_lien, "Lien actuel")) : null,
    a.a_rattacher.length ? rubrique(`À rattacher (${nombre(a.a_rattacher.length)})`, tableau(a.a_rattacher, "Scan"), true) : null,
    a.a_recopier.length ? rubrique(`Liés dans DiameX mais absents du dossier, à recopier (${nombre(a.a_recopier.length)})`, tableau(a.a_recopier, "Scan")) : null,
    a.a_envoyer.length ? rubrique(`Liés dans DiameX mais absents du serveur, à envoyer (${nombre(a.a_envoyer.length)})`, tableau(a.a_envoyer, "Scan")) : null,
    a.sans_justificatif.length ? rubrique(`Écritures sans justificatif (${nombre(a.sans_justificatif.length)})`, tableau(a.sans_justificatif)) : null,
  );
  $("resultat").hidden = false;
}

const ETAPES = { sauvegarde: "Sauvegarde de la base…", copie: "Copie des scans…", liens: "Écriture des liens dans DiameX…", envoi: "Envoi au serveur…" };

async function ranger() {
  const barre = el("progress");
  const texte = el("span", { className: "doux", textContent: "Préparation…" });
  $("suite").replaceChildren(barre, " ", texte);
  const suivi = setInterval(async () => {
    const a = await appeler("avancement");
    if (!a) return;
    if (ETAPES[a.etape]) texte.textContent = ETAPES[a.etape];
    if (a.etape === "scan_upload_progress") {
      barre.max = a.details.total_to_upload;
      barre.value = a.details.uploaded_so_far;
      texte.textContent = `Envoi au serveur : ${nombre(a.details.uploaded_so_far)} sur ${nombre(a.details.total_to_upload)}`;
    }
  }, 400);
  const bilan = await occuper("", () => appeler("ranger", { demande: analyse.demande }));
  clearInterval(suivi);
  if (!bilan) {
    $("suite").textContent = "";
    return;
  }
  const complet = !bilan.restent_a_envoyer.length && !bilan.erreurs.length;
  remplir($("resultat"),
    el("h2", { className: complet ? "bon" : "doute", textContent: complet ? "Terminé" : "Rangé, mais l'envoi au serveur est incomplet" }),
    el("dl", { className: "comptes" }, compte("Fichiers copiés", bilan.copies), compte("Liens écrits", bilan.liens), compte("Envoyés au serveur", bilan.envoyes)),
    bilan.restent_a_envoyer.length ? el("p", { className: "doute", textContent: `Restent à envoyer : Rec ${bilan.restent_a_envoyer.join(", ")}. Relancez la vérification pour recommencer.` }) : null,
    bilan.erreurs.length ? liste(bilan.erreurs) : null,
    bilan.sauvegarde ? el("p", { className: "doux", textContent: `Copie de la base avant modification : ${bilan.sauvegarde}` }) : null,
  );
}

$("demande").onsubmit = async (evenement) => {
  evenement.preventDefault();
  for (const c of CHAMPS) localStorage[c] = $(c).value;
  $("resultat").hidden = true;
  const d = demande();
  const a = await occuper("Lecture des scans, de DiameX et du serveur…", () => appeler("analyser", { demande: d }));
  if (!a) return;
  analyse = { demande: d };
  afficherAnalyse(a);
};
$("demande").oninput = () => ($("resultat").hidden = true);

$("choisir-dossier").onclick = async () => {
  const chemin = await appeler("choisir", { base: false, depart: $("dossier").value });
  if (chemin) $("dossier").value = chemin;
};
$("choisir-base").onclick = async () => {
  const chemin = await appeler("choisir", { base: true, depart: $("base").value.replace(/[\\/][^\\/]*$/, "") });
  if (!chemin) return;
  ajouterBase(chemin, chemin.split(/[\\/]/).pop());
  $("base").value = chemin;
};

const aujourdhui = new Date();
$("dossier").value = localStorage.dossier || "";
$("mois").value = localStorage.mois || `${aujourdhui.getFullYear()}-${String(aujourdhui.getMonth() + 1).padStart(2, "0")}`;
chargerBases();
onglet();
