//! Conversion des scans TIFF (souvent plusieurs pages) en PDF : une image JPEG par page.

use std::io::{Read, Seek, Write};

use tiff::decoder::ifd::Value;
use tiff::decoder::{Decoder, DecodingResult};
use tiff::tags::{ResolutionUnit, Tag};
use tiff::ColorType;

use crate::{Erreur, Resultat};

const QUALITE: u8 = 75;

struct Page {
    largeur: u32,
    hauteur: u32,
    /// Points PDF par pixel.
    echelle: f64,
    gris: bool,
    jpeg: Vec<u8>,
}

fn illisible(e: impl std::fmt::Display) -> Erreur {
    Erreur::Interne(format!("TIFF illisible : {e}"))
}

fn page<R: Read + Seek>(tiff: &mut Decoder<R>) -> Resultat<Page> {
    let (largeur, hauteur) = tiff.dimensions().map_err(illisible)?;
    let couleur = tiff.colortype().map_err(illisible)?;
    // La résolution est une fraction, que `into_f64` refuse.
    let points = match tiff.find_tag(Tag::XResolution) {
        Ok(Some(Value::Rational(n, d))) if n > 0 && d > 0 => Some(n as f64 / d as f64),
        _ => None,
    };
    let centimetres = tiff.find_tag(Tag::ResolutionUnit).ok().flatten().and_then(|v| v.into_u16().ok()) == Some(ResolutionUnit::Centimeter.to_u16());
    let echelle = points.map_or(1.0, |r| 72.0 / if centimetres { r * 2.54 } else { r });
    let DecodingResult::U8(brut) = tiff.read_image().map_err(illisible)? else {
        return Err(illisible("profondeur de couleur non prise en charge"));
    };
    let pixels = largeur as usize * hauteur as usize;
    let (donnees, nature) = match couleur {
        ColorType::RGB(8) => (brut, jpeg_encoder::ColorType::Rgb),
        ColorType::RGBA(8) => (brut.chunks_exact(4).flat_map(|p| [p[0], p[1], p[2]]).collect(), jpeg_encoder::ColorType::Rgb),
        ColorType::Gray(8) => (brut, jpeg_encoder::ColorType::Luma),
        ColorType::Gray(1) => {
            let pas = (largeur as usize).div_ceil(8);
            let gris = (0..pixels).map(|i| (i / largeur as usize, i % largeur as usize)).map(|(y, x)| if brut[y * pas + x / 8] >> (7 - x % 8) & 1 == 1 { 255 } else { 0 });
            (gris.collect(), jpeg_encoder::ColorType::Luma)
        }
        autre => return Err(illisible(format!("couleurs {autre:?} non prises en charge"))),
    };
    let taille = |n: u32| u16::try_from(n).map_err(|_| illisible("image trop grande"));
    let mut jpeg = Vec::new();
    jpeg_encoder::Encoder::new(&mut jpeg, QUALITE).encode(&donnees, taille(largeur)?, taille(hauteur)?, nature).map_err(illisible)?;
    Ok(Page { largeur, hauteur, echelle, gris: matches!(nature, jpeg_encoder::ColorType::Luma), jpeg })
}

pub fn convertir<R: Read + Seek>(source: R) -> Resultat<Vec<u8>> {
    let mut tiff = Decoder::new(source).map_err(illisible)?;
    let mut pages = vec![page(&mut tiff)?];
    while tiff.more_images() {
        tiff.next_image().map_err(illisible)?;
        pages.push(page(&mut tiff)?);
    }
    Ok(ecrire(&pages)?)
}

/// Objets : 1 catalogue, 2 liste des pages, puis trois par page (page, contenu, image).
fn ecrire(pages: &[Page]) -> std::io::Result<Vec<u8>> {
    let mut pdf = b"%PDF-1.4\n%\xE2\xE3\xCF\xD3\n".to_vec();
    let mut positions = Vec::new();
    let enfants: String = (0..pages.len()).map(|i| format!("{} 0 R ", 3 + i * 3)).collect();
    let mut objet = |pdf: &mut Vec<u8>, entete: String, flux: Option<&[u8]>| -> std::io::Result<()> {
        positions.push(pdf.len());
        write!(pdf, "{} 0 obj\n{entete}\n", positions.len())?;
        if let Some(flux) = flux {
            pdf.extend(b"stream\n");
            pdf.extend(flux);
            pdf.extend(b"\nendstream\n");
        }
        pdf.extend(b"endobj\n");
        Ok(())
    };
    objet(&mut pdf, "<< /Type /Catalog /Pages 2 0 R >>".into(), None)?;
    objet(&mut pdf, format!("<< /Type /Pages /Kids [ {enfants}] /Count {} >>", pages.len()), None)?;
    for (i, p) in pages.iter().enumerate() {
        let (l, h) = (p.largeur as f64 * p.echelle, p.hauteur as f64 * p.echelle);
        let (contenu, image) = (4 + i * 3, 5 + i * 3);
        objet(&mut pdf, format!("<< /Type /Page /Parent 2 0 R /MediaBox [ 0 0 {l:.2} {h:.2} ] /Contents {contenu} 0 R /Resources << /XObject << /I {image} 0 R >> >> >>"), None)?;
        let dessin = format!("q {l:.2} 0 0 {h:.2} 0 0 cm /I Do Q");
        objet(&mut pdf, format!("<< /Length {} >>", dessin.len()), Some(dessin.as_bytes()))?;
        let espace = if p.gris { "/DeviceGray" } else { "/DeviceRGB" };
        let entete = format!(
            "<< /Type /XObject /Subtype /Image /Width {} /Height {} /ColorSpace {espace} /BitsPerComponent 8 /Filter /DCTDecode /Length {} >>",
            p.largeur,
            p.hauteur,
            p.jpeg.len()
        );
        objet(&mut pdf, entete, Some(&p.jpeg))?;
    }
    let table = pdf.len();
    write!(pdf, "xref\n0 {}\n0000000000 65535 f \n", positions.len() + 1)?;
    for p in &positions {
        write!(pdf, "{p:010} 00000 n \n")?;
    }
    write!(pdf, "trailer\n<< /Size {} /Root 1 0 R >>\nstartxref\n{table}\n%%EOF\n", positions.len() + 1)?;
    Ok(pdf)
}
