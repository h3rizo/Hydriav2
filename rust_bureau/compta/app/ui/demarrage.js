const SITE = "https://compta.hydria.mg/";
const message = document.getElementById("message");
const bouton = document.getElementById("reessayer");

async function ouvrir() {
  bouton.hidden = true;
  message.textContent = "Ouverture de compta.hydria.mg…";
  try {
    // La réponse est illisible d'ici, mais elle prouve que le serveur est joignable.
    await fetch(SITE + "static/manifest.json", { mode: "no-cors", cache: "no-store", signal: AbortSignal.timeout(20000) });
    location.replace(SITE);
  } catch {
    message.textContent = "Le serveur Hydria ne répond pas. Vérifiez la connexion Internet. L'appli réessaie toutes les 15 secondes.";
    bouton.hidden = false;
    clearTimeout(ouvrir.suite);
    ouvrir.suite = setTimeout(ouvrir, 15000);
  }
}

bouton.onclick = ouvrir;
ouvrir();
