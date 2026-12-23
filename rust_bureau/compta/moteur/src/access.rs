//! Connexion aux bases Access par le pilote ODBC installé avec Office ou « Access Database Engine » 64 bits.

use std::num::NonZeroUsize;
use std::path::Path;
use std::sync::{Mutex, MutexGuard};

use chrono::{Datelike, NaiveDate, NaiveDateTime, Timelike};
use odbc_api::parameter::{InputParameter, VarWCharBox, WithDataType};
use odbc_api::sys::Timestamp;
use odbc_api::{environment, Bit, Connection, ConnectionOptions, Cursor, DataType, Nullable, ResultSetMetadata, Utf16String};
use serde_json::Value;

use crate::{Erreur, Resultat};

const PILOTE: &str = "Microsoft Access Driver (*.mdb, *.accdb)";

/// Le pilote Access supporte mal les accès simultanés dans un même programme : une base ouverte à la fois.
static VERROU: Mutex<()> = Mutex::new(());

#[derive(Debug, Clone, PartialEq)]
pub enum Valeur {
    Nul,
    Booleen(bool),
    Entier(i64),
    Reel(f64),
    Date(NaiveDateTime),
    Texte(String),
}

impl Valeur {
    pub fn est_vide(&self) -> bool {
        matches!(self, Valeur::Nul) || matches!(self, Valeur::Texte(t) if t.is_empty())
    }

    pub fn texte(&self) -> String {
        match self {
            Valeur::Nul => String::new(),
            Valeur::Booleen(b) => b.to_string(),
            Valeur::Entier(n) => n.to_string(),
            Valeur::Reel(n) => n.to_string(),
            Valeur::Date(d) => d.format("%Y-%m-%d").to_string(),
            Valeur::Texte(t) => t.clone(),
        }
    }

    pub fn nombre(&self) -> Option<f64> {
        match self {
            Valeur::Entier(n) => Some(*n as f64),
            Valeur::Reel(n) => Some(*n),
            _ => None,
        }
    }

    pub fn entier(&self) -> Option<i64> {
        self.nombre().map(|n| n as i64)
    }

    /// Même forme que l'agent : dates sans heure, textes sans espaces insécables ni bords.
    pub fn json(&self) -> Value {
        match self {
            Valeur::Nul => Value::Null,
            Valeur::Booleen(b) => (*b).into(),
            Valeur::Entier(n) => (*n).into(),
            Valeur::Reel(n) => (*n).into(),
            Valeur::Date(d) => d.format("%Y-%m-%d").to_string().into(),
            Valeur::Texte(t) => t.replace('\u{a0}', " ").trim().into(),
        }
    }

    pub fn jour(date: NaiveDate) -> Self {
        Valeur::Date(date.and_hms_opt(0, 0, 0).expect("minuit existe"))
    }

    fn parametre(&self) -> Box<dyn InputParameter> {
        match self {
            // Un texte nul est accepté par toutes les colonnes d'Access.
            Valeur::Nul => Box::new(WithDataType::new(VarWCharBox::null(), DataType::WVarchar { length: NonZeroUsize::new(1) })),
            Valeur::Booleen(b) => Box::new(Bit::from_bool(*b)),
            // Access n'a pas d'entier 64 bits.
            Valeur::Entier(n) => match i32::try_from(*n) {
                Ok(n) => Box::new(n),
                Err(_) => Box::new(*n as f64),
            },
            Valeur::Reel(n) => Box::new(*n),
            Valeur::Date(d) => Box::new(WithDataType::new(
                Timestamp {
                    year: d.year() as i16,
                    month: d.month() as u16,
                    day: d.day() as u16,
                    hour: d.hour() as u16,
                    minute: d.minute() as u16,
                    second: d.second() as u16,
                    fraction: 0,
                },
                DataType::Timestamp { precision: 0 },
            )),
            Valeur::Texte(t) => {
                let longueur = NonZeroUsize::new(t.encode_utf16().count().max(1));
                // Au-delà de 255 caractères, Access n'accepte que le type « texte long ».
                let nature = if t.encode_utf16().count() > 255 { DataType::WLongVarchar { length: longueur } } else { DataType::WVarchar { length: longueur } };
                Box::new(WithDataType::new(VarWCharBox::from_utf16_string(Utf16String::from_str(t)), nature))
            }
        }
    }
}

impl From<&str> for Valeur {
    fn from(t: &str) -> Self {
        Valeur::Texte(t.to_string())
    }
}

#[derive(Debug, Default)]
pub struct Table {
    pub colonnes: Vec<String>,
    pub lignes: Vec<Vec<Valeur>>,
}

pub struct Base {
    connexion: Connection<'static>,
    _verrou: MutexGuard<'static, ()>,
}

/// Le pilote 64 bits est-il installé ? À afficher avant toute opération sur un nouveau poste.
pub fn pilote_present() -> bool {
    environment().and_then(|e| e.drivers()).map(|d| d.iter().any(|p| p.description == PILOTE)).unwrap_or(false)
}

impl Base {
    pub fn lecture(chemin: &Path) -> Resultat<Self> {
        Self::ouvrir(chemin, true)
    }

    /// Écriture en transaction : rien n'est enregistré sans `valider`.
    pub fn ecriture(chemin: &Path) -> Resultat<Self> {
        Self::ouvrir(chemin, false)
    }

