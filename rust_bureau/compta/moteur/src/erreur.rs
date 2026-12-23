use thiserror::Error;

pub type Resultat<T> = Result<T, Erreur>;

/// Les messages sont affichés tels quels à l'utilisateur.
#[derive(Debug, Error)]
pub enum Erreur {
    #[error("{0}")]
    Demande(String),
    #[error("{0}")]
    Refus(String),
    #[error("{0}")]
    Introuvable(String),
    #[error("{0}")]
    Conflit(String),
    #[error("{0}")]
    Interne(String),
}

impl Erreur {
    pub fn code_http(&self) -> u16 {
        match self {
            Erreur::Demande(_) => 400,
            Erreur::Refus(_) => 403,
            Erreur::Introuvable(_) => 404,
            Erreur::Conflit(_) => 409,
            Erreur::Interne(_) => 500,
        }
    }
}

impl From<std::io::Error> for Erreur {
    fn from(e: std::io::Error) -> Self {
        Erreur::Interne(e.to_string())
    }
}

impl From<odbc_api::Error> for Erreur {
    fn from(e: odbc_api::Error) -> Self {
        let detail = match &e {
            odbc_api::Error::Diagnostics { record, .. } => record.to_string(),
            autre => autre.to_string(),
        };
        // « State: 42000, Native error: -1905, Message: [Microsoft][...] texte » : seul le texte parle à l'utilisateur.
        let texte = detail.rsplit("] ").next().unwrap_or(&detail).trim();
        Erreur::Interne(format!("Access : {texte}"))
    }
}

pub fn demande<T>(message: impl Into<String>) -> Resultat<T> {
    Err(Erreur::Demande(message.into()))
}
