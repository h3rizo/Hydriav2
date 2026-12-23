//! Moteur sans fenêtre, pour les essais : `moteur serveur PORT SERVEUR HISTORIQUE` ou `moteur ranger SERVEUR DOSSIER BASE MOIS SAUVEGARDES [executer]`.
//! Jeton facultatif dans HYDRIA_JETON.

use std::path::Path;
use std::sync::Arc;

use diamex_moteur::{hydria::Hydria, rangement, serveur::Moteur};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let a: Vec<String> = std::env::args().skip(1).collect();
    let client = |adresse: &str| {
        Hydria::new(adresse, adresse, Box::new(|| Ok(std::env::var("HYDRIA_JETON").map(|j| vec![("Authorization".to_string(), format!("Token {j}"))]).unwrap_or_default())))
    };
    match a.iter().map(String::as_str).collect::<Vec<_>>()[..] {
        ["serveur", port, adresse, historique] => {
            Moteur::new(Arc::new(client(adresse)), historique).demarrer(port.parse()?)?;
            println!("[OK] moteur sur 127.0.0.1:{port}");
            loop {
                std::thread::park();
            }
        }
        ["ranger", adresse, dossier, base, mois, sauvegardes, ref suite @ ..] => {
            let demande = rangement::Demande { dossier: dossier.into(), base: base.into(), mois: mois.into(), exclure: String::new() };
            let hydria = client(adresse);
            println!("{}", serde_json::to_string_pretty(&rangement::analyser(&hydria, &demande)?)?);
            if suite == ["executer"] {
                let bilan = rangement::executer(&hydria, &demande, Path::new(sauvegardes), &|etape, details| println!("{etape} {details}"))?;
                println!("{}", serde_json::to_string_pretty(&bilan)?);
            }
        }
        _ => return Err("arguments invalides".into()),
    }
    Ok(())
}