    fn ouvrir(chemin: &Path, lecture_seule: bool) -> Resultat<Self> {
        if !chemin.is_file() {
            return Err(Erreur::Introuvable(format!("Fichier Access introuvable : {}", chemin.display())));
        }
        let texte = chemin.to_string_lossy();
        if texte.contains([';', '{', '}']) {
            return Err(Erreur::Demande("Le chemin de la base contient un caractère interdit ( ; { } )".into()));
        }
        let verrou = VERROU.lock().unwrap_or_else(|e| e.into_inner());
        if !pilote_present() {
            return Err(Erreur::Interne("Pilote Access 64 bits absent : installez « Microsoft Access Database Engine » (x64)".into()));
        }
        let mut cible = format!("DRIVER={{{PILOTE}}};DBQ={texte};");
        if lecture_seule {
            cible.push_str("ReadOnly=1;");
        }
        let connexion = environment()?.connect_with_connection_string(&cible, ConnectionOptions::default())?;
        if !lecture_seule {
            connexion.set_autocommit(false)?;
        }
        Ok(Self { connexion, _verrou: verrou })
    }

    pub fn lire(&self, sql: &str, parametres: &[Valeur]) -> Resultat<Table> {
        let parametres: Vec<_> = parametres.iter().map(Valeur::parametre).collect();
        let Some(mut curseur) = self.connexion.execute(sql, parametres.as_slice(), None)? else {
            return Ok(Table::default());
        };
        let nombre = curseur.num_result_cols()? as u16;
        let mut table = Table::default();
        let mut natures = Vec::new();
        for i in 1..=nombre {
            table.colonnes.push(curseur.col_name(i)?);
            natures.push(curseur.col_data_type(i)?);
        }
        let mut tampon = Vec::new();
        while let Some(mut rang) = curseur.next_row()? {
            let mut ligne = Vec::with_capacity(natures.len());
            for (i, nature) in natures.iter().enumerate() {
                let i = i as u16 + 1;
                ligne.push(match nature {
                    DataType::Integer | DataType::SmallInt | DataType::TinyInt => {
                        let mut v = Nullable::<i32>::null();
                        rang.get_data(i, &mut v)?;
                        v.into_opt().map_or(Valeur::Nul, |n| Valeur::Entier(n.into()))
                    }
                    DataType::Bit => {
                        let mut v = Nullable::<Bit>::null();
                        rang.get_data(i, &mut v)?;
                        v.into_opt().map_or(Valeur::Nul, |b| Valeur::Booleen(b.as_bool()))
                    }
                    DataType::Double | DataType::Real | DataType::Float { .. } | DataType::Numeric { .. } | DataType::Decimal { .. } => {
                        let mut v = Nullable::<f64>::null();
                        rang.get_data(i, &mut v)?;
                        v.into_opt().map_or(Valeur::Nul, Valeur::Reel)
                    }
                    DataType::Timestamp { .. } | DataType::Date | DataType::Time { .. } => {
                        let mut v = Nullable::<Timestamp>::null();
                        rang.get_data(i, &mut v)?;
                        v.into_opt()
                            .and_then(|t| NaiveDate::from_ymd_opt(t.year.into(), t.month.into(), t.day.into())?.and_hms_opt(t.hour.into(), t.minute.into(), t.second.into()))
                            .map_or(Valeur::Nul, Valeur::Date)
                    }
                    _ => {
                        tampon.clear();
                        if rang.get_wide_text(i, &mut tampon)? { Valeur::Texte(String::from_utf16_lossy(&tampon)) } else { Valeur::Nul }
                    }
                });
            }
            table.lignes.push(ligne);
        }
        Ok(table)
    }

    /// Nombre de lignes touchées.
    pub fn executer(&self, sql: &str, parametres: &[Valeur]) -> Resultat<usize> {
        let parametres: Vec<_> = parametres.iter().map(Valeur::parametre).collect();
        let mut requete = self.connexion.prepare(sql)?;
        requete.execute(parametres.as_slice())?;
        Ok(requete.row_count()?.unwrap_or(0))
    }

    /// Identifiant de la dernière ligne insérée sur cette connexion.
    pub fn dernier_id(&self) -> Resultat<Option<i64>> {
        Ok(self.lire("SELECT @@IDENTITY", &[])?.lignes.first().and_then(|l| l[0].entier()))
    }

    pub fn valider(&self) -> Resultat<()> {
        Ok(self.connexion.commit()?)
    }
}

impl Drop for Base {
    fn drop(&mut self) {
        // ODBC refuse de fermer une connexion dont la transaction est ouverte.
        let _ = self.connexion.rollback();
    }
}

/// `?,?,?` pour une clause IN.
pub fn marques(n: usize) -> String {
    vec!["?"; n].join(",")
}

/// Bornes [début, fin[ d'un mois « AAAA-MM ».
pub fn bornes_mois(mois: &str) -> Resultat<(NaiveDate, NaiveDate)> {
    let debut = NaiveDate::parse_from_str(&format!("{}-01", mois.trim()), "%Y-%m-%d").ok().filter(|d| (2000..=2100).contains(&d.year()));
    let debut = debut.ok_or_else(|| Erreur::Demande(format!("Mois invalide : {mois} (AAAA-MM attendu)")))?;
    let fin = debut.checked_add_months(chrono::Months::new(1)).expect("date proche");
    Ok((debut, fin))
}
