//! Icone dessinee par code (comme IconeHydria.kt) : un disque avec deux fleches circulaires. La couleur dit l'etat ;
//! l'angle des fleches la fait tourner pendant une synchronisation. Sert a la zone de notification et aux icones du paquet.

use std::f32::consts::PI;

use tiny_skia::{Color, FillRule, LineCap, LineJoin, Paint, PathBuilder, Pixmap, Stroke, Transform};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum EtatIcone {
    Ok,
    EnCours,
    Attention,
    Erreur,
    Pause,
}

impl EtatIcone {
    fn fond(self) -> Color {
        let (r, g, b) = match self {
            EtatIcone::Ok | EtatIcone::EnCours => (0x0B, 0x6F, 0xA4),
            EtatIcone::Attention => (0xE6, 0x51, 0x00),
            EtatIcone::Erreur => (0xC6, 0x28, 0x28),
            EtatIcone::Pause => (0x6B, 0x7A, 0x86),
        };
        Color::from_rgba8(r, g, b, 255)
    }
}

/// Nombre d'images d'un tour complet.
pub const IMAGES_PAR_TOUR: usize = 12;

/// Image RGBA (non premultipliee) de `taille` x `taille`.
pub fn dessiner(taille: u32, etat: EtatIcone, angle_degres: f32) -> Vec<u8> {
    let mut pixmap = Pixmap::new(taille, taille).expect("taille non nulle");
    let t = taille as f32;
    let mut fond = Paint::default();
    fond.anti_alias = true;
    fond.set_color(etat.fond());
    if let Some(disque) = PathBuilder::from_circle(t / 2.0, t / 2.0, t * 0.47) {
        pixmap.fill_path(&disque, &fond, FillRule::Winding, Transform::identity(), None);
    }

    let c = t / 2.0;
    let rayon = t * 0.27;
    let rotation = Transform::from_rotate_at(angle_degres, c, c);
    let mut blanc = Paint::default();
    blanc.anti_alias = true;
    blanc.set_color(Color::WHITE);
    let trait_ = Stroke { width: t * 0.095, line_cap: LineCap::Butt, line_join: LineJoin::Round, ..Stroke::default() };
    // angles « mathematiques » (0 = 3 h, sens trigonometrique), y vers le bas : y = c - r sin(theta)
    let point = |theta: f32, r: f32| (c + r * theta.cos(), c - r * theta.sin());
    for depart in [25.0f32, 205.0] {
        let etendue = 125.0f32;
        let mut arc = PathBuilder::new();
        let pas = 24;
        for i in 0..=pas {
            let theta = (depart + etendue * i as f32 / pas as f32) * PI / 180.0;
            let (x, y) = point(theta, rayon);
            if i == 0 {
                arc.move_to(x, y)
            } else {
                arc.line_to(x, y)
            }
        }
        if let Some(chemin) = arc.finish() {
            pixmap.stroke_path(&chemin, &blanc, &trait_, rotation, None);
        }
        // pointe de fleche au bout de l'arc
        let theta = (depart + etendue) * PI / 180.0;
        let (px, py) = point(theta, rayon);
        let (dx, dy) = (-theta.sin(), -theta.cos());
        let longueur = t * 0.17;
        let demi = t * 0.12;
        let mut fleche = PathBuilder::new();
        fleche.move_to(px + dx * longueur, py + dy * longueur);
        fleche.line_to(px - dy * demi, py + dx * demi);
        fleche.line_to(px + dy * demi, py - dx * demi);
        fleche.close();
        if let Some(chemin) = fleche.finish() {
            pixmap.fill_path(&chemin, &blanc, FillRule::Winding, rotation, None);
        }
    }
    if etat == EtatIcone::Pause {
        // deux barres de pause sur une pastille claire, en bas a droite
        let mut pastille = Paint::default();
        pastille.anti_alias = true;
        pastille.set_color(Color::WHITE);
        if let Some(p) = PathBuilder::from_circle(t * 0.76, t * 0.76, t * 0.22) {
            pixmap.fill_path(&p, &pastille, FillRule::Winding, Transform::identity(), None);
        }
        let mut barre = Paint::default();
        barre.set_color(etat.fond());
        for x in [0.68f32, 0.79] {
            if let Some(r) = tiny_skia::Rect::from_xywh(t * x, t * 0.66, t * 0.065, t * 0.2) {
                pixmap.fill_rect(r, &barre, Transform::identity(), None);
            }
        }
    }
    // tiny-skia stocke en premultiplie : on rend du RGBA « droit »
    pixmap
        .pixels()
        .iter()
        .flat_map(|p| {
            let c = p.demultiply();
            [c.red(), c.green(), c.blue(), c.alpha()]
        })
        .collect()
}

#[cfg_attr(not(test), allow(dead_code))]
pub fn png(taille: u32, etat: EtatIcone) -> Vec<u8> {
    let mut pixmap = Pixmap::new(taille, taille).expect("taille non nulle");
    let rgba = dessiner(taille, etat, 0.0);
    for (i, px) in pixmap.pixels_mut().iter_mut().enumerate() {
        let c = tiny_skia::ColorU8::from_rgba(rgba[i * 4], rgba[i * 4 + 1], rgba[i * 4 + 2], rgba[i * 4 + 3]);
        *px = c.premultiply();
    }
    pixmap.encode_png().expect("PNG")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn le_bord_du_disque_est_bleu_et_les_coins_transparents() {
        let t = 64;
        let img = dessiner(t, EtatIcone::Ok, 0.0);
        let px = |x: u32, y: u32| img[((y * t + x) * 4) as usize..((y * t + x) * 4 + 4) as usize].to_vec();
        assert_eq!(px(0, 0)[3], 0, "coin transparent");
        assert_eq!(&px(32, 5)[..3], &[0x0B, 0x6F, 0xA4]);
    }

    /// `cargo test -p hydria-sync ecrire_icones -- --ignored` : (re)cree icons/source.png (source de `cargo tauri icon`).
    #[test]
    #[ignore]
    fn ecrire_icones() {
        let dossier = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("icons");
        std::fs::create_dir_all(&dossier).unwrap();
        std::fs::write(dossier.join("source.png"), png(1024, EtatIcone::Ok)).unwrap();
    }
}
