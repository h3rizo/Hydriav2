//! Cerveau de la fenetre : connexion, synchronisation automatique (avec pause), conflits, reglages.
//! Portage de SyncController.kt ; l'interface (HTML) ne fait que lire `EtatUi` (evenement « etat ») et appeler les commandes.

use std::collections::VecDeque;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicI64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::Duration;

use hydria_sync_core::http::ClientHttp;
use hydria_sync_core::modeles::ErreurSync;
use hydria_sync_core::moteur::{Genre, Moteur, Rapport};
use hydria_sync_core::progression::{formater_duree, formater_octets, Phase, Progression};
use hydria_sync_core::stockage::{Config, Etat, Preferences};
use hydria_sync_core::{protection, systeme as sys_core};
use serde::Serialize;
use tauri::{AppHandle, Emitter};
use tokio::sync::Notify;

use crate::systeme::journaliser;

#[derive(Debug, Clone, Serialize)]
pub struct ConflitUi {
    pub id: String,
    pub rel_path: String,
    pub copie: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct ActiviteUi {
    pub heure: String,
    pub genre: Genre,
    pub texte: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct ProgressionUi {
    pub phase: Phase,
    pub libelle: String,
    pub pourcentage: Option<u32>,
    pub courant: Option<String>,
    pub detail: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct CompteUi {
    pub base_url: String,
    pub root: String,
    pub username: String,
    pub organisation: Option<String>,
    pub proteger: bool,
}

#[derive(Debug, Clone, Default, Serialize)]
pub struct EtatUi {
    pub version: &'static str,
    pub compte: Option<CompteUi>,
    /// Derniere configuration enregistree (pre-remplit le formulaire de connexion).
    pub memorise: Option<CompteUi>,
    pub dossier_defaut: String,
    pub connexion_en_cours: bool,
    pub en_cours: bool,
    pub derniere_synchro_ms: Option<i64>,
    pub prochaine_synchro_ms: Option<i64>,
    pub pause_jusqua_ms: Option<i64>,
    pub intervalle_minutes: u32,
    pub rapport: Option<Rapport>,
    pub conflits: Vec<ConflitUi>,
    pub activite: Vec<ActiviteUi>,
    pub message: Option<String>,
    pub progression: Option<ProgressionUi>,
    pub sombre: bool,
    /// `None` : indisponible (configuration redirigee par HYDRIA_SYNC_DIR).
    pub demarrage_windows: Option<bool>,
    pub espace_libre: Option<String>,
    pub octets_suivis: Option<String>,
    pub nb_suivis: Option<usize>,
}

impl EtatUi {
    pub fn connecte(&self) -> bool {
        self.compte.is_some()
    }
}

fn compte_ui(c: &Config) -> CompteUi {
    CompteUi { base_url: c.base_url.clone(), root: c.root.clone(), username: c.username.clone(), organisation: c.organisation.clone(), proteger: c.proteger_arborescence }
}

pub fn maintenant_ms() -> i64 {
    chrono::Utc::now().timestamp_millis()
}

pub struct Controleur {
    pub app: AppHandle,
    pub dossier_config: PathBuf,
    config: Mutex<Option<Config>>,
    prefs: Mutex<Preferences>,
    ui: Mutex<EtatUi>,
    activite: Mutex<VecDeque<ActiviteUi>>,
    client: Mutex<Option<Arc<ClientHttp>>>,
    /// Une seule synchronisation a la fois (et la resolution d'un conflit attend la fin de celle en cours).
    verrou: tokio::sync::Mutex<()>,
    /// Reveille la boucle automatique (synchroniser maintenant, intervalle ou pause changes).
    pub reveil: Notify,
    dernier_envoi_progression: AtomicI64,
    pub demarrage_disponible: bool,
}

impl Controleur {
    pub fn new(app: AppHandle, dossier_config: PathBuf) -> Arc<Self> {
        let config = Config::charger(&dossier_config);
        let prefs = Preferences::charger(&dossier_config);
        let demarrage_disponible = std::env::var("HYDRIA_SYNC_DIR").map(|v| v.trim().is_empty()).unwrap_or(true);
        let connecte = config.as_ref().is_some_and(|c| c.refresh_token.is_some());
        let ui = EtatUi {
            version: env!("CARGO_PKG_VERSION"),
            compte: if connecte { config.as_ref().map(compte_ui) } else { None },
            memorise: config.as_ref().map(compte_ui),
            dossier_defaut: hydria_sync_core::stockage::dossier_personnel().join("Hydria").to_string_lossy().into_owned(),
            intervalle_minutes: prefs.intervalle_minutes.unwrap_or(1).clamp(1, 60),
            pause_jusqua_ms: prefs.pause_jusqua.filter(|&p| p > maintenant_ms()),
            sombre: prefs.sombre.unwrap_or_else(crate::systeme::theme_sombre),
            demarrage_windows: demarrage_disponible.then(|| prefs.demarrage_windows.unwrap_or(true)),
            ..EtatUi::default()
        };
        let c = Arc::new(Controleur {
            app,
            dossier_config,
            config: Mutex::new(if connecte { config } else { None }),
            prefs: Mutex::new(prefs),
            ui: Mutex::new(ui),
            activite: Mutex::new(VecDeque::new()),
            client: Mutex::new(None),
            verrou: tokio::sync::Mutex::new(()),
            reveil: Notify::new(),
            dernier_envoi_progression: AtomicI64::new(0),
            demarrage_disponible,
        });
        c.rafraichir_conflits();
        c.rafraichir_disque();
        c
    }

    // ------------------------------------------------------------------ etat partage

    fn ui(&self) -> MutexGuard<'_, EtatUi> {
        self.ui.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn config(&self) -> Option<Config> {
        self.config.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    fn prefs(&self) -> MutexGuard<'_, Preferences> {
        self.prefs.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn etat(&self) -> EtatUi {
        let mut e = self.ui().clone();
        e.activite = self.activite.lock().unwrap_or_else(|e| e.into_inner()).iter().cloned().collect();
        e
    }

    pub fn modifier(&self, f: impl FnOnce(&mut EtatUi)) {
        f(&mut self.ui());
        self.publier();
    }

    pub fn publier(&self) {
        let _ = self.app.emit("etat", self.etat());
        crate::zone::actualiser(&self.app);
    }

    pub fn noter(&self, genre: Genre, texte: &str) {
        let prefixe = match genre {
            Genre::Recu => "[RECU]",
            Genre::Envoye => "[ENVOYE]",
            Genre::MisAJour => "[MIS A JOUR]",
            Genre::Renomme => "[RENOMME]",
            Genre::Corbeille => "[CORBEILLE]",
            Genre::Retabli => "[RETABLI]",
            Genre::Conflit => "[CONFLIT]",
            Genre::Resolu => "[RESOLU]",
            Genre::Supprime => "[SUPPRIME]",
            Genre::Avertissement => "[ATTENTION]",
            Genre::Info => "[INFO]",
        };
        journaliser(&format!("{prefixe} {texte}"));
        let ligne = ActiviteUi { heure: chrono::Local::now().format("%H:%M:%S").to_string(), genre, texte: texte.to_string() };
        let mut a = self.activite.lock().unwrap_or_else(|e| e.into_inner());
        // la meme alerte a chaque essai (serveur injoignable...) : une seule ligne, a l'heure du dernier essai
        if a.front().is_some_and(|p| p.genre == genre && p.texte == ligne.texte) {
            a.pop_front();
        }
        a.push_front(ligne);
        a.truncate(300);
    }

    fn progression(&self, p: Progression) {
        let detail = match p.phase {
            Phase::Reception if p.octets_total > 0 => {
                let mut d = format!("{} sur {}", formater_octets(p.octets_faits), formater_octets(p.octets_total));
                if let Some(v) = p.vitesse() {
                    d += &format!(" · {}/s", formater_octets(v as u64));
                }
                if let Some(r) = p.restant_secondes() {
                    d += &format!(" · reste {}", formater_duree(r));
                }
                Some(d)
            }
            _ => None,
        };
        let ui = ProgressionUi { phase: p.phase, libelle: p.libelle(), pourcentage: p.pourcentage(), courant: p.courant.clone(), detail };
        self.ui().progression = Some(ui);
        // l'interface est rafraichie au plus 5 fois par seconde pendant un transfert
        let maintenant = maintenant_ms();
        if maintenant - self.dernier_envoi_progression.load(Ordering::Relaxed) >= 200 {
            self.dernier_envoi_progression.store(maintenant, Ordering::Relaxed);
            self.publier();
        }
    }

    pub fn rafraichir_conflits(&self) {
        let Some(c) = self.config() else {
            self.ui().conflits.clear();
            return;
        };
        let etat = Etat::lire(Path::new(&c.root));
        let octets: u64 = etat.fichiers.values().map(|f| f.taille.max(0) as u64).sum();
        {
            let mut ui = self.ui();
            ui.nb_suivis = Some(etat.fichiers.len());
            ui.octets_suivis = Some(formater_octets(octets));
        }
        let mut conflits: Vec<ConflitUi> = etat
            .fichiers
            .values()
            .filter(|f| f.conflit)
            .map(|f| ConflitUi { id: f.id.clone(), rel_path: f.rel_path.clone(), copie: f.conflit_copie.clone() })
            .collect();
        conflits.sort_by(|a, b| a.rel_path.cmp(&b.rel_path));
        self.ui().conflits = conflits;
    }

    fn rafraichir_disque(&self) {
        let libre = self.config().and_then(|c| sys_core::espace_libre(Path::new(&c.root))).map(formater_octets);
        self.ui().espace_libre = libre;
    }

    pub fn en_pause(&self) -> bool {
        self.ui().pause_jusqua_ms.is_some_and(|p| p > maintenant_ms())
    }

    // ------------------------------------------------------------------ connexion

    fn creer_client(&self, config: &Config) -> Result<Arc<ClientHttp>, ErreurSync> {
        let dossier = self.dossier_config.clone();
        let base = config.clone();
        let client = ClientHttp::new(
            &config.base_url,
            config.refresh_token.clone(),
            Box::new(move |paire| {
                // relit la configuration du disque : un reglage modifie entre-temps n'est pas perdu
                let mut c = Config::charger(&dossier).unwrap_or_else(|| base.clone());
                c.refresh_token = Some(paire.refresh_token.clone());
                c.enregistrer(&dossier).map_err(|e| e.to_string())
            }),
        )?;
        Ok(Arc::new(client))
    }

    fn client_courant(&self, config: &Config) -> Result<Arc<ClientHttp>, ErreurSync> {
        let mut garde = self.client.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(c) = garde.as_ref() {
            return Ok(c.clone());
        }
        let c = self.creer_client(config)?;
        *garde = Some(c.clone());
        Ok(c)
    }

    pub async fn se_connecter(self: &Arc<Self>, url: String, dossier: String, utilisateur: String, mot_de_passe: String, organisation: Option<String>) {
        let adresse = url.trim().trim_end_matches('/').to_string();
        let dossier = dossier.trim().to_string();
        let utilisateur = utilisateur.trim().to_string();
        if adresse.is_empty() || dossier.is_empty() || utilisateur.is_empty() || mot_de_passe.is_empty() {
            self.modifier(|e| e.message = Some("Renseignez le serveur, le dossier, l'identifiant et le mot de passe.".into()));
            return;
        }
        self.modifier(|e| {
            e.connexion_en_cours = true;
            e.message = None;
        });
        let existante = Config::charger(&self.dossier_config);
        let poste = std::env::var("COMPUTERNAME").unwrap_or_else(|_| "PC".into());
        let mut config = existante
            .filter(|c| c.base_url == adresse && c.username == utilisateur)
            .unwrap_or_else(|| Config::nouvelle(&adresse, &dossier, &utilisateur, &poste));
        config.root = dossier;
        config.organisation = organisation.map(|o| o.trim().to_string()).filter(|o| !o.is_empty());

        let resultat = async {
            let client = ClientHttp::new(&adresse, None, Box::new(|_| Ok(())))?;
            let paire = client.connecter(&utilisateur, &mot_de_passe, &config.device_id, &config.device_label).await?;
            Ok::<_, ErreurSync>(paire)
        }
        .await;
        match resultat {
            Ok(paire) => {
                config.refresh_token = Some(paire.refresh_token);
                if let Err(e) = config.enregistrer(&self.dossier_config) {
                    journaliser(&format!("[ERREUR] enregistrement de la configuration : {e}"));
                    self.modifier(|u| {
                        u.connexion_en_cours = false;
                        u.message = Some(format!("Connexion réussie mais la configuration n'a pas pu être enregistrée : {e}"));
                    });
                    return;
                }
                *self.client.lock().unwrap_or_else(|e| e.into_inner()) = None;
                *self.config.lock().unwrap_or_else(|e| e.into_inner()) = Some(config.clone());
                self.activite.lock().unwrap_or_else(|e| e.into_inner()).clear();
                self.noter(Genre::Info, &format!("Connecté en tant que {utilisateur}."));
                self.rafraichir_conflits();
                self.rafraichir_disque();
                self.modifier(|u| {
                    u.connexion_en_cours = false;
                    u.compte = Some(compte_ui(&config));
                    u.memorise = Some(compte_ui(&config));
                    u.rapport = None;
                    u.message = None;
                });
                self.reveil.notify_one(); // premiere synchronisation tout de suite
            }
            Err(e) => {
                let texte = match e {
                    ErreurSync::Authentification(m) => format!("Connexion refusée : {m}"),
                    autre => autre.to_string(),
                };
                self.modifier(|u| {
                    u.connexion_en_cours = false;
                    u.message = Some(texte);
                });
            }
        }
    }

    /// Efface le jeton du disque ; renvoie l'erreur eventuelle au lieu de la lever.
    fn oublier_jeton(&self) -> Option<String> {
        let mut c = Config::charger(&self.dossier_config)?;
        c.refresh_token = None;
        c.enregistrer(&self.dossier_config).err().map(|e| {
            journaliser(&format!("[ERREUR] effacement du jeton : {e}"));
            e.to_string()
        })
    }

    pub fn deconnecter(self: &Arc<Self>) {
        // se deconnecter rend le dossier a l'utilisateur : il pourra le deplacer ou le supprimer librement
        if let Some(c) = self.config() {
            self.lever_protection_en_fond(PathBuf::from(c.root), "Déconnexion");
        }
        *self.client.lock().unwrap_or_else(|e| e.into_inner()) = None;
        *self.config.lock().unwrap_or_else(|e| e.into_inner()) = None;
        let erreur = self.oublier_jeton();
        self.modifier(|u| {
            u.compte = None;
            u.rapport = None;
            u.conflits.clear();
            u.progression = None;
            u.message = erreur.map(|e| format!("Déconnecté, mais le jeton enregistré n'a pas pu être effacé : {e}"));
        });
    }

    fn lever_protection_en_fond(self: &Arc<Self>, racine: PathBuf, motif: &'static str) {
        let moi = self.clone();
        tauri::async_runtime::spawn(async move {
            let _garde = moi.verrou.lock().await;
            let r = racine.clone();
            let leves = tauri::async_runtime::spawn_blocking(move || {
                let n = protection::lever_tout(&r);
                let (mut etat, _) = Etat::charger(&r);
                if etat.protection {
                    etat.protection = false;
                    let _ = etat.enregistrer(&r);
                }
                n
            })
            .await
            .unwrap_or(0);
            moi.noter(Genre::Info, &format!("{motif} : {leves} dossier(s) déverrouillé(s)."));
            moi.publier();
        });
    }

    // ------------------------------------------------------------------ reglages

    pub fn basculer_protection(self: &Arc<Self>, actif: bool) {
        let Some(mut c) = self.config() else { return };
        c.proteger_arborescence = actif;
        if let Some(mut disque) = Config::charger(&self.dossier_config) {
            disque.proteger_arborescence = actif;
            if let Err(e) = disque.enregistrer(&self.dossier_config) {
                self.modifier(|u| u.message = Some(format!("Réglage non enregistré : {e}")));
                return;
            }
        }
        *self.config.lock().unwrap_or_else(|e| e.into_inner()) = Some(c.clone());
        self.modifier(|u| u.compte = Some(compte_ui(&c)));
        if actif {
            self.noter(Genre::Info, "Protection de l'arborescence activée.");
            self.reveil.notify_one();
        } else {
            self.lever_protection_en_fond(PathBuf::from(&c.root), "Protection de l'arborescence désactivée");
        }
    }

    fn enregistrer_prefs(&self) {
        let p = self.prefs().clone();
        if let Err(e) = p.enregistrer(&self.dossier_config) {
            journaliser(&format!("[ERREUR] enregistrement de preferences.json : {e}"));
        }
    }

    pub fn choisir_intervalle(&self, minutes: u32) {
        let m = minutes.clamp(1, 60);
        self.prefs().intervalle_minutes = Some(m);
        self.enregistrer_prefs();
        self.modifier(|u| u.intervalle_minutes = m);
        self.reveil.notify_one();
    }

    /// `None` : reprendre ; sinon pause de `minutes`.
    pub fn pause(&self, minutes: Option<u32>) {
        let jusqua = minutes.map(|m| maintenant_ms() + i64::from(m) * 60_000);
        self.prefs().pause_jusqua = jusqua;
        self.enregistrer_prefs();
        match minutes {
            Some(m) => self.noter(Genre::Info, &format!("Synchronisation en pause ({}).", formater_duree(u64::from(m) * 60))),
            None => self.noter(Genre::Info, "Synchronisation reprise."),
        }
        self.modifier(|u| u.pause_jusqua_ms = jusqua);
        self.reveil.notify_one();
    }

    pub fn basculer_theme(&self) {
        let sombre = !self.ui().sombre;
        self.prefs().sombre = Some(sombre);
        self.enregistrer_prefs();
        self.modifier(|u| u.sombre = sombre);
    }

    pub fn regler_demarrage(&self, actif: bool) {
        if !self.demarrage_disponible {
            return;
        }
        self.prefs().demarrage_windows = Some(actif);
        self.enregistrer_prefs();
        self.appliquer_demarrage();
        self.modifier(|u| u.demarrage_windows = Some(actif));
    }

    /// Reecrit l'entree a chaque lancement : suit l'application si elle a ete deplacee ou reinstallee.
    pub fn appliquer_demarrage(&self) {
        if !self.demarrage_disponible {
            return;
        }
        let actif = self.prefs().demarrage_windows.unwrap_or(true);
        let r = if actif {
            std::env::current_exe().map_err(|e| e.to_string()).and_then(|exe| crate::systeme::activer_demarrage(&exe))
        } else {
            crate::systeme::desactiver_demarrage()
        };
        if let Err(e) = r {
            journaliser(&format!("[ERREUR] démarrage avec Windows : {e}"));
        }
    }

    pub fn effacer_message(&self) {
        self.modifier(|u| u.message = None);
    }

    // ------------------------------------------------------------------ synchronisation

    /// Boucle de la synchronisation automatique : une passe, puis attente de l'intervalle (ou d'un reveil).
    pub async fn boucle(self: Arc<Self>) {
        loop {
            let pause = self.ui().pause_jusqua_ms.filter(|&p| p > maintenant_ms());
            if pause.is_none() && self.ui().pause_jusqua_ms.is_some() {
                // la pause est terminee
                self.prefs().pause_jusqua = None;
                self.enregistrer_prefs();
                self.modifier(|u| u.pause_jusqua_ms = None);
            }
            if self.ui().connecte() && pause.is_none() {
                self.synchroniser().await;
            }
            let attente_ms = match pause {
                Some(p) => (p - maintenant_ms()).max(1000),
                None => i64::from(self.ui().intervalle_minutes) * 60_000,
            };
            let prochaine = (self.ui().connecte() && pause.is_none()).then(|| maintenant_ms() + attente_ms);
            self.modifier(|u| u.prochaine_synchro_ms = prochaine);
            tokio::select! {
                _ = tokio::time::sleep(Duration::from_millis(attente_ms as u64)) => {}
                _ = self.reveil.notified() => {}
            }
        }
    }

    pub async fn synchroniser(self: &Arc<Self>) {
        let Ok(_garde) = self.verrou.try_lock() else { return }; // une synchronisation est deja en cours
        self.executer().await;
    }

    async fn executer(self: &Arc<Self>) {
        let Some(config) = self.config() else { return };
        self.modifier(|u| {
            u.en_cours = true;
            u.message = None;
        });
        let client = match self.client_courant(&config) {
            Ok(c) => c,
            Err(e) => {
                self.modifier(|u| {
                    u.en_cours = false;
                    u.message = Some(e.to_string());
                });
                return;
            }
        };
        let moi_p = self.clone();
        let moi_j = self.clone();
        let resultat = Moteur::new(&*client, config.clone())
            .avec_progression(move |p| moi_p.progression(p))
            .avec_journal(move |g, t| moi_j.noter(g, t))
            .synchroniser()
            .await;
        if let Some(e) = client.persistance_echouee.lock().unwrap_or_else(|e| e.into_inner()).take() {
            self.noter(Genre::Avertissement, &format!("Le jeton renouvelé n'a pas pu être enregistré ({e})."));
        }
        match resultat {
            Ok(rapport) => {
                journaliser(&format!("[INFO] {}", rapport.resume()));
                let conflits_avant = self.ui().conflits.len();
                self.rafraichir_conflits();
                self.rafraichir_disque();
                let conflits = self.ui().conflits.len();
                self.modifier(|u| {
                    u.en_cours = false;
                    u.derniere_synchro_ms = Some(maintenant_ms());
                    u.rapport = Some(rapport);
                });
                if conflits > conflits_avant {
                    crate::zone::notifier(&self.app, &format!("{conflits} conflit(s) à résoudre"));
                }
            }
            Err(ErreurSync::Authentification(m)) => {
                journaliser(&format!("[ERREUR] authentification refusée : {m}"));
                self.noter(Genre::Avertissement, &format!("Session expirée : {m}"));
                *self.client.lock().unwrap_or_else(|e| e.into_inner()) = None;
                *self.config.lock().unwrap_or_else(|e| e.into_inner()) = None;
                self.oublier_jeton();
                self.modifier(|u| {
                    u.en_cours = false;
                    u.compte = None;
                    u.message = Some(if m.is_empty() { "Session expirée : reconnectez-vous.".into() } else { m.clone() });
                });
                crate::zone::notifier(&self.app, "Session expirée : reconnectez-vous à Hydria Sync.");
            }
            Err(e) => {
                let texte = e.to_string();
                journaliser(&format!("[ERREUR] synchronisation : {texte}"));
                self.noter(Genre::Avertissement, &texte);
                self.modifier(|u| {
                    u.en_cours = false;
                    u.message = Some(texte);
                });
            }
        }
        self.modifier(|u| u.progression = None);
    }

    // ------------------------------------------------------------------ conflits

    /// Garder ma version : on supprime la copie du serveur, la synchronisation envoie ma version par-dessus.
    pub async fn garder_ma_version(self: &Arc<Self>, id: String) {
        self.resoudre(id, |racine, s| {
            if let Some(copie) = &s.conflit_copie {
                let p = copie.split('/').fold(racine.to_path_buf(), |p, seg| p.join(seg));
                std::fs::remove_file(p).or_else(|e| if e.kind() == std::io::ErrorKind::NotFound { Ok(()) } else { Err(e) })?;
            }
            Ok(format!("version locale conservée pour {}", s.rel_path))
        })
        .await;
    }

    /// Prendre celle du serveur : la copie remplace mon fichier, la synchronisation s'aligne sans rien envoyer.
    pub async fn prendre_version_serveur(self: &Arc<Self>, id: String) {
        self.resoudre(id, |racine, s| {
            let chemin = |rel: &str| rel.split('/').fold(racine.to_path_buf(), |p, seg| p.join(seg));
            if let Some(copie) = &s.conflit_copie {
                let c = chemin(copie);
                if c.exists() {
                    std::fs::rename(&c, chemin(&s.rel_path))?;
                }
            }
            Ok(format!("version du serveur adoptée pour {}", s.rel_path))
        })
        .await;
    }

    async fn resoudre(
        self: &Arc<Self>,
        id: String,
        action: impl FnOnce(&Path, &hydria_sync_core::stockage::FichierSuivi) -> std::io::Result<String>,
    ) {
        let Some(c) = self.config() else { return };
        let _garde = self.verrou.lock().await;
        let racine = PathBuf::from(&c.root);
        let Some(suivi) = Etat::lire(&racine).fichiers.get(&id).cloned() else { return };
        match action(&racine, &suivi) {
            Ok(texte) => self.noter(Genre::Resolu, &format!("Conflit : {texte}.")),
            Err(e) => {
                self.modifier(|u| u.message = Some(format!("Impossible de résoudre le conflit : {e}")));
                return;
            }
        }
        self.executer().await;
    }

    // ------------------------------------------------------------------ dossiers

    pub fn chemin_absolu(&self, rel: Option<&str>) -> Option<PathBuf> {
        let c = self.config()?;
        let racine = PathBuf::from(&c.root);
        Some(match rel {
            Some(r) => r.split('/').filter(|s| !s.is_empty()).fold(racine, |p, s| p.join(s)),
            None => racine,
        })
    }
}
