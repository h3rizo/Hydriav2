/*
 * Saisie guidee du compte 621102 : ouvrage, point d'eau, type RBF/PMH,
 * abonné/fournisseur et composition du libellé.
 */
(function () {
  "use strict";

  function el(id) { return document.getElementById(id); }

  function comptes() {
    return (typeof COMPTES !== "undefined" && Array.isArray(COMPTES)) ? COMPTES : [];
  }

  function ouvrages() {
    return (typeof OUVRAGES !== "undefined" && Array.isArray(OUVRAGES)) ? OUVRAGES : [];
  }

  function codeCompte() {
    var id = (el("compte_id") || {}).value || "";
    var compte = comptes().find(function (item) { return item.id === id; });
    return compte ? (compte.compte || "") : "";
  }

  function csrfToken() {
    var input = document.querySelector("[name=csrfmiddlewaretoken]");
    return input ? input.value : "";
  }

  function notifyField(id) {
    var field = el(id);
    if (!field) return;
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function normaliser(value) {
    return String(value || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase()
      .trim();
  }

  var panel = el("indemnites-point");
  var ouvrageSearch = el("indemnite_ouvrage_search");
  var ouvrageSelect = el("indemnite_ouvrage_id");
  var ouvrageList = el("indemnite-ouvrages-list");
  var ouvrageTypeNote = el("indemnite-ouvrage-type");
  var pointSelect = el("indemnite_point_eau_id");
  var typeSelect = el("indemnite_type");
  var nomInput = el("indemnite_nom_abonne");
  var applyButton = el("indemnite-appliquer");
  var preview = el("indemnite-apercu");
  var controleBox = el("indemnite-controle");
  var controleMessage = el("indemnite-controle-message");
  var controleIcon = el("indemnite-controle-icon");
  var controleSerial = 0;
  var controleTimer = null;
  var ouvrageTimer = null;
  var points = [];
  var loadedOuvrage = "";
  var loadSerial = 0;

  function selectedOuvrage() {
    var id = ouvrageSelect ? ouvrageSelect.value : "";
    return ouvrages().find(function (ouvrage) { return ouvrage.id === id; }) || null;
  }

  function ouvrageLabel(ouvrage) {
    return ouvrage.nom + (ouvrage.type ? " (" + ouvrage.type + ")" : "");
  }

  function findOuvrageByText(text) {
    var wanted = normaliser(text);
    if (!wanted) return null;
    var list = ouvrages();
    return list.find(function (ouvrage) {
      return normaliser(ouvrageLabel(ouvrage)) === wanted;
    }) || list.find(function (ouvrage) {
      return normaliser(ouvrage.nom) === wanted;
    }) || null;
  }

  function expectedType(ouvrage) {
    if (!ouvrage) return "";
    if (ouvrage.indemnite_type) return ouvrage.indemnite_type;
    // Repli si l'ancien JSON de la page est encore en cache.
    var type = normaliser(ouvrage.type).toUpperCase();
    if (type === "AEPG") return "RBF";
    if (["PMH", "PPMH", "FPMH"].indexOf(type) !== -1) return "PMH";
    return "";
  }

  function fillOuvrages() {
    if (!ouvrageSearch || !ouvrageList) return;
    var previous = selectedOuvrage();
    ouvrageList.innerHTML = "";
    ouvrages().forEach(function (ouvrage) {
      var option = document.createElement("option");
      option.value = ouvrageLabel(ouvrage);
      option.label = ouvrage.type || "";
      ouvrageList.appendChild(option);
    });
    ouvrageSearch.value = previous ? ouvrageLabel(previous) : "";
  }

  function updateOuvrageType(ouvrage) {
    var expected = expectedType(ouvrage);
    if (typeSelect) {
      if (expected) {
        typeSelect.value = expected;
        typeSelect.disabled = true;
        typeSelect.title = "Type imposé par le type d’ouvrage " + (ouvrage.type || "");
      } else {
        typeSelect.disabled = false;
        typeSelect.removeAttribute("title");
      }
    }
    if (ouvrageTypeNote) {
      ouvrageTypeNote.textContent = ouvrage ? (
        expected
          ? "Type d’indemnité imposé : " + expected + " (" + (ouvrage.type || "") + ")"
          : "Type d’indemnité libre pour ce type d’ouvrage."
      ) : "";
    }
    updatePreview();
    queueControle();
  }

  function resetPoints(message) {
    points = [];
    loadedOuvrage = "";
    if (pointSelect) {
      pointSelect.innerHTML = '<option value="">' + (message || "Choisir d'abord un ouvrage") + "</option>";
      pointSelect.disabled = true;
      pointSelect.value = "";
    }
    if (nomInput) nomInput.value = "";
    if (preview) preview.textContent = "";
    resetControle();
  }

  function selectedPoint() {
    var id = pointSelect ? pointSelect.value : "";
    return points.find(function (point) { return point.id === id; }) || null;
  }

  function proposedLabel(point) {
    var nom = nomInput ? nomInput.value.trim() : "";
    var type = typeSelect ? typeSelect.value : "RBF";
    if (!point || !nom) return "";
    return nom + "_Indemnité " + type + point.idxls + "_" + point.ouvrage_nom;
  }

  function updatePreview() {
    if (!preview) return;
    var point = selectedPoint();
    var label = proposedLabel(point);
    preview.textContent = label ? "Libellé proposé : " + label : "Renseigner le nom de l'abonné.";
  }

  function resetControle() {
    controleSerial += 1;
    if (controleTimer) {
      clearTimeout(controleTimer);
      controleTimer = null;
    }
    if (controleBox) controleBox.classList.add("hidden");
    if (controleMessage) controleMessage.textContent = "";
  }

  function queueControle() {
    if (controleTimer) clearTimeout(controleTimer);
    controleTimer = setTimeout(loadControle, 350);
  }

  window.saisieIndemnitesResetControle = resetControle;

  function showControleError(message) {
    if (!controleBox || !controleMessage) return;
    controleBox.className = "mt-3 rounded-lg border px-3 py-2 text-sm border-amber-300 bg-amber-50 text-amber-800";
    controleBox.classList.remove("hidden");
    if (controleIcon) controleIcon.className = "fas fa-triangle-exclamation mr-1";
    controleMessage.textContent = message;
  }

  async function loadControle() {
    var point = selectedPoint();
    if (!point || !panel || panel.hidden || typeof URL_CONTROLE_INDEMNITE === "undefined") {
      resetControle();
      return;
    }

    if (controleTimer) {
      clearTimeout(controleTimer);
      controleTimer = null;
    }
    var serial = ++controleSerial;
    var params = new URLSearchParams();
    params.set("point_eau_id", point.id);
    var dateField = el("date_m");
    if (dateField && dateField.value) params.set("date_m", dateField.value);
    var amountField = el("montant_out");
    params.set("montant_out", amountField && amountField.value ? amountField.value : "0");
    if (nomInput) params.set("indemnite_nom_abonne", nomInput.value.trim());
    if (typeSelect) params.set("indemnite_type", typeSelect.value || "RBF");

    try {
      var response = await fetch(URL_CONTROLE_INDEMNITE + "?" + params.toString(), {
        credentials: "same-origin"
      });
      var data = await response.json();
      if (serial !== controleSerial) return;
      if (!response.ok || !data.success) {
        throw new Error((data && data.error) || "Contrôle indisponible.");
      }
      if (!controleBox || !controleMessage) return;

      var tones = {
        success: "border-emerald-300 bg-emerald-50 text-emerald-800",
        warning: "border-amber-300 bg-amber-50 text-amber-800",
        error: "border-red-300 bg-red-50 text-red-800",
        info: "border-cyan-300 bg-cyan-50 text-cyan-800"
      };
      var tone = tones[data.tone] ? data.tone : "info";
      controleBox.className = "mt-3 rounded-lg border px-3 py-2 text-sm " + tones[tone];
      controleBox.classList.remove("hidden");
      if (controleIcon) {
        controleIcon.className = "fas mr-1 " + (
          tone === "success" ? "fa-circle-check" :
            (tone === "warning" || tone === "error" ? "fa-triangle-exclamation" : "fa-circle-info")
        );
      }
      controleMessage.textContent = data.message || "Contrôle des paiements forfaitaires.";
    } catch (error) {
      if (serial === controleSerial) {
        showControleError("Contrôle indisponible : " + (error.message || "erreur réseau."));
      }
    }
  }

  async function applyLabel() {
    var point = selectedPoint();
    var nom = nomInput ? nomInput.value.trim() : "";
    var type = typeSelect ? typeSelect.value : "RBF";
    if (!point || !nom) {
      if (preview) preview.textContent = "Choisir un point d'eau et renseigner le nom de l'abonné.";
      return;
    }
    if (typeof URL_ABONNE === "undefined") {
      if (preview) preview.textContent = "Endpoint de résolution indisponible.";
      return;
    }

    if (applyButton) applyButton.disabled = true;
    try {
      var response = await fetch(URL_ABONNE, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": csrfToken()
        },
        body: JSON.stringify({
          indemnite_ouvrage_id: ouvrageSelect.value,
          indemnite_point_eau_id: point.id,
          indemnite_nom_abonne: nom,
          indemnite_type: type
        })
      });
      var data = await response.json();
      if (!response.ok || !data.success) {
        throw new Error((data && data.error) || "Erreur de résolution de l'abonné.");
      }

      var fournisseurInput = el("fournisseur");
      if (fournisseurInput) {
        fournisseurInput.value = data.fournisseur_code || "";
        notifyField("fournisseur");
      }
      var description = el("description");
      if (description) {
        description.value = data.description || proposedLabel(point);
        notifyField("description");
      }
      if (preview) {
        preview.textContent = "Fournisseur " + (data.fournisseur_code || "") + " — "
          + (data.created ? "abonné créé" : "abonné retrouvé") + ". Libellé appliqué.";
      }
    } catch (error) {
      if (preview) preview.textContent = error.message || "Erreur de résolution de l'abonné.";
    } finally {
      if (applyButton) applyButton.disabled = false;
    }
  }

  function loadPoints(ouvrageId) {
    if (!pointSelect || !ouvrageId || typeof URL_POINTS_EAU === "undefined") {
      resetPoints("Choisir d'abord un ouvrage");
      return;
    }
    var serial = ++loadSerial;
    loadedOuvrage = ouvrageId;
    points = [];
    pointSelect.disabled = true;
    pointSelect.innerHTML = '<option value="">Chargement des points d\'eau...</option>';
    if (preview) preview.textContent = "";
    resetControle();

    fetch(URL_POINTS_EAU + "?ouvrage_id=" + encodeURIComponent(ouvrageId), {
      credentials: "same-origin"
    }).then(function (response) {
      return response.json().then(function (data) { return { ok: response.ok, data: data }; });
    }).then(function (result) {
      if (serial !== loadSerial) return;
      if (!result.ok || !result.data.success) {
        resetPoints((result.data && result.data.error) || "Points d'eau indisponibles");
        return;
      }
      points = Array.isArray(result.data.points_eau) ? result.data.points_eau : [];
      pointSelect.innerHTML = '<option value="">Sélectionner un IDXLS</option>';
      points.forEach(function (point) {
        var option = document.createElement("option");
        option.value = point.id;
        option.textContent = point.label || (point.idxls + " - " + point.nom);
        pointSelect.appendChild(option);
      });
      pointSelect.disabled = points.length === 0;
      if (!points.length) {
        pointSelect.innerHTML = '<option value="">Aucun point d\'eau avec IDXLS</option>';
      }
      if (points.length === 1) {
        // un seul point d'eau sur l'ouvrage : choisi d'office (abonne, type, fiche suivent)
        pointSelect.value = points[0].id;
        pointSelect.dispatchEvent(new Event("change", { bubbles: true }));
      }
      updatePreview();
    }).catch(function () {
      if (serial === loadSerial) resetPoints("Erreur de chargement des points d'eau");
    });
  }

  function clearOuvrageSelection(message) {
    if (ouvrageSelect) ouvrageSelect.value = "";
    loadSerial += 1;
    resetPoints(message || "Choisir un ouvrage dans la liste");
    updateOuvrageType(null);
  }

  function onOuvrageSearchChange(commit) {
    if (!ouvrageSearch || !ouvrageSelect) return;
    var match = findOuvrageByText(ouvrageSearch.value);
    if (!match) {
      if (ouvrageSelect.value) clearOuvrageSelection("Choisir un ouvrage dans la liste");
      else updateOuvrageType(null);
      return;
    }
    if (commit) ouvrageSearch.value = ouvrageLabel(match);
    if (ouvrageSelect.value !== match.id) {
      ouvrageSelect.value = match.id;
      loadSerial += 1;
      resetPoints("Chargement des points d'eau...");
      updateOuvrageType(match);
      loadPoints(match.id);
    } else {
      updateOuvrageType(match);
    }
  }

  function scheduleOuvrageSearch() {
    if (ouvrageTimer) clearTimeout(ouvrageTimer);
    ouvrageTimer = setTimeout(function () {
      ouvrageTimer = null;
      onOuvrageSearchChange(false);
    }, 200);
  }

  function syncAccount() {
    if (!panel) return;
    var active = codeCompte() === "621102";
    panel.hidden = !active;
    if (!active) {
      loadSerial += 1;
      resetPoints("Choisir d'abord un ouvrage");
      return;
    }
    fillOuvrages();
    var ouvrage = selectedOuvrage();
    if (!ouvrage) {
      loadSerial += 1;
      resetPoints("Choisir d'abord un ouvrage");
      updateOuvrageType(null);
    } else {
      updateOuvrageType(ouvrage);
      if (loadedOuvrage !== ouvrage.id) loadPoints(ouvrage.id);
    }
  }

  function init() {
    if (!panel || !ouvrageSearch || !ouvrageSelect || !pointSelect || !el("compte_id")) return;
    fillOuvrages();
    el("compte_id").addEventListener("change", syncAccount);
    ouvrageSearch.addEventListener("input", scheduleOuvrageSearch);
    ouvrageSearch.addEventListener("change", function () {
      if (ouvrageTimer) {
        clearTimeout(ouvrageTimer);
        ouvrageTimer = null;
      }
      onOuvrageSearchChange(true);
    });
    pointSelect.addEventListener("change", function () {
      var point = selectedPoint();
      var ouvrage = selectedOuvrage();
      if (point) {
        if (nomInput) nomInput.value = point.nom || "";
        if (typeSelect && !expectedType(ouvrage)) {
          typeSelect.value = String(point.type_point_eau || "").toUpperCase() === "PMH" ? "PMH" : "RBF";
        }
      }
      updateOuvrageType(ouvrage);
      loadControle();
    });
    if (nomInput) {
      nomInput.addEventListener("input", function () {
        updatePreview();
        queueControle();
      });
    }
    if (typeSelect) {
      typeSelect.addEventListener("change", function () {
        updatePreview();
        queueControle();
      });
    }
    ["date_m", "montant_out"].forEach(function (id) {
      var field = el(id);
      if (!field) return;
      field.addEventListener("input", queueControle);
      field.addEventListener("change", queueControle);
    });
    if (applyButton) applyButton.addEventListener("click", applyLabel);
    syncAccount();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
