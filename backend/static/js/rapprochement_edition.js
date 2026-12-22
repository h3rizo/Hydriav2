/*
 * Modification d'une ligne DiameX depuis les pages de rapprochement.
 * Boutons : <button class="rp-edit" data-id="<id Hydria>">. Donnees : json_script #rp-editions.
 * Circuit : preparer (controles Hydria) -> agent DIAMEX /update-entry-access (controle Access,
 * qui fait foi) -> finaliser (recopie dans Hydria).
 * Regle commune a tout Hydria : montants figes si ligne pointee (Match) ou validee (1.RP / 2.RAF).
 */
(function () {
  "use strict";
  var AGENT = "http://127.0.0.1:8765";
  var cfg = window.RP_EDITION || {};
  var source = document.getElementById("rp-editions");
  var editions = source ? JSON.parse(source.textContent || "{}") : {};
  var dlg = document.getElementById("rp-dialog");
  if (!dlg) return;
  var form = document.getElementById("rp-form");
  var courant = null;
  var CHAMPS = ["description", "detail", "info", "bank_rec", "montant_in", "montant_out"];

  function cookie(n) {
    var c = document.cookie.split("; ").find(function (x) { return x.indexOf(n + "=") === 0; });
    return c ? c.split("=")[1] : "";
  }
  function msg(texte, cls) {
    var m = document.getElementById("rp-msg");
    m.textContent = texte || "";
    m.className = "whitespace-pre-line text-sm " + (cls || "") + (texte ? "" : " hidden");
  }
  function badge(texte, cls) {
    return '<span class="badge badge-sm ' + cls + '">' + texte + "</span>";
  }

  function ouvrir(id) {
    courant = editions[id];
    if (!courant) return;
    document.getElementById("rp-id").textContent = courant.id_access || "";
    CHAMPS.forEach(function (c) {
      var v = courant[c];
      if ((c === "montant_in" || c === "montant_out") && Number(v) === 0) v = "";
      form.elements[c].value = v == null ? "" : v;
    });
    var fige = courant.fige || "";
    ["montant_in", "montant_out"].forEach(function (c) { form.elements[c].disabled = !!fige; });
    var zone = document.getElementById("rp-fige");
    zone.textContent = fige ? "Montants non modifiables : " + fige + "." : "";
    zone.classList.toggle("hidden", !fige);
    ["description", "detail", "info"].forEach(function (c) { form.elements[c].disabled = !!courant.sensible; });
    var b = "";
    if (courant.validation) b += badge("Validation " + courant.validation, /^(1\.RP|2\.RAF)$/i.test(courant.validation) ? "badge-warning" : "badge-ghost");
    if (courant.sensible) b += badge("Ligne de paie : libellé masqué", "badge-ghost");
    document.getElementById("rp-badges").innerHTML = b;
    msg("");
    document.getElementById("rp-ok").disabled = false;
    dlg.showModal();
  }

  function champsModifies() {
    var champs = {};
    CHAMPS.forEach(function (c) {
      var el = form.elements[c];
      if (el.disabled) return;
      var avant = courant[c] == null ? "" : String(courant[c]);
      var apres = el.value.trim();
      if (c === "montant_in" || c === "montant_out") {
        var a = Number(avant || 0), n = Number((apres || "0").replace(/\s/g, "").replace(",", "."));
        if (a !== n) champs[c] = apres;
      } else if (avant !== apres) {
        champs[c] = apres;
      }
    });
    return champs;
  }

  async function post(url, corps) {
    var r = await fetch(url, { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": cookie("csrftoken") }, body: JSON.stringify(corps) });
    var j = await r.json().catch(function () { return { success: false, error: "Réponse invalide du serveur (" + r.status + ")" }; });
    if (!r.ok || !j.success) throw new Error(j.error || "Erreur " + r.status);
    return j;
  }

  async function enregistrer() {
    var champs = champsModifies();
    if (!Object.keys(champs).length) { msg("Aucune modification.", "text-warning"); return; }
    var corps = { base: cfg.base, id: courant.id, champs: champs };
    var btn = document.getElementById("rp-ok");
    btn.disabled = true;
    try {
      msg("Vérification de l'agent DIAMEX...");
      var sante;
      try { sante = await (await fetch(AGENT + "/health")).json(); }
      catch (e) { throw new Error("L'agent DIAMEX de ce poste ne répond pas : lancez LANCER_AGENT_DIAMEX.bat."); }
      if ((sante.capacites || []).indexOf("modif_ligne") < 0) {
        throw new Error("Agent DIAMEX trop ancien (" + (sante.version || "?") + ") : retéléchargez le paquet Import DiameX (agent 1.8) et relancez l'agent.");
      }
      var p = await post(cfg.preparer, corps);
      msg("Écriture dans le fichier Access...");
      var ag = await fetch(AGENT + "/update-entry-access", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ file_path: p.access_path, id_access: p.agent.id_access, updates: p.agent.updates }) });
      var a = await ag.json().catch(function () { return {}; });
      if (!ag.ok || !a.success) throw new Error("Access a refusé, rien n'a été modifié : " + (a.error || ag.status));
      var f = await post(cfg.finaliser, corps);
      msg(f.message, "text-success");
      setTimeout(function () { location.reload(); }, 900);
    } catch (e) {
      msg(e.message, "text-error");
      btn.disabled = false;
    }
  }

  document.addEventListener("click", function (e) {
    var b = e.target.closest(".rp-edit");
    if (!b) return;
    e.preventDefault();
    e.stopPropagation();
    ouvrir(b.dataset.id);
  });
  document.getElementById("rp-annuler").addEventListener("click", function () { dlg.close(); });
  document.getElementById("rp-ok").addEventListener("click", enregistrer);
})();
