/*
 * Fenetre de progression de l'export vers DiameX (Access) : etape en cours,
 * temps ecoule, puis resultat. Partagee par la saisie comptable (panneau des
 * transactions temporaires) et la page Transactions temporaires.
 *
 *   ExportProgression.ouvrir("Export vers DiameX", "12 ligne(s) vers Tana");
 *   ExportProgression.etape(0..3);
 *   ExportProgression.terminer(true|false, "message");   // bouton Fermer
 *   ExportProgression.fermer();
 * Un <dialog> modal (couche superieure) : passe au-dessus des autres fenetres.
 */
(function () {
  "use strict";
  var ETAPES = [
    ["Vérification de l'agent DIAMEX", "le programme local de ce poste répond-il ?"],
    ["Préparation des lignes", "contrôles Hydria (fournisseurs, PERS, comptes)"],
    ["Écriture dans Access", "fournisseurs vérifiés dans Tiers, lignes ajoutées à DATA"],
    ["Finalisation", "lignes marquées « exportées » dans Hydria"],
  ];
  var dlg = null, enCours = false, minuteur = null, debut = 0, courante = -1, apresFermeture = null;

  function style() {
    if (document.getElementById("ep-style")) return;
    var s = document.createElement("style");
    s.id = "ep-style";
    s.textContent =
      "#ep-dialog{border:0;border-radius:14px;padding:0;width:min(92vw,460px);background:#fff;color:#0f172a;" +
      "box-shadow:0 25px 60px rgba(0,0,0,.4)}#ep-dialog::backdrop{background:rgba(15,23,42,.6)}" +
      "html[data-theme='dark'] #ep-dialog{background:#0f172a;color:#e2e8f0}" +
      "#ep-dialog .ep-body{padding:20px 22px}#ep-dialog h3{margin:0;font-size:1.05rem;font-weight:700}" +
      "#ep-dialog .ep-sub{font-size:.82rem;opacity:.75;margin-top:2px}" +
      "#ep-dialog ol{list-style:none;margin:16px 0 0;padding:0}" +
      "#ep-dialog li{display:flex;gap:10px;align-items:flex-start;padding:7px 0;opacity:.45}" +
      "#ep-dialog li.ep-fait,#ep-dialog li.ep-cours,#ep-dialog li.ep-echec{opacity:1}" +
      "#ep-dialog .ep-ico{flex:0 0 22px;height:22px;border-radius:50%;display:flex;align-items:center;justify-content:center;" +
      "font-size:12px;font-weight:700;border:2px solid rgba(100,116,139,.6)}" +
      "#ep-dialog li.ep-fait .ep-ico{background:#16a34a;border-color:#16a34a;color:#fff}" +
      "#ep-dialog li.ep-echec .ep-ico{background:#dc2626;border-color:#dc2626;color:#fff}" +
      "#ep-dialog li.ep-cours .ep-ico{border-color:#0e7490;border-top-color:transparent;animation:ep-tourne .8s linear infinite}" +
      "@keyframes ep-tourne{to{transform:rotate(360deg)}}" +
      "#ep-dialog .ep-lib{font-weight:600;font-size:.9rem}#ep-dialog .ep-det{font-size:.76rem;opacity:.7}" +
      "#ep-dialog .ep-temps{font-size:.75rem;opacity:.65;margin-top:10px}" +
      "#ep-dialog .ep-res{margin-top:12px;padding:8px 10px;border-radius:8px;font-size:.85rem;white-space:pre-line;" +
      "border-left:4px solid #16a34a;background:rgba(34,197,94,.14)}" +
      "#ep-dialog .ep-res.ep-ko{border-color:#dc2626;background:rgba(239,68,68,.14)}" +
      "#ep-dialog .ep-pied{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-top:14px}" +
      "#ep-dialog .ep-attention{font-size:.75rem;opacity:.75}" +
      "#ep-dialog button{border-radius:8px;padding:6px 14px;font-size:.85rem;cursor:pointer;border:1px solid #0e7490;" +
      "background:#0e7490;color:#fff}";
    document.head.appendChild(s);
  }

  function construire() {
    if (dlg) return dlg;
    style();
    dlg = document.createElement("dialog");
    dlg.id = "ep-dialog";
    dlg.setAttribute("aria-live", "polite");
    dlg.innerHTML =
      '<div class="ep-body"><h3 id="ep-titre"></h3><div class="ep-sub" id="ep-sub"></div><ol id="ep-liste">'
      + ETAPES.map(function (e, i) {
          return '<li data-i="' + i + '"><span class="ep-ico">' + (i + 1) + '</span><span><div class="ep-lib">'
            + e[0] + '</div><div class="ep-det">' + e[1] + "</div></span></li>";
        }).join("")
      + '</ol><div class="ep-temps" id="ep-temps"></div><div class="ep-res" id="ep-res" hidden></div>'
      + '<div class="ep-pied"><span class="ep-attention" id="ep-attention">Ne fermez pas la page pendant l\'export.</span>'
      + '<button type="button" id="ep-fermer" hidden>Fermer</button></div></div>';
    document.body.appendChild(dlg);
    // pas de fermeture par Echap tant que l'export tourne
    dlg.addEventListener("cancel", function (ev) { if (enCours) ev.preventDefault(); });
    dlg.querySelector("#ep-fermer").addEventListener("click", fermer);
    return dlg;
  }

  function majTemps() {
    var s = Math.round((Date.now() - debut) / 1000);
    var t = document.getElementById("ep-temps");
    if (t) t.textContent = "Temps écoulé : " + s + " s";
  }

  function ouvrir(titre, sousTitre) {
    construire();
    enCours = true; courante = -1; apresFermeture = null;
    dlg.querySelector("#ep-titre").textContent = titre || "Export vers DiameX";
    dlg.querySelector("#ep-sub").textContent = sousTitre || "";
    dlg.querySelectorAll("li").forEach(function (li) { li.className = ""; li.querySelector(".ep-ico").textContent = Number(li.dataset.i) + 1; });
    var res = dlg.querySelector("#ep-res"); res.hidden = true; res.textContent = ""; res.className = "ep-res";
    dlg.querySelector("#ep-fermer").hidden = true;
    dlg.querySelector("#ep-attention").hidden = false;
    debut = Date.now(); majTemps();
    clearInterval(minuteur); minuteur = setInterval(majTemps, 1000);
    if (!dlg.open) { if (dlg.showModal) dlg.showModal(); else dlg.setAttribute("open", ""); }
  }

  function etape(i) {
    if (!dlg) return;
    courante = i;
    dlg.querySelectorAll("li").forEach(function (li) {
      var n = Number(li.dataset.i);
      li.className = n < i ? "ep-fait" : (n === i ? "ep-cours" : "");
      li.querySelector(".ep-ico").textContent = n < i ? "✓" : (n === i ? "" : n + 1);
    });
  }

  function terminer(ok, texte, ensuite) {
    if (!dlg) return;
    enCours = false; clearInterval(minuteur); majTemps();
    dlg.querySelectorAll("li").forEach(function (li) {
      var n = Number(li.dataset.i);
      if (ok || n < courante) { li.className = "ep-fait"; li.querySelector(".ep-ico").textContent = "✓"; }
      else if (n === courante) { li.className = "ep-echec"; li.querySelector(".ep-ico").textContent = "!"; }
    });
    var res = dlg.querySelector("#ep-res");
    res.textContent = texte || (ok ? "Export terminé." : "Export interrompu.");
    res.className = "ep-res" + (ok ? "" : " ep-ko");
    res.hidden = false;
    dlg.querySelector("#ep-attention").hidden = true;
    var b = dlg.querySelector("#ep-fermer"); b.hidden = false; b.focus();
    apresFermeture = ensuite || null;
  }

  function fermer() {
    enCours = false; clearInterval(minuteur);
    if (dlg && dlg.open) { if (dlg.close) dlg.close(); else dlg.removeAttribute("open"); }
    var f = apresFermeture; apresFermeture = null;
    if (typeof f === "function") f();
  }

  window.ExportProgression = { ouvrir: ouvrir, etape: etape, terminer: terminer, fermer: fermer };
})();
