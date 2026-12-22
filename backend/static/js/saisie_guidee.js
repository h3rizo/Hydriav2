/*
 * Phase C - formulaire de saisie guidee.
 * Se greffe sur templates/accounting/saisie_workflow.html.
 * Quand le compte cat selectionne a une RegleSaisieCompte, affiche un mini-form
 * (champs pilotes par la config) et compose automatiquement :
 *   #description, #fournisseur, #detail, #activ, #fin  + verrouille In/Out selon le sens.
 * Lit la globale COMPTES de la page (identifiant nu, comme prefill_saisie.js).
 * Endpoints : /comptabilite/regles-saisie/api/{pour-compte,composer,autocomplete}/
 *             (fallback /regles-saisie/api/... pour le sous-domaine compta)
 */
(function () {
  "use strict";

  var API = ["/comptabilite/regles-saisie/api/", "/regles-saisie/api/"];

  function CX() { return (typeof COMPTES !== "undefined" && Array.isArray(COMPTES)) ? COMPTES : []; }
  function el(id) { return document.getElementById(id); }
  function csrf() { var e = document.querySelector("[name=csrfmiddlewaretoken]"); return e ? e.value : ""; }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function api(path, init, i) {
    i = i || 0;
    return fetch(API[i] + path, init).then(function (r) {
      if (r.status === 404 && i + 1 < API.length) return api(path, init, i + 1);
      return r.json();
    });
  }

  var host = null;
  var state = { code: "", regle: null, valeurs: {}, labelToId: {}, timer: null, vehicules: {} };

  function compteCode() {
    var id = (el("compte_id") || {}).value || "";
    var c = CX().find(function (x) { return x.id === id; });
    return c ? (c.compte || "") : "";
  }

  function journalCode() {
    var id = (el("journal_id") || {}).value || "";
    var rows = (typeof JOURNAUX !== "undefined" && Array.isArray(JOURNAUX)) ? JOURNAUX : [];
    var j = rows.find(function (x) { return x.id === id; });
    return j ? (j.code || "") : "";
  }

  function estCodePERS(code) {
    return String(code || "").trim().toUpperCase().indexOf("00PERS") === 0;
  }

  function persEstObligatoire() {
    return estCodePERS(compteCode()) || estCodePERS(journalCode());
  }

  function updatePersRequirement() {
    var pers = el("pers");
    if (!pers) return;
    var required = persEstObligatoire();
    pers.required = required;
    // PERS n'a de sens que si le journal ou le compte est 00PERS : sinon champ bloque et vide
    if (!required && pers.value) {
      pers.value = "";
      pers.dispatchEvent(new Event("input", { bubbles: true }));
    }
    pers.disabled = !required;
    pers.title = required ? "" : "Réservé au journal ou au compte 00PERS";
    if (!required) pers.placeholder = "Journal ou compte 00PERS seulement";
    else if (pers.placeholder === "Journal ou compte 00PERS seulement") pers.placeholder = "";
    var incomplet = required && !pers.value.trim();
    pers.classList.toggle("input-error", incomplet);
    pers.classList.toggle("border-red-500", incomplet);
    var label = pers.parentElement ? pers.parentElement.querySelector("label") : null;
    if (!label && pers.closest(".form-control")) {
      label = pers.closest(".form-control").querySelector(".label-text");
    }
    if (label) {
      if (!label.dataset.sgTexteInitial) label.dataset.sgTexteInitial = label.textContent;
      label.textContent = label.dataset.sgTexteInitial + (required ? " *" : "");
      label.classList.toggle("text-error", required);
      label.classList.toggle("text-red-600", required);
    }
  }

  function setVal(id, v) {
    var e = el(id);
    if (!e || v == null || v === "") return;
    e.value = v;
    e.dispatchEvent(new Event("input", { bubbles: true }));
    e.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function lockMontants(sens) {
    var inp = el("montant_in"), out = el("montant_out");
    if (!inp || !out) return;
    [inp, out].forEach(function (e) { e.disabled = false; e.classList.remove("input-disabled"); });
    if (sens === "in") { out.value = ""; out.disabled = true; out.classList.add("input-disabled"); }
    else if (sens === "out") { inp.value = ""; inp.disabled = true; inp.classList.add("input-disabled"); }
  }
  var SENS_SANS_REGLE = { "621102": "out" };
  function unlockMontants() {
    [el("montant_in"), el("montant_out")].forEach(function (e) {
      if (e) { e.disabled = false; e.classList.remove("input-disabled"); }
    });
  }

  // Le sens par defaut de la regle peut etre surcharge par un champ (ex: select
  // "Avance / Remboursement" avec sortie:"sens" sur le compte 00PERS) : le badge
  // et le verrouillage In/Out doivent donc suivre le sens COMPOSE, pas seulement
  // le sens statique de la regle.
  function updateSensBadge(sens) {
    var b = el("sg-sens-badge");
    if (!b) return;
    b.className = "badge badge-sm " + (sens === "in" ? "badge-success" : "badge-error");
    b.textContent = sens === "in" ? "Recette (In)" : "Depense (Out)";
  }

  // ---- visibilite conditionnelle (visible_si: "cible==ouvrage", "!prestation", ...) ----
  function condOk(expr) {
    if (!expr) return true;
    expr = String(expr).trim();
    var neg = expr.charAt(0) === "!";
    if (neg) expr = expr.slice(1).trim();
    var res;
    if (expr.indexOf("==") >= 0) {
      var a = expr.split("==");
      res = String(state.valeurs[a[0].trim()] || "") === a[1].trim();
    } else if (expr.indexOf("!=") >= 0) {
      var b = expr.split("!=");
      res = String(state.valeurs[b[0].trim()] || "") !== b[1].trim();
    } else {
      res = !!state.valeurs[expr];
    }
    return neg ? !res : res;
  }

  function applyVisibility() {
    var champs = (state.regle && state.regle.config && state.regle.config.champs) || [];
    champs.forEach(function (ch) {
      var wrap = el("sgw-" + ch.code);
      if (wrap) wrap.hidden = !condOk(ch.visible_si);
    });
    synchroInterrupteurs();   // une valeur posee par le code (articles, memoire) se voit aussi
  }

  // ---- rendu d'un champ ----
  var AC = { fournisseur_ac: "fournisseur", ouvrage_ac: "ouvrage", employe_ac: "employe", vehicule_ac: "vehicule" };

  function champHtml(ch) {
    if (ch.type === "prestation") return "";   // rendue au-dessus du detail des articles (prestationHtml)
    if (ch.type === "fixe") return "";                                  // valeur constante -> pas d'UI
    var label = esc(ch.label || ch.code) + (ch.obligatoire ? ' <span class="text-error">*</span>' : "")
      + (ch.liste_fermee ? ' <span class="opacity-60">(liste du compte)</span>' : "");
    var inner;
    if (AC[ch.type]) {
      inner = '<input id="sg-' + ch.code + '" list="sgdl-' + ch.code + '" class="input input-bordered input-sm w-full" autocomplete="off" placeholder="Rechercher...">'
        + '<datalist id="sgdl-' + ch.code + '"></datalist>';
    } else if (ch.type === "texte" && ch.suggestions) {
      inner = '<input id="sg-' + ch.code + '" list="sgdl-' + ch.code + '" type="text" class="input input-bordered input-sm w-full" autocomplete="off" placeholder="Choisir ou saisir un libelle">'
        + '<datalist id="sgdl-' + ch.code + '"></datalist>';
    } else if (ch.type === "select" && estInterrupteur(ch)) {
      // « Depense pour » a 2 ou 3 choix : boutons a bascule (le select cache porte la valeur)
      inner = '<select id="sg-' + ch.code + '" hidden tabindex="-1" aria-hidden="true">'
        + '<option value=""></option>'
        + (ch.options || []).map(function (o) { return '<option value="' + esc(o.val) + '">' + esc(o.val) + "</option>"; }).join("")
        + "</select>"
        + '<div class="sg-switch" role="radiogroup" aria-label="' + esc(ch.label || ch.code) + '">'
        + (ch.options || []).map(function (o) {
            return '<button type="button" role="radio" aria-checked="false" class="sg-switch-btn" data-champ="'
              + esc(ch.code) + '" data-val="' + esc(o.val) + '">' + esc(libelleChoix(o.val)) + "</button>";
          }).join("")
        + "</div>";
    } else if (ch.type === "select") {
      inner = '<select id="sg-' + ch.code + '" class="select select-bordered select-sm w-full">'
        + '<option value="">--</option>'
        + (ch.options || []).map(function (o) { return '<option value="' + esc(o.val) + '">' + esc(o.val) + "</option>"; }).join("")
        + "</select>";
    } else if (ch.type === "nombre") {
      inner = '<input id="sg-' + ch.code + '" type="number" step="any" class="input input-bordered input-sm w-full">';
    } else if (ch.type === "prestation") {
      inner = '<label class="cursor-pointer flex items-center gap-2"><input id="sg-' + ch.code + '" type="checkbox" class="checkbox checkbox-sm"> <span class="text-xs">oui</span></label>';
    } else if (ch.type === "mois_annee" || ch.type === "date_jour1") {
      inner = '<input id="sg-' + ch.code + '" type="month" class="input input-bordered input-sm w-full">';
    } else if (ch.type === "annee") {
      inner = '<input id="sg-' + ch.code + '" type="number" min="2000" max="2100" class="input input-bordered input-sm w-full" placeholder="2026">';
    } else {
      inner = '<input id="sg-' + ch.code + '" type="text" class="input input-bordered input-sm w-full">';
    }
    return '<div id="sgw-' + ch.code + '" class="form-control"><label class="label py-0"><span class="label-text text-xs">'
      + label + "</span></label>" + inner + "</div>";
  }

  // ---- interrupteur (Depense pour : ouvrage / magasin / vehicule...) ----
  var LIBELLES_CHOIX = { ouvrage: "Ouvrage", magasin: "Magasin", vehicule: "Véhicule", employe: "Employé" };
  function libelleChoix(v) { return LIBELLES_CHOIX[v] || (String(v).charAt(0).toUpperCase() + String(v).slice(1)); }
  function estInterrupteur(ch) {
    var n = (ch.options || []).length;
    return ch.code === "cible" && n >= 2 && n <= 3;
  }
  function synchroInterrupteurs() {
    document.querySelectorAll(".sg-switch-btn").forEach(function (b) {
      var sel = el("sg-" + b.getAttribute("data-champ"));
      var actif = !!sel && sel.value === b.getAttribute("data-val");
      b.classList.toggle("sg-on", actif);
      b.setAttribute("aria-checked", actif ? "true" : "false");
    });
  }
  function brancherInterrupteurs(champs) {
    document.querySelectorAll(".sg-switch-btn").forEach(function (b) {
      b.addEventListener("click", function () {
        var code = b.getAttribute("data-champ");
        var sel = el("sg-" + code);
        if (!sel) return;
        var ch = champs.find(function (c) { return c.code === code; }) || {};
        var val = b.getAttribute("data-val");
        // facultatif : un second clic sur le choix actif le retire
        sel.value = (sel.value === val && !ch.obligatoire) ? "" : val;
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        synchroInterrupteurs();
      });
    });
    if (!el("sg-switch-style")) {
      var st = document.createElement("style");
      st.id = "sg-switch-style";
      st.textContent =
        ".sg-switch{display:inline-flex;flex-wrap:wrap;gap:0;border:1px solid rgba(100,116,139,.55);border-radius:.6rem;overflow:hidden}" +
        ".sg-switch-btn{padding:.4rem 1rem;font-size:.85rem;font-weight:600;background:transparent;color:inherit;border:0;cursor:pointer;min-width:6.5rem}" +
        ".sg-switch-btn+.sg-switch-btn{border-left:1px solid rgba(100,116,139,.55)}" +
        ".sg-switch-btn:hover{background:rgba(100,116,139,.15)}" +
        ".sg-switch-btn:focus-visible{outline:2px solid #0e7490;outline-offset:-2px}" +
        ".sg-switch-btn.sg-on{background:#0e7490;color:#fff}";
      document.head.appendChild(st);
    }
    synchroInterrupteurs();
  }

  function readChamp(ch) {
    var e = el("sg-" + ch.code);
    if (!e) return "";
    if (ch.type === "prestation") return e.checked;
    if (ch.type === "mois_annee" || ch.type === "date_jour1") return e.value ? e.value.replace("-", " ") : "";  // 2026-09 -> "2026 09"
    if (AC[ch.type]) {
      var id = state.labelToId[ch.code + "::" + e.value];
      return id || "";
    }
    return e.value;
  }

  function wireChamp(ch) {
    var e = el("sg-" + ch.code);
    if (!e) return;
    function onChange() {
      state.valeurs[ch.code] = readChamp(ch);
      if (ch.type === "prestation") majArticlesPrestation();
      applyVisibility();
      if (ch.code !== "reste") proposerResteVehicule();
      schedule();
    }
    e.addEventListener("input", onChange);
    e.addEventListener("change", onChange);   // <input month>, <select>, checkbox
    if (AC[ch.type]) {
      e.addEventListener("input", function () { acSearch(ch, e.value); });
      acSearch(ch, "");
    }
    if (ch.type === "texte" && ch.suggestions) {
      var t = null;
      e.addEventListener("input", function () {
        if (t) clearTimeout(t);
        t = setTimeout(function () { libSearch(ch, e.value); }, 200);
      });
      libSearch(ch, "");
    }
    if (ch.type === "fournisseur_ac") {
      e.addEventListener("change", refreshIdentite);
      e.addEventListener("input", refreshIdentite);
    }
    if (ch.type === "ouvrage_ac") {
      e.addEventListener("change", function () {
        var id = readChamp(ch);
        if (id) memoriserOuvrage(id, e.value);
      });
    }
  }

  // ---- libelles deja utilises sur le compte (datalist, saisie libre possible) ----
  function libSearch(ch, q) {
    var code = state.code;
    api("libelles/?compte=" + encodeURIComponent(code) + "&q=" + encodeURIComponent(q || ""),
        { credentials: "same-origin" })
      .then(function (d) {
        var dl = el("sgdl-" + ch.code);
        if (code !== state.code || !dl || !d || !d.items) return;
        dl.innerHTML = "";
        d.items.forEach(function (it) {
          var o = document.createElement("option");
          o.value = it.val;
          if (it.recommande) o.label = "recommande";
          else if (it.n) o.label = it.n.toLocaleString("fr-FR") + " fois";
          dl.appendChild(o);
        });
      })
      .catch(function () {});
  }

  // ---- libelle propose d'apres le detail des articles (achats 218/601/602/605) ----
  // 1 article  : libelle = article, unite et prix de l'article ;
  // 2 articles : "A et B", unite Fft, prix = total ;
  // 3 et plus  : "Materiaux (ou Fournitures) dont <article le plus cher>", Fft, total.
  // Destination commune (ouvrage, employe, vehicule ou magasin) reportee dans la cible.
  // Une valeur n'est posee que si le champ est vide ou contient la proposition precedente.
  var artAuto = {};
  var artTimer = null;

  function groupeArticles(code) {
    return /^60[25]/.test(code || "") ? "Fournitures" : "Matériaux";
  }
  function minusculeInitiale(s) { s = String(s || ""); return s.charAt(0).toLowerCase() + s.slice(1); }
  function nombreBrut(n) { return n ? String(Math.round(n * 100) / 100) : ""; }

  function propositionArticles(arts, code) {
    var total = arts.reduce(function (s, a) { return s + (a.total || 0); }, 0);
    var p = {};
    if (arts.length === 1) {
      p.libelle = arts[0].nom;
      p.unite = arts[0].unite || "U";
      p.pu = nombreBrut(arts[0].prix_unitaire);
    } else if (arts.length === 2) {
      p.libelle = arts[0].nom + " et " + minusculeInitiale(arts[1].nom);
      p.unite = "Fft";
      p.pu = nombreBrut(total);
    } else {
      var plusCher = arts.slice().sort(function (a, b) { return (b.total || 0) - (a.total || 0); })[0];
      p.libelle = groupeArticles(code) + " dont " + minusculeInitiale(plusCher.nom);
      p.unite = "Fft";
      p.pu = nombreBrut(total);
    }
    p.total = total;
    var types = arts.map(function (a) { return a.destination_type + "|" + (a.destination_id || ""); });
    var commun = types.every(function (t) { return t === types[0]; });
    if (commun) {
      p.cible = arts[0].destination_type;
      if (arts[0].destination_id) p.dest = { id: arts[0].destination_id, label: arts[0].destination_label };
    }
    return p;
  }

  function poserValeur(code, valeur) {
    var e = el("sg-" + code);
    if (!e || valeur == null || valeur === "") return false;
    var actuel = e.value;
    if (actuel && actuel !== artAuto[code]) return false;   // choix manuel : on garde
    if (e.tagName === "SELECT" && !Array.from(e.options).some(function (o) { return o.value === valeur; })) {
      var o = document.createElement("option");
      o.value = valeur; o.textContent = valeur;
      e.appendChild(o);
    }
    e.value = valeur;
    artAuto[code] = valeur;
    return true;
  }

  function proposerDepuisArticles() {
    if (!state.regle || typeof window.getSaisieArticlesDetail !== "function") return;
    var arts = window.getSaisieArticlesDetail();
    var hint = el("sg-art-hint");
    if (!arts.length) { if (hint) hint.hidden = true; return; }
    var champs = (state.regle.config && state.regle.config.champs) || [];
    var parCode = {};
    champs.forEach(function (c) { parCode[c.code] = c; });
    var p = propositionArticles(arts, state.code);
    var modif = false;
    if (parCode.libelle && parCode.libelle.type === "texte") modif = poserValeur("libelle", p.libelle) || modif;
    if (parCode.unite && parCode.unite.type !== "fixe") modif = poserValeur("unite", p.unite) || modif;
    if (parCode.pu) modif = poserValeur("pu", p.pu) || modif;
    var cible = parCode.cible;
    if (cible && p.cible && (cible.options || []).some(function (o) { return o.val === p.cible; })) {
      modif = poserValeur("cible", p.cible) || modif;
      var acCode = { ouvrage: "ouvrage", employe: "employe", vehicule: "vehicule" }[p.cible];
      if (acCode && parCode[acCode] && p.dest) {
        state.labelToId[acCode + "::" + p.dest.label] = p.dest.id;
        modif = poserValeur(acCode, p.dest.label) || modif;
      }
      if (p.cible === "magasin" && parCode.magasin) {
        var bid = (el("base_id") || {}).value || "";
        var bases = (typeof BASES !== "undefined" && Array.isArray(BASES)) ? BASES : [];
        var b = bases.find(function (x) { return x.id === bid; });
        if (b) modif = poserValeur("magasin", "Magasin " + (b.nom_base || b.nom || "")) || modif;
      }
    }
    // montant Out = total des articles, s'il est vide ou deja propose
    var mo = el("montant_out");
    if (mo && p.total && !mo.disabled && (!mo.value || mo.value === artAuto.montant_out)) {
      mo.value = nombreBrut(p.total);
      artAuto.montant_out = mo.value;
      mo.dispatchEvent(new Event("input", { bubbles: true }));
    }
    if (hint) hint.hidden = false;
    if (modif) {
      champs.forEach(function (c) { if (el("sg-" + c.code)) state.valeurs[c.code] = readChamp(c); });
      applyVisibility();
      schedule();
    }
  }

  // ---- ouvrage de destination d'apres l'adresse du fournisseur ----
  // adresse = nom exact d'un ouvrage (abonnes, agents) : proposee comme les articles,
  // sans jamais ecraser un choix fait a la main
  function proposerOuvrageAdresse(f) {
    var o = f && f.ouvrage_adresse;
    if (!o || !state.regle) return;
    var champs = (state.regle.config && state.regle.config.champs) || [];
    var chOuv = champs.find(function (c) { return c.type === "ouvrage_ac"; });
    if (!chOuv || !el("sg-" + chOuv.code)) return;
    var cible = champs.find(function (c) { return c.code === "cible"; });
    var modif = false;
    if (cible) {
      if (!(cible.options || []).some(function (x) { return x.val === "ouvrage"; })) return;
      modif = poserValeur("cible", "ouvrage") || modif;
      if ((el("sg-cible") || {}).value !== "ouvrage") return;   // magasin/vehicule choisi a la main
    }
    state.labelToId[chOuv.code + "::" + o.nom] = o.id;
    var eOuv = el("sg-" + chOuv.code);
    // adresse = nom de commune : ne remplit qu'un champ vide (pas la memoire du dernier ouvrage)
    if (!(o.faible && eOuv.value)) modif = poserValeur(chOuv.code, o.nom) || modif;
    var wrap = el("sgw-" + chOuv.code), hint = el("sg-ouv-adresse-hint");
    if (wrap && eOuv.value === o.nom) {
      if (!hint) {
        hint = document.createElement("div");
        hint.id = "sg-ouv-adresse-hint";
        hint.className = "text-xs opacity-70 mt-1";
        wrap.appendChild(hint);
      }
      hint.textContent = "Proposé d'après l'adresse du fournisseur";
    } else if (hint) hint.remove();
    if (modif) {
      champs.forEach(function (c) { if (el("sg-" + c.code)) state.valeurs[c.code] = readChamp(c); });
      applyVisibility();
      schedule();
    }
  }

  // ---- reste du libelle pour un vehicule ----
  // carburant 606100/606107 : "Ar x <litres> pour moto|voiture <immat>" (litres = montant / PU)
  // entretien (602400, 615100...) : "Ar pour moto|voiture <immat>"
  // Proposition modifiable : jamais d'ecrasement d'un reste tape a la main.
  function litres(montant, pu) {
    var m = parseFloat(String(montant || "").replace(/\s/g, "").replace(",", "."));
    var p = parseFloat(String(pu || "").replace(/\s/g, "").replace(",", "."));
    if (!(m > 0) || !(p > 0)) return "";
    return String(Math.round((m / p) * 100) / 100).replace(".", ",");
  }

  function resteVehicule(code, veh, montant, pu) {
    var genre = veh.type === "voiture" ? "voiture" : (veh.type === "moto" ? "moto" : "");
    var cible = ((genre ? genre + " " : "") + (veh.immat || "")).trim();
    if (!cible) return "";
    if (code === "606100" || code === "606107") {
      var q = litres(montant, pu);
      return "Ar" + (q ? " x " + q : "") + " pour " + cible;
    }
    return "Ar pour " + cible;
  }

  function proposerResteVehicule() {
    var champs = (state.regle && state.regle.config && state.regle.config.champs) || [];
    var aVeh = champs.some(function (c) { return c.code === "vehicule"; });
    var aReste = champs.some(function (c) { return c.code === "reste"; });
    if (!aVeh || !aReste) return;
    if (champs.some(function (c) { return c.code === "cible"; }) && state.valeurs.cible !== "vehicule") return;
    var veh = state.vehicules[state.valeurs.vehicule];
    if (!veh) return;
    var mo = el("montant_out");
    var pu = (el("sg-pu") || {}).value;
    var texte = resteVehicule(state.code, veh, mo ? mo.value : "", pu);
    if (texte && poserValeur("reste", texte)) state.valeurs.reste = texte;
  }

  function planifierArticles() {
    if (artTimer) clearTimeout(artTimer);
    artTimer = setTimeout(proposerDepuisArticles, 300);
  }

  // ---- Memoire du dernier Journal (par base) et du dernier Compte cat ----
  var MEMO_CLE = "hydria.saisie.dernier." + (window.SAISIE_USER_ID || "anonyme");
  function memoLire() {
    try { return JSON.parse(window.localStorage.getItem(MEMO_CLE) || "{}") || {}; }
    catch (e) { return {}; }
  }
  function memoEcrire(maj) {
    try {
      var m = memoLire();
      Object.keys(maj).forEach(function (k) { m[k] = maj[k]; });
      window.localStorage.setItem(MEMO_CLE, JSON.stringify(m));
    } catch (e) { /* stockage indisponible : pas de memoire */ }
  }
  function memoriserJournal() {
    var bid = (el("base_id") || {}).value || "", jid = (el("journal_id") || {}).value || "";
    if (!bid || !jid) return;
    var journaux = memoLire().journaux || {};
    journaux[bid] = jid;
    memoEcrire({ journaux: journaux });
  }
  function memoriserCompte() {
    var cid = (el("compte_id") || {}).value || "";
    if (cid) memoEcrire({ compte_id: cid });
  }
  // dernier ouvrage choisi (saisie guidee ou indemnites 621102), propose par defaut
  function memoriserOuvrage(id, nom) {
    if (id && nom) memoEcrire({ ouvrage: { id: id, nom: nom } });
  }
  function dernierOuvrage() {
    var o = memoLire().ouvrage;
    return (o && o.id && o.nom) ? o : null;
  }
  function restaurerOuvrageGuide() {
    var ch = ((state.regle && state.regle.config && state.regle.config.champs) || [])
      .find(function (c) { return c.type === "ouvrage_ac"; });
    var o = dernierOuvrage();
    var e = ch && el("sg-" + ch.code);
    if (!e || !o || e.value) return;
    state.labelToId[ch.code + "::" + o.nom] = o.id;
    e.value = o.nom;
    state.valeurs[ch.code] = o.id;
    artAuto[ch.code] = o.nom;   // le detail des articles peut proposer un autre ouvrage
  }
  function restaurerOuvrageIndemnite() {
    var search = el("indemnite_ouvrage_search"), o = dernierOuvrage();
    if (!search || !o || search.value) return;
    var liste = (typeof OUVRAGES !== "undefined" && Array.isArray(OUVRAGES)) ? OUVRAGES : [];
    var ouv = liste.find(function (x) { return x.id === o.id; });
    if (!ouv) return;
    search.value = ouv.nom;
    search.dispatchEvent(new Event("change", { bubbles: true }));
  }
  function suivreOuvrageIndemnite() {
    var search = el("indemnite_ouvrage_search");
    if (!search) return;
    var lire = function () {
      setTimeout(function () {
        var id = (el("indemnite_ouvrage_id") || {}).value || "";
        var liste = (typeof OUVRAGES !== "undefined" && Array.isArray(OUVRAGES)) ? OUVRAGES : [];
        var ouv = liste.find(function (x) { return x.id === id; });
        if (ouv) memoriserOuvrage(ouv.id, ouv.nom);
      }, 500);
    };
    search.addEventListener("change", lire);
    search.addEventListener("input", lire);
  }

  // dernier PERS saisi, propose quand le journal (ou le compte) est 00PERS
  function memoriserPers() {
    var pers = el("pers");
    if (pers && persEstObligatoire() && pers.value.trim()) memoEcrire({ pers: pers.value.trim() });
  }
  function restaurerPers() {
    var pers = el("pers"), v = memoLire().pers;
    if (!pers || !v || pers.value.trim() || !persEstObligatoire()) return;
    pers.value = v;
    pers.dispatchEvent(new Event("input", { bubbles: true }));
  }

  function restaurerJournal() {
    var sel = el("journal_id"), bid = (el("base_id") || {}).value || "";
    if (!sel || !bid || sel.value) return;
    var jid = (memoLire().journaux || {})[bid];
    if (jid && Array.from(sel.options).some(function (o) { return o.value === jid; })) {
      sel.value = jid;
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }
  function restaurerCompte() {
    var hidden = el("compte_id");
    if (!hidden || hidden.value) return;
    var cid = memoLire().compte_id;
    if (cid && CX().some(function (c) { return c.id === cid; })) {
      hidden.value = cid;
      hidden.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }

  // ---- Activite par defaut selon la base (EHAVAVSKJ / EHAFNVSKJ / EHATANSKJ) ----
  var activAuto = "";
  function activParDefaut() {
    var sel = el("activ");
    if (!sel || sel.tagName !== "SELECT") return;
    var bid = (el("base_id") || {}).value || "";
    var bases = (typeof BASES !== "undefined" && Array.isArray(BASES)) ? BASES : [];
    var b = bases.find(function (x) { return x.id === bid; });
    var defaut = b ? (b.activ_defaut || "") : "";
    // ne remplace pas un choix manuel
    if (!sel.value || sel.value === activAuto) {
      sel.value = defaut;
      activAuto = defaut;
      sel.dispatchEvent(new Event("input", { bubbles: true }));
    }
  }

  // ---- Fin proposee d'apres la compta (compte + journal, ecritures recentes) ----
  var fin = { timer: null, auto: "", cle: "" };

  function finHint() {
    var sel = el("fin");
    if (!sel) return null;
    var h = el("sg-fin-hint");
    if (!h) {
      h = document.createElement("div");
      h.id = "sg-fin-hint";
      h.className = "mt-1 text-xs text-slate-500";
      sel.parentNode.insertBefore(h, sel.nextSibling);
    }
    return h;
  }

  // valeur proposee absente de la liste (casse, espaces, valeur recente) : on l'y retrouve
  // ou on l'ajoute, sinon le select reste vide alors que la proposition s'affiche
  function optionFin(sel, valeur) {
    var v = String(valeur || "").trim();
    var opts = Array.from(sel.options);
    var exact = opts.find(function (o) { return o.value === v; });
    if (exact) return exact.value;
    var proche = opts.find(function (o) { return o.value.trim().toLowerCase() === v.toLowerCase(); });
    if (proche) return proche.value;
    var o = document.createElement("option");
    o.value = v; o.textContent = v;
    sel.appendChild(o);
    return v;
  }

  // apres « Valider » le formulaire est vide : reproposer la Fin pour la ligne suivante
  function reproposerFin() {
    fin.cle = "";
    fin.auto = "";
    proposerFin();
  }

  function proposerFin() {
    if (fin.timer) clearTimeout(fin.timer);
    fin.timer = setTimeout(function () {
      var sel = el("fin");
      if (!sel) return;
      var code = compteCode();
      var jid = (el("journal_id") || {}).value || "";
      var bid = (el("base_id") || {}).value || "";
      var cle = [code, jid, bid].join("|");
      if (cle === fin.cle) return;
      fin.cle = cle;
      if (!code) { var h0 = el("sg-fin-hint"); if (h0) h0.textContent = ""; return; }
      api("fin/?compte=" + encodeURIComponent(code) + "&journal_id=" + encodeURIComponent(jid)
          + "&base_id=" + encodeURIComponent(bid), { credentials: "same-origin" })
        .then(function (d) {
          if (fin.cle !== cle) return;
          var h = finHint();
          var s = d && d.suggestion;
          if (!s) {
            if (h) h.textContent = "Pas d'historique Fin pour ce compte.";
            if (sel.value && sel.value === fin.auto) { setVal("fin", ""); sel.value = ""; }
            fin.auto = "";
            return;
          }
          // ne jamais ecraser un choix manuel
          if (!sel.value || sel.value === fin.auto) {
            var valeur = optionFin(sel, s.valeur);
            sel.value = valeur;
            sel.dispatchEvent(new Event("change", { bubbles: true }));
            fin.auto = valeur;
          }
          if (h) {
            h.textContent = "Proposé d'après la compta : " + s.valeur + " (" + s.part + " % de "
              + s.total.toLocaleString("fr-FR") + " écritures, " + s.niveau + ")";
          }
        })
        .catch(function () {});
    }, 250);
  }

  // ---- theme de la page (sombre / clair) ----
  function pageSombre() {
    var h = document.documentElement;
    var theme = (h.getAttribute("data-theme") || "").toLowerCase();
    if (h.classList.contains("dark") || theme.indexOf("dark") >= 0) return true;
    // repli : luminance du fond de la page
    var m = (getComputedStyle(document.body).backgroundColor || "").match(/\d+(\.\d+)?/g);
    if (!m || m.length < 3 || (m.length > 3 && +m[3] === 0)) return false;
    return (0.299 * m[0] + 0.587 * m[1] + 0.114 * m[2]) < 110;
  }
  function suivreTheme() {
    var appliquer = function () {
      var sombre = pageSombre();
      [el("sg-identite"), fournisseurModal].forEach(function (n) { if (n) n.classList.toggle("sg-dark", sombre); });
    };
    try {
      new MutationObserver(appliquer).observe(document.documentElement,
        { attributes: true, attributeFilter: ["data-theme", "class"] });
    } catch (e) { /* navigateur ancien */ }
  }

  // ---- adresses fournisseurs existantes (datalist partagee) ----
  function datalistAdresses() {
    var dl = el("sg-adresses-dl");
    if (!dl) {
      dl = document.createElement("datalist");
      dl.id = "sg-adresses-dl";
      document.body.appendChild(dl);
    }
    return dl;
  }
  function chercherAdresses(q) {
    api("fournisseur/adresses/?q=" + encodeURIComponent(q || ""), { credentials: "same-origin" })
      .then(function (d) {
        if (!d || !d.items) return;
        var dl = datalistAdresses();
        dl.innerHTML = "";
        d.items.forEach(function (it) {
          var o = document.createElement("option");
          o.value = it.adresse;
          if (it.n) o.label = it.n.toLocaleString("fr-FR") + " fournisseur" + (it.n > 1 ? "s" : "");
          dl.appendChild(o);
        });
      })
      .catch(function () {});
  }
  function brancherAdresse(input) {
    if (!input || input.dataset.sgAdresse) return;
    input.dataset.sgAdresse = "1";
    datalistAdresses();
    var t = null;
    input.addEventListener("focus", function () { chercherAdresses(input.value); });
    input.addEventListener("input", function () {
      if (t) clearTimeout(t);
      t = setTimeout(function () { chercherAdresses(input.value); }, 200);
    });
  }

  // ---- identite fiscale du fournisseur (NIF / STAT / CIN) ----
  var identite = { timer: null, cle: "", fournisseur: null };

  function guidedFournisseurChamp() {
    var champs = (state.regle && state.regle.config && state.regle.config.champs) || [];
    return champs.find(function (c) { return c.type === "fournisseur_ac"; }) || null;
  }

  function identiteRef() {
    var ch = guidedFournisseurChamp();
    if (ch && el("sg-" + ch.code)) {
      var id = readChamp(ch);
      return { ancre: el("sgw-" + ch.code), query: id ? "id=" + encodeURIComponent(id) + pointEauQuery() : "" };
    }
    var f = el("fournisseur");
    if (!f) return { ancre: null, query: "" };
    var v = f.value.trim();
    return { ancre: f.parentElement, query: v ? "ref=" + encodeURIComponent(v) + pointEauQuery() : "" };
  }

  // 621102 : le point d'eau de l'abonne recoit aussi le telephone de la facture
  function pointEauSaisie() {
    var p = el("indemnite_point_eau_id");
    return compteCode() === "621102" && p && p.value ? p.value : "";
  }
  function pointEauQuery() {
    var id = pointEauSaisie();
    return id ? "&point_eau_id=" + encodeURIComponent(id) : "";
  }

  function identiteBox(ancre) {
    var box = el("sg-identite");
    if (!box) {
      box = document.createElement("div");
      box.id = "sg-identite";
      box.className = "sg-identite";
    }
    if (ancre && box.parentNode !== ancre) ancre.appendChild(box);
    box.classList.toggle("sg-dark", pageSombre());
    return box;
  }

  function refreshIdentite() {
    if (identite.timer) clearTimeout(identite.timer);
    identite.timer = setTimeout(function () {
      var ref = identiteRef();
      var box = el("sg-identite");
      if (!ref.ancre || !ref.query) {
        identite.cle = ""; identite.fournisseur = null;
        if (box) box.remove();
        return;
      }
      if (ref.query === identite.cle && box && box.parentNode === ref.ancre) return;
      identite.cle = ref.query;
      api("fournisseur/identite/?" + ref.query, { credentials: "same-origin" })
        .then(function (d) {
          if (identite.cle !== ref.query) return;
          if (!d || !d.success) {
            identite.fournisseur = null;
            var b = el("sg-identite");
            if (b) b.remove();
            return;
          }
          identite.fournisseur = d.fournisseur;
          identite.point = d.point_eau || null;
          renderIdentite(identiteBox(ref.ancre), d.fournisseur, false);
          proposerOuvrageAdresse(d.fournisseur);
        })
        .catch(function () {});
    }, 250);
  }

  function badgeNumero(libelle, valeur) {
    if (valeur) {
      var court = valeur.length > 40 ? valeur.slice(0, 40) + "..." : valeur;
      return '<span class="sg-ok inline-flex items-center gap-1 rounded px-2 py-0.5 font-semibold" title="' + esc(valeur) + '">'
        + '<i class="fas fa-check"></i>' + esc(libelle.charAt(0).toUpperCase() + libelle.slice(1)) + " " + esc(court) + "</span>";
    }
    return '<span class="sg-ko inline-flex items-center gap-1 rounded px-2 py-0.5 font-semibold">'
      + '<i class="fas fa-xmark"></i>Pas de ' + esc(libelle) + "</span>";
  }

  function dateFrIso(iso) { return iso ? iso.split("-").reverse().join("/") : ""; }

  // bandeau : nouveau fournisseur (a completer) ou fournisseur deja connu de la compta
  function enteteFournisseur(f) {
    var code = f.idxls != null ? "IDXLS " + f.idxls : "sans IDXLS";
    if (f.nouveau) {
      return '<div class="sg-statut sg-statut-nouveau"><i class="fas fa-user-plus"></i>'
        + '<b>Nouveau fournisseur</b> · ' + esc(code) + (f.cree_le ? " · créé le " + esc(dateFrIso(f.cree_le)) : "")
        + " · jamais utilisé en compta : vérifier le nom et compléter la fiche d'après la facture</div>";
    }
    var detail = f.ecritures + " écriture" + (f.ecritures > 1 ? "s" : "") + " DiameX"
      + (f.derniere_ecriture ? ", dernière le " + dateFrIso(f.derniere_ecriture) : "")
      + (f.temporaires ? " · " + f.temporaires + " en transactions temporaires" : "");
    return '<div class="sg-statut sg-statut-existant"><i class="fas fa-user-check"></i>'
      + '<b>Fournisseur existant</b> · ' + esc(code) + " · " + esc(detail) + "</div>";
  }

  function renderIdentite(box, f, ouvert) {
    var p = identite.point;
    var manque = !f.numero_nif || !f.numero_stat || !f.cin || !f.date_cin || !f.adresse || !f.telephone
      || (p && !p.telephone);
    var dateCin = dateFrIso(f.date_cin);
    box.innerHTML =
      enteteFournisseur(f)
      + '<div class="flex flex-wrap items-center gap-1">'
      + '<span class="mr-1 font-semibold">Fiche fournisseur :</span>'
      + badgeNumero("NIF", f.numero_nif) + badgeNumero("STAT", f.numero_stat) + badgeNumero("CIN", f.cin)
      + badgeNumero("date CIN", dateCin) + badgeNumero("adresse", f.adresse) + badgeNumero("tél.", f.telephone)
      + (p ? badgeNumero("tél. point d'eau " + p.idxls, p.telephone) : "")
      + '<span class="ml-1 sg-muted">description en ' + (f.numero_nif || f.nif_ou_isi === "NIF" ? "NIF" : "ISI") + "</span>"
      + '<button type="button" id="sg-identite-toggle" class="sg-btn ml-auto">'
      + (manque ? "Compléter d'après la facture" : "Corriger") + "</button>"
      + "</div>"
      + '<div id="sg-identite-form" class="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-3"' + (ouvert ? "" : " hidden") + ">"
      + champIdentite("numero_nif", "NIF (10 chiffres)", f.numero_nif, 10)
      + champIdentite("numero_stat", "STAT (17 chiffres)", f.numero_stat, 17)
      + champIdentite("cin", "CIN (12 chiffres)", f.cin, 12)
      + '<label class="block"><span class="block font-semibold">Date CIN</span>'
      + '<input id="sg-identite-date_cin" type="date" value="' + esc(f.date_cin || "") + '"'
      + '></label>'
      + '<label class="block sm:col-span-2"><span class="block font-semibold">Adresse</span>'
      + '<input id="sg-identite-adresse" type="text" list="sg-adresses-dl" maxlength="500" value="' + esc(f.adresse || "") + '"'
      + ' autocomplete="off" placeholder="Choisir une adresse existante"></label>'
      + '<label class="block"><span class="block font-semibold">Téléphone'
      + (p ? " (fiche + point d'eau " + esc(p.idxls) + ")" : "") + "</span>"
      // jamais prerempli : un numero deja connu ne doit pas etre reenregistre par megarde
      // sur la facture suivante ; il s'affiche en indication seulement
      + '<input id="sg-identite-telephone" type="tel" inputmode="tel" maxlength="20" value=""'
      + ' autocomplete="off" placeholder="' + esc(f.telephone || (p && p.telephone)
        ? "Actuel : " + (f.telephone || p.telephone) + " (saisir le numéro de la facture)"
        : "034 12 345 67") + '"></label>'
      + '<div class="sm:col-span-3 flex flex-wrap items-center gap-2">'
      + '<button type="button" id="sg-identite-save" class="sg-btn-plein">Enregistrer dans la fiche fournisseur</button>'
      + '<span id="sg-identite-msg"></span></div>'
      + "</div>";
    el("sg-identite-toggle").addEventListener("click", function () {
      var form = el("sg-identite-form");
      form.hidden = !form.hidden;
      if (!form.hidden) {
        var vide = form.querySelector("input[value='']") || form.querySelector("input");
        if (vide) vide.focus();
      }
    });
    el("sg-identite-save").addEventListener("click", function () { saveIdentite(false); });
    brancherAdresse(el("sg-identite-adresse"));
  }

  function champIdentite(code, label, valeur, nb) {
    return '<label class="block"><span class="block font-semibold">' + esc(label) + "</span>"
      + '<input id="sg-identite-' + code + '" value="' + esc(valeur || "") + '" inputmode="numeric" maxlength="' + (nb + 4) + '"'
      + ' autocomplete="off"></label>';
  }

  // CIN deja porte par une autre fiche : dire laquelle et proposer de la prendre
  function afficherDoublon(d, remplacer, nouvelleAdresse) {
    var msg = el("sg-identite-msg");
    var autre = d.doublon;
    msg.className = "font-semibold text-red-600";
    msg.textContent = "";
    var txt = document.createElement("div");
    txt.textContent = d.error;
    var utiliser = document.createElement("button");
    utiliser.type = "button";
    utiliser.className = "sg-btn-plein";
    utiliser.style.marginTop = "4px";
    utiliser.textContent = "Utiliser " + autre.label;
    utiliser.addEventListener("click", function () {
      var ch = guidedFournisseurChamp();
      var input = ch ? el("sg-" + ch.code) : el("fournisseur");
      appliquerFournisseur(input, autre);
      // 621102 : le nom de l'abonne doit aussi correspondre a la fiche existante
      var nom = el("indemnite_nom_abonne");
      if (nom && compteCode() === "621102") {
        nom.value = autre.nom;
        nom.dispatchEvent(new Event("input", { bubbles: true }));
      }
      identite.cle = "";
      refreshIdentite();
    });
    var autrePersonne = document.createElement("button");
    autrePersonne.type = "button";
    autrePersonne.className = "sg-btn";
    autrePersonne.style.marginLeft = "6px";
    autrePersonne.textContent = "Ce n'est pas la même personne : enregistrer quand même";
    autrePersonne.addEventListener("click", function () {
      identite.ignorerDoublon = true;
      saveIdentite(remplacer, nouvelleAdresse);
    });
    msg.append(txt, utiliser, autrePersonne);
  }

  function saveIdentite(remplacer, nouvelleAdresse) {
    var f = identite.fournisseur;
    if (!f) return;
    var msg = el("sg-identite-msg");
    var payload = { id: f.id, remplacer: !!remplacer, nouvelle_adresse: !!nouvelleAdresse,
                    ignorer_doublon: !!identite.ignorerDoublon };
    identite.ignorerDoublon = false;
    ["numero_nif", "numero_stat", "cin"].forEach(function (c) {
      var v = (el("sg-identite-" + c) || {}).value || "";
      if (v.replace(/\s/g, "") !== (f[c] || "")) payload[c] = v;
    });
    ["date_cin", "adresse"].forEach(function (c) {
      var v = ((el("sg-identite-" + c) || {}).value || "").trim();
      if (v && v !== (f[c] || "")) payload[c] = v;
    });
    var tel = ((el("sg-identite-telephone") || {}).value || "").trim();
    var compact = function (t) { return String(t || "").replace(/[\s.\-\/()]/g, ""); };
    var p = identite.point;
    if (tel && (compact(tel) !== compact(f.telephone) || (p && compact(tel) !== compact(p.telephone)))) {
      payload.telephone = tel;
      if (p) payload.point_eau_id = p.id;
    }
    if (Object.keys(payload).length <= 4) { msg.textContent = "Rien de nouveau a enregistrer."; return; }
    msg.className = "sg-muted";
    msg.textContent = "Enregistrement...";
    api("fournisseur/identite/", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
      credentials: "same-origin",
      body: JSON.stringify(payload),
    }).then(function (d) {
      if (d && d.confirmation_adresse) {
        if (window.confirm(d.error)) saveIdentite(remplacer, true);
        else { msg.className = "sg-muted"; msg.textContent = "Choisir une adresse dans la liste proposee."; }
        return;
      }
      if (d && d.doublon) { afficherDoublon(d, remplacer, nouvelleAdresse); return; }
      if (d && d.confirmation_requise) {
        if (window.confirm(d.error)) saveIdentite(true, nouvelleAdresse);
        else { msg.className = "sg-muted"; msg.textContent = "Remplacement annule."; }
        return;
      }
      if (!d || !d.success) throw new Error((d && d.error) || "Enregistrement impossible");
      identite.fournisseur = d.fournisseur;
      if (d.point_eau) identite.point = d.point_eau;
      var box = el("sg-identite");
      renderIdentite(box, d.fournisseur, false);
      var ok = document.createElement("div");
      ok.className = "mt-1 font-semibold sg-ok rounded px-2 py-0.5";
      ok.textContent = d.message + (d.avertissements && d.avertissements.length ? " Attention : " + d.avertissements.join(" ; ") : "");
      box.appendChild(ok);
      schedule();   // le prefixe NIF/ISI de la description peut changer
    }).catch(function (err) {
      msg.className = "font-semibold text-red-600";
      msg.textContent = err.message || "Erreur reseau.";
    });
  }

  function acSearch(ch, q) {
    var params = "kind=" + AC[ch.type] + "&q=" + encodeURIComponent(q || "") + "&compte=" + encodeURIComponent(state.code);
    if (ch.filtre_poste) params += "&filtre_poste=" + encodeURIComponent(ch.filtre_poste);
    if (ch.filtre) params += "&filtre=" + encodeURIComponent(ch.filtre);
    api("autocomplete/?" + params, { credentials: "same-origin" })
      .then(function (d) {
        var dl = el("sgdl-" + ch.code);
        if (!dl || !d || !d.items) return;
        dl.innerHTML = "";
        d.items.forEach(function (it) {
          state.labelToId[ch.code + "::" + it.label] = it.id;
          if (it.immat !== undefined) state.vehicules[it.id] = { immat: it.immat, type: it.type };
          var o = document.createElement("option");
          o.value = it.label;
          dl.appendChild(o);
        });
      })
      .catch(function () {});
  }

  // ---- creation d'un fournisseur absent de l'autocompletion ----
  var fournisseurModal = null;

  function installFournisseurModal() {
    if (fournisseurModal || !el("workflow-form")) return;
    var style = document.createElement("style");
    style.textContent =
      // couleurs par variables : clair par defaut, sombre avec .sg-dark (theme de la page)
      ".sg-fournisseur-modal,.sg-identite{--sg-bg:#fff;--sg-fg:#1e293b;--sg-muted:#64748b;--sg-border:#cbd5e1;" +
      "--sg-input:#fff;--sg-accent:#0e7490;--sg-ok-bg:#d1fae5;--sg-ok-fg:#065f46;--sg-ko-bg:#fef3c7;--sg-ko-fg:#92400e}" +
      ".sg-fournisseur-modal.sg-dark,.sg-identite.sg-dark{--sg-bg:#1e293b;--sg-fg:#e2e8f0;--sg-muted:#94a3b8;" +
      "--sg-border:#475569;--sg-input:#0f172a;--sg-accent:#22d3ee;--sg-ok-bg:#064e3b;--sg-ok-fg:#a7f3d0;" +
      "--sg-ko-bg:#78350f;--sg-ko-fg:#fde68a}" +
      // nouveau (bleu, a completer) / existant (vert) : bien distincts
      ".sg-identite .sg-statut{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-bottom:6px;" +
      "padding:6px 10px;border-radius:8px;font-size:12px;border-left:4px solid}" +
      ".sg-identite .sg-statut-nouveau{background:#dbeafe;color:#1e3a8a;border-color:#2563eb}" +
      ".sg-identite .sg-statut-existant{background:#dcfce7;color:#14532d;border-color:#16a34a}" +
      ".sg-identite.sg-dark .sg-statut-nouveau{background:#1e3a8a;color:#dbeafe}" +
      ".sg-identite.sg-dark .sg-statut-existant{background:#14532d;color:#dcfce7}" +
      ".sg-create-fournisseur{margin-top:6px;border:1px solid #0891b2;background:transparent;color:#0891b2;" +
      "border-radius:6px;padding:3px 8px;font-size:12px;cursor:pointer}" +
      ".sg-fournisseur-modal{border:0;border-radius:12px;padding:0;width:min(92vw,560px);" +
      "background:var(--sg-bg);color:var(--sg-fg);box-shadow:0 25px 50px -12px rgba(0,0,0,.35)}" +
      ".sg-fournisseur-modal::backdrop{background:rgba(15,23,42,.55)}" +
      ".sg-fournisseur-modal .sg-fournisseur-body{padding:22px}" +
      ".sg-fournisseur-modal label{display:block;margin-top:12px;font-size:13px;font-weight:600}" +
      ".sg-fournisseur-modal input,.sg-fournisseur-modal textarea{display:block;width:100%;box-sizing:border-box;" +
      "margin-top:4px;border:1px solid var(--sg-border);border-radius:6px;padding:8px;background:var(--sg-input);color:var(--sg-fg)}" +
      ".sg-fournisseur-modal .sg-muted{color:var(--sg-muted)}" +
      ".sg-fournisseur-modal .sg-fournisseur-actions{display:flex;justify-content:flex-end;gap:8px;margin-top:20px}" +
      ".sg-fournisseur-modal button{border-radius:6px;padding:7px 14px;cursor:pointer}" +
      ".sg-fournisseur-modal .sg-fournisseur-cancel{border:1px solid var(--sg-border);background:transparent;color:var(--sg-fg)}" +
      ".sg-fournisseur-modal .sg-fournisseur-save{border:1px solid #0e7490;background:#0e7490;color:#fff}" +
      ".sg-identite{margin-top:4px;border:1px solid var(--sg-border);border-radius:8px;padding:8px;" +
      "background:var(--sg-bg);color:var(--sg-fg);font-size:12px}" +
      ".sg-identite input{width:100%;box-sizing:border-box;margin-top:2px;border:1px solid var(--sg-border);" +
      "border-radius:6px;padding:4px 8px;background:var(--sg-input);color:var(--sg-fg);font-size:13px}" +
      ".sg-identite .sg-ok{background:var(--sg-ok-bg);color:var(--sg-ok-fg)}" +
      ".sg-identite .sg-ko{background:var(--sg-ko-bg);color:var(--sg-ko-fg)}" +
      ".sg-identite .sg-muted{color:var(--sg-muted)}" +
      ".sg-identite .sg-btn{border:1px solid var(--sg-accent);color:var(--sg-accent);background:transparent;" +
      "border-radius:6px;padding:2px 8px;font-weight:600;cursor:pointer}" +
      ".sg-identite .sg-btn-plein{border:1px solid #0e7490;background:#0e7490;color:#fff;border-radius:6px;" +
      "padding:4px 12px;font-weight:600;cursor:pointer}";
    document.head.appendChild(style);

    fournisseurModal = document.createElement("dialog");
    fournisseurModal.id = "sg-fournisseur-modal";
    fournisseurModal.className = "sg-fournisseur-modal";
    fournisseurModal.innerHTML =
      '<form id="sg-fournisseur-form" class="sg-fournisseur-body">' +
      '<h2 class="text-lg font-bold">Nouveau fournisseur</h2>' +
      '<p class="text-xs sg-muted">Le fournisseur sera disponible immediatement dans la saisie.</p>' +
      '<label>Nom du fournisseur *<input id="sg-fournisseur-nom" required maxlength="255" autocomplete="off"></label>' +
      '<label>NIF (10 chiffres, facultatif)<input id="sg-fournisseur-nif" inputmode="numeric" pattern="[0-9]{10}" maxlength="10"></label>' +
      '<label>CIN (12 chiffres, facultatif)<input id="sg-fournisseur-cin" inputmode="numeric" pattern="[0-9]{12}" maxlength="12"></label>' +
      '<label>Date CIN<input id="sg-fournisseur-date-cin" type="date"></label>' +
      '<label>Adresse<input id="sg-fournisseur-adresse" list="sg-adresses-dl" maxlength="500" autocomplete="off" placeholder="Choisir une adresse existante"></label>' +
      '<p id="sg-fournisseur-error" class="text-red-600 text-sm mt-3"></p>' +
      '<div class="sg-fournisseur-actions">' +
      '<button type="button" id="sg-fournisseur-cancel" class="sg-fournisseur-cancel">Annuler</button>' +
      '<button type="submit" id="sg-fournisseur-save" class="sg-fournisseur-save">Creer et selectionner</button>' +
      '</div></form>';
    document.body.appendChild(fournisseurModal);
    brancherAdresse(el("sg-fournisseur-adresse"));

    el("sg-fournisseur-cancel").addEventListener("click", function () { fournisseurModal.close(); });
    fournisseurModal.addEventListener("click", function (event) {
      if (event.target === fournisseurModal) fournisseurModal.close();
    });
    el("sg-fournisseur-form").addEventListener("submit", createFournisseur);
  }

  function ensureFournisseurCreateButton(input) {
    if (!input || input.parentElement.querySelector(".sg-create-fournisseur")) return;
    var button = document.createElement("button");
    button.type = "button";
    button.className = "sg-create-fournisseur";
    button.textContent = "+ Nouveau fournisseur";
    button.addEventListener("click", function () { openFournisseurModal(input); });
    input.parentElement.appendChild(button);
  }

  function openFournisseurModal(input) {
    installFournisseurModal();
    if (!fournisseurModal) return;
    el("sg-fournisseur-form").reset();
    fournisseurModal._sgTarget = input;
    el("sg-fournisseur-error").textContent = "";
    el("sg-fournisseur-nom").value = input.value.trim();
    fournisseurModal.classList.toggle("sg-dark", pageSombre());
    if (typeof fournisseurModal.showModal === "function") fournisseurModal.showModal();
    else fournisseurModal.setAttribute("open", "open");
    el("sg-fournisseur-nom").focus();
  }

  function selectCreatedFournisseur(f) {
    var modal = fournisseurModal;
    appliquerFournisseur(modal && modal._sgTarget, f);
  }

  // place un fournisseur (id, idxls, nom) dans le champ fournisseur (guide ou classique)
  function appliquerFournisseur(input, f) {
    if (!input || !f) return;
    var label = f.label || (f.idxls != null ? f.idxls + " - " + f.nom : f.nom);

    if (input.id === "fournisseur") {
      if (typeof FOURNISSEURS !== "undefined" && Array.isArray(FOURNISSEURS) &&
          !FOURNISSEURS.some(function (row) { return String(row.idxls) === String(f.idxls); })) {
        FOURNISSEURS.push({ idxls: f.idxls, nom: f.nom, label: label });
      }
      if (typeof fillFournisseursDatalist === "function") fillFournisseursDatalist();
      setVal(input.id, label);
    } else {
      var code = input.id.replace(/^sg-/, "");
      state.labelToId[code + "::" + label] = f.id;
      var dl = el("sgdl-" + code);
      if (dl && !Array.from(dl.options).some(function (option) { return option.value === label; })) {
        var option = document.createElement("option");
        option.value = label;
        dl.appendChild(option);
      }
      setVal(input.id, label);
      schedule();
    }
  }

  function createFournisseur(event, nouvelleAdresse) {
    if (event && event.preventDefault) event.preventDefault();
    var save = el("sg-fournisseur-save");
    var error = el("sg-fournisseur-error");
    error.textContent = "";
    save.disabled = true;
    api("fournisseur/create/", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
      credentials: "same-origin",
      body: JSON.stringify({
        nom_fournisseur: el("sg-fournisseur-nom").value,
        numero_nif: el("sg-fournisseur-nif").value,
        cin: el("sg-fournisseur-cin").value,
        date_cin: el("sg-fournisseur-date-cin").value,
        adresse: el("sg-fournisseur-adresse").value,
        nouvelle_adresse: !!nouvelleAdresse,
      }),
    }).then(function (d) {
      if (d && d.confirmation_adresse) {
        if (window.confirm(d.error)) { save.disabled = false; createFournisseur(null, true); }
        else { error.textContent = "Choisir une adresse dans la liste proposee."; el("sg-fournisseur-adresse").focus(); }
        return;
      }
      if (!d || !d.success || !d.fournisseur) {
        throw new Error((d && d.error) || "Creation impossible");
      }
      selectCreatedFournisseur(d.fournisseur);
      fournisseurModal.close();
      if (typeof showFeedback === "function") showFeedback("success", d.message || "Fournisseur cree.");
      else if (typeof renderFeedback === "function") renderFeedback(d.message || "Fournisseur cree.", "success");
    }).catch(function (err) {
      error.textContent = err.message || "Erreur reseau lors de la creation.";
    }).finally(function () {
      save.disabled = false;
    });
  }

  // ---- composition ----
  function schedule() {
    if (state.timer) clearTimeout(state.timer);
    state.timer = setTimeout(recompose, 300);
  }

  function recompose() {
    if (!state.regle) return;
    var code = state.code;
    api("composer/", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() },
      credentials: "same-origin",
      body: JSON.stringify({ compte: code, valeurs: state.valeurs }),
    }).then(function (d) {
      if (code !== state.code || !d || !d.resultat) return;
      var r = d.resultat;
      setVal("description", r.description);
      setVal("fournisseur", r.fournisseur);
      setVal("detail", r.detail);
      if (r.activ && el("activ") && el("activ").tagName === "SELECT"
          && !Array.from(el("activ").options).some(function (o) { return o.value === r.activ; })) {
        r.activ = "";   // valeur hors liste : garder l'Activite de la base
      }
      setVal("activ", r.activ);
      setVal("fin", r.fin);
      lockMontants(r.sens);
      updateSensBadge(r.sens);
      var ap = el("sg-apercu");
      if (ap) {
        ap.textContent = r.description || "(description vide - completer les champs)";
        if (r.warnings && r.warnings.length) ap.textContent += "   ⚠ " + r.warnings.join(" · ");
      }
    }).catch(function () {});
  }

  // ---- rendu du panneau ----
  function render() {
    if (!host) return;
    var r = state.regle;
    if (!r) {
      host.innerHTML = ""; host.hidden = true; identite.cle = ""; refreshIdentite();
      // comptes sans regle guidee mais a sens unique (621102 : saisie indemnites, Out seulement)
      if (SENS_SANS_REGLE[compteCode()]) lockMontants(SENS_SANS_REGLE[compteCode()]); else unlockMontants();
      prestationHtml(); majArticlesPrestation();
      return;
    }
    host.hidden = false;
    var champs = (r.config && r.config.champs) || [];
    var grid = champs.map(champHtml).join("");
    host.innerHTML =
      '<div class="rounded-xl border border-primary/40 bg-primary/5 p-3 mt-2">'
      + '<div class="flex flex-wrap items-center justify-between gap-2 mb-2">'
      + '<span class="text-sm font-semibold text-primary"><i class="fas fa-wand-magic-sparkles mr-1"></i>Saisie guidee &mdash; '
      + esc(r.libelle || r.compte_cible) + "</span>"
      + '<span id="sg-sens-badge" class="badge badge-sm ' + (r.sens === "in" ? "badge-success" : "badge-error") + '">'
      + (r.sens === "in" ? "Recette (In)" : "Depense (Out)") + "</span>"
      + "</div>"
      + imposesHtml(champs)
      + '<div id="sg-art-hint" class="mb-2 text-xs opacity-80" hidden><i class="fas fa-boxes-stacked mr-1"></i>'
      + "Libellé, unité, prix, destination et montant proposés d'après le détail des articles (modifiables).</div>"
      + '<div class="grid grid-cols-1 md:grid-cols-2 gap-2">' + grid + "</div>"
      + '<div class="mt-2"><span class="label-text text-xs opacity-60">Description composee</span>'
      + '<div id="sg-apercu" class="text-xs font-mono bg-base-200 rounded p-2 mt-1 break-all"></div></div>'
      + "</div>";
    prestationHtml();
    // valeurs fixes -> etat initial
    state.valeurs = {};
    champs.forEach(function (ch) {
      if (ch.fixe != null && ch.type === "fixe") state.valeurs[ch.code] = ch.fixe;
      if (ch.type === "prestation" && ch.fixe === true) state.valeurs[ch.code] = true;
    });
    champs.forEach(wireChamp);
    brancherInterrupteurs(champs);
    artAuto = {};
    restaurerOuvrageGuide();
    champs.forEach(function (ch) {
      if (ch.type === "fournisseur_ac") ensureFournisseurCreateButton(el("sg-" + ch.code));
    });
    applyVisibility();
    lockMontants(r.sens);
    recompose();
    identite.cle = "";
    refreshIdentite();
    majArticlesPrestation();
    planifierArticles();
  }

  // ---- prestation de service : choix au-dessus du detail des articles ----
  var prestHost = null;

  function champPrestation() {
    var champs = (state.regle && state.regle.config && state.regle.config.champs) || [];
    return champs.find(function (c) { return c.type === "prestation"; }) || null;
  }

  function prestationHtml() {
    var ch = champPrestation();
    if (!prestHost) return;
    if (!ch || ch.fixe === true) {
      prestHost.innerHTML = ch ? '<div class="mt-2 text-xs opacity-80"><i class="fas fa-lock mr-1"></i>'
        + "Ce compte est une prestation de service : pas de détail des articles.</div>" : "";
      return;
    }
    prestHost.innerHTML =
      '<label class="mt-2 flex cursor-pointer items-center gap-2 rounded-lg border border-slate-300 px-3 py-2 text-sm">'
      + '<input id="sg-' + ch.code + '" type="checkbox" class="checkbox checkbox-sm">'
      + "<span><b>Prestation de service</b> (main d'œuvre, transport, location…) : "
      + "pas de détail des articles</span></label>";
  }

  function majArticlesPrestation() {
    var ch = champPrestation();
    var masque = !!ch && (ch.fixe === true || !!state.valeurs[ch.code]);
    if (window.saisieArticlesMasque !== masque) {
      window.saisieArticlesMasque = masque;
      if (typeof window.saisieArticlesRefresh === "function") window.saisieArticlesRefresh();
      planifierArticles();
    }
  }

  function imposesHtml(champs) {
    var imposes = champs.filter(function (ch) {
      return ch.type === "fixe" && (ch.code === "libelle" || ch.code === "unite") && ch.fixe;
    }).map(function (ch) { return esc(ch.label || ch.code) + " : <b>" + esc(ch.fixe) + "</b>"; });
    if (!imposes.length) return "";
    return '<div class="mb-2 text-xs opacity-80"><i class="fas fa-lock mr-1"></i>Impose pour ce compte : '
      + imposes.join(" &middot; ") + "</div>";
  }

  function onCompteChange() {
    var code = compteCode();
    if (code === state.code) return;
    if (code === "621102") setTimeout(restaurerOuvrageIndemnite, 100);
    state.code = code;
    state.regle = null;
    state.labelToId = {};
    if (!code) { render(); return; }
    api("pour-compte/?compte=" + encodeURIComponent(code), { credentials: "same-origin" })
      .then(function (d) {
        if (compteCode() !== code) return;
        state.regle = (d && d.regle) ? d.regle : null;
        render();
      })
      .catch(function () { state.regle = null; render(); });
  }

  function init() {
    var anchor = el("compte-hints");
    if (!anchor || !el("compte_id")) return;
    host = document.createElement("div");
    host.id = "saisie-guidee";
    host.hidden = true;
    anchor.parentNode.insertBefore(host, anchor.nextSibling);
    // detail des articles avant le libelle : il alimente la proposition
    var articles = el("sa-section");
    if (articles) anchor.parentNode.insertBefore(articles, host);
    prestHost = document.createElement("div");
    prestHost.id = "sg-prestation-host";
    anchor.parentNode.insertBefore(prestHost, articles || host);
    document.addEventListener("saisie-articles-change", planifierArticles);
    if (el("montant_out")) el("montant_out").addEventListener("input", function () {
      var avant = state.valeurs.reste;
      proposerResteVehicule();
      if (state.valeurs.reste !== avant) schedule();
    });
    el("compte_id").addEventListener("change", onCompteChange);
    if (el("journal_id")) el("journal_id").addEventListener("change", updatePersRequirement);
    el("compte_id").addEventListener("change", updatePersRequirement);
    var pers = el("pers");
    if (pers) pers.addEventListener("input", updatePersRequirement);
    ensureFournisseurCreateButton(el("fournisseur"));
    installFournisseurModal();
    suivreTheme();
    ["compte_id", "journal_id", "base_id"].forEach(function (id) {
      if (el(id)) el(id).addEventListener("change", proposerFin);
    });
    if (el("base_id")) el("base_id").addEventListener("change", activParDefaut);
    activParDefaut();
    // dernier Journal / Compte cat de l'utilisateur (memorises dans ce navigateur)
    if (el("journal_id")) el("journal_id").addEventListener("change", memoriserJournal);
    if (el("compte_id")) el("compte_id").addEventListener("change", memoriserCompte);
    if (el("base_id")) el("base_id").addEventListener("change", restaurerJournal);
    restaurerJournal();
    restaurerCompte();
    suivreOuvrageIndemnite();
    if (pers) pers.addEventListener("change", memoriserPers);
    if (el("journal_id")) el("journal_id").addEventListener("change", restaurerPers);
    if (el("compte_id")) el("compte_id").addEventListener("change", restaurerPers);
    restaurerPers();
    document.addEventListener("saisie-ligne-reset", restaurerPers);
    // ligne enregistree : le telephone saisi ne doit pas passer a la facture suivante
    document.addEventListener("saisie-ligne-reset", function () {
      var t = el("sg-identite-telephone");
      if (t) t.value = "";
    });
    document.addEventListener("saisie-ligne-reset", function () { setTimeout(reproposerFin, 0); });
    proposerFin();
    if (el("fournisseur")) {
      el("fournisseur").addEventListener("input", refreshIdentite);
      el("fournisseur").addEventListener("change", refreshIdentite);
    }
    // 621102 : changer de point d'eau recharge la fiche (telephone du point)
    if (el("indemnite_point_eau_id")) {
      el("indemnite_point_eau_id").addEventListener("change", refreshIdentite);
    }

    // Les boutons du workflow sont de type "button" : bloquer leur action tant
    // que PERS est requis mais vide, puis afficher la validation native.
    var form = el("workflow-form");
    form.addEventListener("click", function (event) {
      var button = event.target.closest("button");
      if (!button || ["btn-validate", "btn-save-draft", "btn-save-valid"].indexOf(button.id) < 0) return;
      if (persEstObligatoire() && !pers.value.trim()) {
        event.preventDefault();
        event.stopImmediatePropagation();
        pers.focus();
        if (typeof pers.reportValidity === "function") pers.reportValidity();
      }
    }, true);
    form.addEventListener("submit", function (event) {
      if (persEstObligatoire() && !pers.value.trim()) {
        event.preventDefault();
        pers.reportValidity();
      }
    });

    updatePersRequirement();
    onCompteChange();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
