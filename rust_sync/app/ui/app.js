// Interface de Hydria Sync : lit l'etat publie par le Rust (evenement « etat ») et appelle les commandes.
const { invoke } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;
const $ = id => document.getElementById(id);
const nombre = n => Number(n || 0).toLocaleString('fr-FR');
const pluriel = (n, un, plusieurs) => `${nombre(n)} ${n > 1 ? plusieurs : un}`;
let etat = null;
let ecranCourant = null;
let onglet = 'activite';

function echapper(t) {
  return String(t ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function heure(ms) {
  const d = new Date(ms);
  return d.toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' });
}
function depuis(ms) {
  const s = Math.round((Date.now() - ms) / 1000);
  if (s < 45) return "à l'instant";
  const m = Math.round(s / 60);
  if (m < 60) return `il y a ${m} min`;
  return `à ${heure(ms)}`;
}
function dans(ms) {
  const s = Math.max(0, Math.round((ms - Date.now()) / 1000));
  if (s < 50) return "dans moins d'une minute";
  const m = Math.round(s / 60);
  if (m < 60) return `dans ${m} min`;
  return `à ${heure(ms)}`;
}
/** « Territoire/…/Ouvrage A/Dossier technique/Fiche.xlsx » -> { nom, dossier } */
function decouper(rel) {
  const i = rel.lastIndexOf('/');
  return i < 0 ? { nom: rel, dossier: '' } : { nom: rel.slice(i + 1), dossier: rel.slice(0, i) };
}

// ------------------------------------------------------------------ rendu

function afficher(e) {
  etat = e;
  document.body.classList.toggle('sombre', !!e.sombre);
  for (const id of ['btn-theme', 'btn-theme-connexion']) $(id).innerHTML = `<span class="ico">${icone(e.sombre ? 'soleil' : 'lune')}</span>`;
  const connecte = !!e.compte;
  const ecran = connecte ? 'principal' : 'connexion';
  $('ecran-connexion').hidden = connecte;
  $('ecran-principal').hidden = !connecte;
  if (ecran !== ecranCourant) {
    ecranCourant = ecran;
    if (!connecte) preremplir(e);
  }
  if (connecte) afficherPrincipal(e); else afficherConnexion(e);
}

function preremplir(e) {
  const m = e.memorise;
  $('c-url').value = m?.base_url || 'https://www.hydria.mg';
  $('c-dossier').value = m?.root || e.dossier_defaut;
  $('c-utilisateur').value = m?.username || '';
  $('c-org').value = m?.organisation || '';
  $('c-mdp').value = '';
  (m?.username ? $('c-mdp') : $('c-utilisateur')).focus();
}

function afficherConnexion(e) {
  $('c-erreur').hidden = !e.message;
  $('c-erreur').textContent = e.message || '';
  const b = $('btn-connexion');
  b.disabled = e.connexion_en_cours;
  b.querySelector('.texte').innerHTML = e.connexion_en_cours ? '<span class="roue"></span> Connexion…' : 'Se connecter';
}

function titreEtat(e) {
  const r = e.rapport;
  const pause = e.pause_jusqua_ms && e.pause_jusqua_ms > Date.now();
  if (e.en_cours) return ['Synchronisation en cours…', 'cours', 'sync'];
  if (e.message) return ['Synchronisation interrompue', 'erreur', 'erreur'];
  if (e.conflits.length) return [`${pluriel(e.conflits.length, 'conflit', 'conflits')} à résoudre`, 'attention', 'attention'];
  if (r && r.erreurs.length) return [`Terminée avec ${pluriel(r.erreurs.length, 'erreur', 'erreurs')}`, 'erreur', 'erreur'];
  if (pause) return ['Synchronisation en pause', '', 'pause'];
  if (!e.derniere_synchro_ms) return ['Pas encore synchronisé', '', 'sync'];
  return ['Tout est à jour', 'ok', 'ok'];
}

function afficherPrincipal(e) {
  const c = e.compte;
  $('p-compte').textContent = `${c.username} · ${c.base_url.replace(/^https?:\/\//, '')} · ${c.root}`;
  $('bandeau-message').hidden = !e.message;
  $('bandeau-message').querySelector('.texte').textContent = e.message || '';
  const alerte = e.rapport?.alerte_etat;
  $('bandeau-etat').hidden = !alerte;
  $('bandeau-etat').querySelector('.texte').textContent = alerte || '';

  const [titre, classe, ico] = titreEtat(e);
  $('titre-etat').textContent = titre;
  const p = $('pastille');
  p.className = 'pastille ' + classe;
  p.innerHTML = `<span class="ico">${icone(ico)}</span>`;
  $('sous-titre-etat').textContent = sousTitre(e);

  const prog = e.en_cours ? e.progression : null;
  $('progression').hidden = !prog;
  if (prog) {
    const barre = $('progression-rempli').parentElement;
    barre.classList.toggle('indetermine', prog.pourcentage == null);
    $('progression-rempli').style.width = (prog.pourcentage ?? 0) + '%';
    $('progression-libelle').textContent = prog.libelle;
    $('progression-courant').textContent = prog.courant ? '· ' + prog.courant : '';
    $('progression-detail').textContent = prog.detail || '';
  }
  $('btn-sync').disabled = e.en_cours;
  const pause = e.pause_jusqua_ms && e.pause_jusqua_ms > Date.now();
  $('btn-pause').querySelector('.texte').textContent = pause ? 'Reprendre' : 'Pause';
  $('btn-pause').querySelector('.ico').innerHTML = icone(pause ? 'lecture' : 'pause');

  const r = e.rapport;
  $('ch-suivis').textContent = e.nb_suivis != null ? `${nombre(e.nb_suivis)} · ${e.octets_suivis || ''}` : '–';
  $('ch-dernier').textContent = r ? resume(r) : '–';
  $('ch-disque').textContent = e.espace_libre || '–';
  $('ch-protection').textContent = c.proteger ? 'Active' : 'Désactivée';

  const nConflits = e.conflits.length;
  $('n-conflits').textContent = nConflits || '';
  $('n-conflits').className = 'compteur' + (nConflits ? ' chaud' : '');
  const nErreurs = r ? r.erreurs.length : 0;
  const nVerifier = nErreurs + (r ? r.ignores.length : 0);
  $('n-verifier').textContent = nVerifier || '';
  $('n-verifier').className = 'compteur' + (nErreurs ? ' rouge' : '');

  if (onglet === 'activite') rendreActivite(e);
  if (onglet === 'conflits') rendreConflits(e);
  if (onglet === 'verifier') rendreVerifier(e);
  rendreReglages(e);
}

function sousTitre(e) {
  const morceaux = [];
  if (e.derniere_synchro_ms) morceaux.push(`Dernière synchronisation ${depuis(e.derniere_synchro_ms)}`);
  const pause = e.pause_jusqua_ms && e.pause_jusqua_ms > Date.now();
  if (pause) morceaux.push(`reprise automatique ${dans(e.pause_jusqua_ms)}`);
  else if (!e.en_cours && e.prochaine_synchro_ms) morceaux.push(`prochaine ${dans(e.prochaine_synchro_ms)}`);
  return morceaux.join(' · ') || 'La synchronisation démarre…';
}

function resume(r) {
  const parties = [];
  if (r.telecharges) parties.push(`↓ ${nombre(r.telecharges)}`);
  if (r.envoyes + r.mis_a_jour) parties.push(`↑ ${nombre(r.envoyes + r.mis_a_jour)}`);
  if (r.retablis) parties.push(`↩ ${nombre(r.retablis)}`);
  if (r.corbeille) parties.push(`corbeille ${nombre(r.corbeille)}`);
  return parties.length ? parties.join('  ') : 'rien de nouveau';
}

const CLIQUABLES = new Set(['recu', 'envoye', 'mis_a_jour', 'renomme', 'retabli', 'conflit', 'resolu']);
function cheminDeLigne(a) {
  let t = a.texte;
  if (t.includes(' → ')) t = t.split(' → ').pop();
  return t.replace(/ \((version du serveur adoptée|version locale conservée)\)$/, '');
}

function rendreActivite(e) {
  const ul = $('liste-activite');
  if (!e.activite.length) {
    ul.innerHTML = `<li class="vide"><div><span class="ico">${icone('sync')}</span><p>L'activité de la synchronisation s'affichera ici.</p></div></li>`;
    return;
  }
  ul.innerHTML = e.activite.slice(0, 200).map((a, i) => {
    const chemin = CLIQUABLES.has(a.genre) && a.genre !== 'supprime';
    const libre = !chemin;
    const { nom, dossier } = decouper(chemin ? cheminDeLigne(a) : a.texte);
    const corps = libre
      ? `<div class="contenu texte-libre">${echapper(a.texte)}</div>`
      : `<div class="contenu"><div class="nom">${echapper(nom)}</div><div class="chemin"><bdi>${echapper(dossier)}</bdi></div></div>`;
    return `<li class="${a.genre}${chemin ? ' cliquable' : ''}" data-i="${i}" title="${chemin ? 'Afficher dans l\'Explorateur' : ''}"><span class="ico">${icone(a.genre)}</span>${corps}<span class="heure">${a.heure}</span></li>`;
  }).join('');
}

function rendreConflits(e) {
  const ul = $('liste-conflits');
  if (!e.conflits.length) {
    ul.innerHTML = `<li class="vide"><div><span class="ico">${icone('vide')}</span><p>Aucun conflit.</p></div></li>`;
    return;
  }
  ul.innerHTML = '<li class="discret">Ces fichiers ont été modifiés ici ET sur Hydria. Votre version n\'a pas été touchée ; celle du serveur est enregistrée à côté.</li>' +
    e.conflits.map(c => {
      const { nom, dossier } = decouper(c.rel_path);
      return `<li class="conflit-carte conflit"><span class="ico">${icone('conflit')}</span>
        <div class="contenu"><div class="nom">${echapper(nom)}</div><div class="chemin"><bdi>${echapper(dossier)}</bdi></div></div>
        <div class="boutons">
          <button class="secondaire" data-action="montrer" data-rel="${echapper(c.rel_path)}">Comparer</button>
          <button class="secondaire" data-action="prendre" data-id="${c.id}">Prendre celle du serveur</button>
          <button class="principal" data-action="garder" data-id="${c.id}">Garder ma version</button>
        </div></li>`;
    }).join('');
}

function rendreVerifier(e) {
  const ul = $('liste-verifier');
  const r = e.rapport;
  if (!r || (!r.erreurs.length && !r.ignores.length)) {
    ul.innerHTML = `<li class="vide"><div><span class="ico">${icone('vide')}</span><p>Rien à vérifier.</p></div></li>`;
    return;
  }
  const ligne = (t, genre, classe) => {
    const rel = t.split(' : ')[0];
    const cliquable = rel.includes('/');
    return `<li class="${classe}${cliquable ? ' cliquable' : ''}" ${cliquable ? `data-rel="${echapper(rel)}" title="Afficher dans l'Explorateur"` : ''}><span class="ico">${icone(genre)}</span><div class="contenu texte-libre">${echapper(t)}</div></li>`;
  };
  ul.innerHTML =
    (r.erreurs.length ? '<li class="titre-groupe">Erreurs</li>' + r.erreurs.map(t => ligne(t, 'erreur', 'erreur-l')).join('') : '') +
    (r.ignores.length ? '<li class="titre-groupe">Non synchronisés</li>' + r.ignores.map(t => ligne(t, 'ignore', '')).join('') : '');
}

function rendreReglages(e) {
  document.querySelectorAll('#puces-intervalle button').forEach(b => b.classList.toggle('actif', Number(b.dataset.min) === e.intervalle_minutes));
  $('reglage-demarrage').hidden = e.demarrage_windows == null;
  $('i-demarrage').checked = !!e.demarrage_windows;
  $('i-protection').checked = !!e.compte.proteger;
  $('i-sombre').checked = !!e.sombre;
  $('r-dossier').textContent = e.compte.root;
  $('r-compte').textContent = `${e.compte.username} sur ${e.compte.base_url}`;
  $('r-version').textContent = `Hydria Sync ${e.version}`;
}

// ------------------------------------------------------------------ actions

$('form-connexion').addEventListener('submit', ev => {
  ev.preventDefault();
  invoke('connexion', {
    url: $('c-url').value, dossier: $('c-dossier').value, utilisateur: $('c-utilisateur').value,
    motDePasse: $('c-mdp').value, organisation: $('c-org').value || null,
  });
});
$('btn-parcourir').addEventListener('click', async () => {
  const choix = await invoke('choisir_dossier', { actuel: $('c-dossier').value });
  if (choix) $('c-dossier').value = choix;
});
$('btn-voir-mdp').addEventListener('click', () => {
  const champ = $('c-mdp');
  champ.type = champ.type === 'password' ? 'text' : 'password';
});
for (const id of ['btn-theme', 'btn-theme-connexion']) $(id).addEventListener('click', () => invoke('theme'));
$('btn-dossier').addEventListener('click', () => invoke('ouvrir_dossier', { rel: null }));
$('r-btn-dossier').addEventListener('click', () => invoke('ouvrir_dossier', { rel: null }));
$('btn-sync').addEventListener('click', () => invoke('synchroniser'));
$('btn-fermer-message').addEventListener('click', () => invoke('effacer_message'));
$('btn-journal').addEventListener('click', () => invoke('ouvrir_journal'));
$('btn-deconnexion').addEventListener('click', () => invoke('deconnexion'));
$('btn-pause').addEventListener('click', ev => {
  ev.stopPropagation();
  if (etat?.pause_jusqua_ms && etat.pause_jusqua_ms > Date.now()) { invoke('pause', { minutes: null }); return; }
  $('menu-pause').hidden = !$('menu-pause').hidden;
});
document.addEventListener('click', () => { $('menu-pause').hidden = true; });
$('menu-pause').addEventListener('click', ev => {
  const b = ev.target.closest('button[data-pause]');
  if (!b) return;
  let minutes = Number(b.dataset.pause);
  if (b.dataset.pause === 'demain') {
    const demain = new Date(); demain.setDate(demain.getDate() + 1); demain.setHours(7, 0, 0, 0);
    minutes = Math.ceil((demain - Date.now()) / 60000);
  }
  invoke('pause', { minutes });
});
$('puces-intervalle').addEventListener('click', ev => {
  const b = ev.target.closest('button[data-min]');
  if (b) invoke('intervalle', { minutes: Number(b.dataset.min) });
});
$('i-demarrage').addEventListener('change', ev => invoke('demarrage', { actif: ev.target.checked }));
$('i-protection').addEventListener('change', ev => invoke('protection', { actif: ev.target.checked }));
$('i-sombre').addEventListener('change', () => invoke('theme'));

$('onglets').addEventListener('click', ev => {
  const b = ev.target.closest('button[data-onglet]');
  if (!b) return;
  onglet = b.dataset.onglet;
  document.querySelectorAll('#onglets button').forEach(x => x.classList.toggle('actif', x === b));
  for (const v of ['activite', 'conflits', 'verifier', 'reglages']) $('vue-' + v).hidden = v !== onglet;
  if (etat) afficher(etat);
});
$('liste-activite').addEventListener('click', ev => {
  const li = ev.target.closest('li.cliquable');
  if (!li || !etat) return;
  invoke('montrer', { rel: cheminDeLigne(etat.activite[Number(li.dataset.i)]) });
});
$('liste-verifier').addEventListener('click', ev => {
  const li = ev.target.closest('li.cliquable');
  if (li) invoke('montrer', { rel: li.dataset.rel });
});
$('liste-conflits').addEventListener('click', ev => {
  const b = ev.target.closest('button[data-action]');
  if (!b) return;
  if (b.dataset.action === 'montrer') invoke('montrer', { rel: b.dataset.rel });
  const nom = b.closest('li')?.querySelector('.nom')?.textContent || '';
  if (b.dataset.action === 'garder') invoke('garder', { id: b.dataset.id, nom });
  if (b.dataset.action === 'prendre') invoke('prendre', { id: b.dataset.id, nom });
});
document.addEventListener('keydown', ev => {
  if (ev.key === 'F5') { ev.preventDefault(); if (etat?.compte) invoke('synchroniser'); }
});

listen('etat', ev => afficher(ev.payload));
invoke('etat').then(afficher);
// les durees relatives (« il y a 2 min », « prochaine dans 4 min ») avancent seules
setInterval(() => { if (etat?.compte) $('sous-titre-etat').textContent = sousTitre(etat); }, 15000);
