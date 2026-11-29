//! Avancement d'une synchronisation, publie par le moteur a chaque fichier.

use serde::Serialize;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Phase {
    Preparation,
    Reception,
    Envoi,
}

/// Valeur immuable lue par l'interface (fenetre, info-bulle). Le total de la reception est connu des le debut
/// (le moteur lit d'abord toute la liste des changements) ; celui de l'envoi ne l'est pas.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Progression {
    pub phase: Phase,
    pub fait: usize,
    pub total: usize,
    pub octets_faits: u64,
    pub octets_total: u64,
    pub courant: Option<String>,
    pub debut_ms: i64,
    pub maintenant_ms: i64,
    pub envoyes: usize,
}

impl Progression {
    /// 0..1 pendant la reception, `None` sans total.
    pub fn fraction(&self) -> Option<f64> {
        (self.phase == Phase::Reception && self.octets_total > 0).then(|| (self.octets_faits as f64 / self.octets_total as f64).clamp(0.0, 1.0))
    }

    pub fn pourcentage(&self) -> Option<u32> {
        self.fraction().map(|f| (f * 100.0) as u32)
    }

    /// Octets par seconde depuis le debut de la reception.
    pub fn vitesse(&self) -> Option<f64> {
        let ecoule = (self.maintenant_ms - self.debut_ms) as f64 / 1000.0;
        (self.phase == Phase::Reception && self.octets_faits > 0 && ecoule >= 3.0).then(|| self.octets_faits as f64 / ecoule)
    }

    /// Temps restant estime ; `None` tant qu'on manque de recul.
    pub fn restant_secondes(&self) -> Option<u64> {
        let v = self.vitesse()?;
        Some((self.octets_total.saturating_sub(self.octets_faits) as f64 / v) as u64)
    }

    /// Texte court (info-bulle, ligne de la fenetre).
    pub fn libelle(&self) -> String {
        match self.phase {
            Phase::Preparation => "Recherche des changements…".to_string(),
            Phase::Reception if self.total == 0 => "Réception…".to_string(),
            Phase::Reception => format!("Réception : {} sur {} fichiers ({} %)", self.fait, self.total, self.pourcentage().unwrap_or(0)),
            Phase::Envoi => format!("Envoi : {} fichier{}", self.envoyes, if self.envoyes > 1 { "s" } else { "" }),
        }
    }
}

/// « 657 Mo », « 1,4 Go », « 12 Ko » : unites 1024, virgule decimale.
pub fn formater_octets(octets: u64) -> String {
    let unites = ["octets", "Ko", "Mo", "Go", "To"];
    let mut valeur = octets as f64;
    let mut i = 0;
    while valeur >= 1024.0 && i < unites.len() - 1 {
        valeur /= 1024.0;
        i += 1;
    }
    if i == 0 {
        return format!("{octets} octets");
    }
    let texte = if valeur < 10.0 { format!("{valeur:.1}") } else { format!("{valeur:.0}") };
    format!("{} {}", texte.replace('.', ","), unites[i])
}

/// « 12 min », « 1 h 05 », « moins d'une minute ».
pub fn formater_duree(secondes: u64) -> String {
    if secondes < 60 {
        "moins d'une minute".to_string()
    } else if secondes < 3600 {
        format!("{} min", (secondes + 30) / 60)
    } else {
        format!("{} h {:02}", secondes / 3600, (secondes % 3600) / 60)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn formats() {
        assert_eq!(formater_octets(500), "500 octets");
        assert_eq!(formater_octets(12 * 1024), "12 Ko");
        assert_eq!(formater_octets(1_468_006), "1,4 Mo");
        assert_eq!(formater_duree(30), "moins d'une minute");
        assert_eq!(formater_duree(12 * 60 + 10), "12 min");
        assert_eq!(formater_duree(3600 + 5 * 60), "1 h 05");
    }

    #[test]
    fn restant_estime_apres_trois_secondes() {
        let mut p = Progression {
            phase: Phase::Reception, fait: 1, total: 4, octets_faits: 100, octets_total: 400,
            courant: None, debut_ms: 0, maintenant_ms: 2000, envoyes: 0,
        };
        assert_eq!(p.restant_secondes(), None);
        p.maintenant_ms = 4000;
        assert_eq!(p.restant_secondes(), Some(12));
        assert_eq!(p.pourcentage(), Some(25));
        assert_eq!(p.libelle(), "Réception : 1 sur 4 fichiers (25 %)");
    }
}
