// Formatage des nombres, durées et dates du mode Gestionnaire (spec §9.1). Sans three, sans DOM.
// Règles du projet : pourcentages entiers, séparateur de milliers pour tout nombre >= 1000.

const NBSP = ' '; // espace fine insécable, comme toLocaleString('fr-FR')
const MONTHS_SHORT = ['janv.', 'févr.', 'mars', 'avr.', 'mai', 'juin', 'juil.', 'août', 'sept.', 'oct.', 'nov.', 'déc.'];
const MONTHS = ['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août', 'septembre', 'octobre', 'novembre', 'décembre'];

/** 1234567 -> "1 234 567" (arrondi à l'entier). */
export function fmtNum(n) {
  const v = Math.round(Number(n) || 0);
  const neg = v < 0;
  const digits = String(Math.abs(v));
  let out = '';
  for (let i = 0; i < digits.length; i++) {
    if (i && (digits.length - i) % 3 === 0) out += NBSP;
    out += digits[i];
  }
  return (neg ? '−' : '') + out;
}

/** Montant en ariary : "1 250 000 Ar". */
export function fmtAr(n) { return `${fmtNum(n)}${NBSP}Ar`; }

/** Montant signé pour le grand livre : "+45 000 Ar" / "−12 000 Ar". */
export function fmtArSigned(n) {
  const v = Math.round(Number(n) || 0);
  return v > 0 ? `+${fmtAr(v)}` : fmtAr(v);
}

/** Montant abrégé pour les cases étroites : 1 250 000 -> "1,3 M Ar", 45 000 -> "45 k Ar". */
export function fmtArShort(n) {
  const v = Math.round(Number(n) || 0);
  const a = Math.abs(v), sign = v < 0 ? '−' : '';
  if (a >= 1e6) return `${sign}${(a / 1e6).toFixed(a >= 1e7 ? 0 : 1).replace('.', ',')}${NBSP}M${NBSP}Ar`;
  if (a >= 1e4) return `${sign}${Math.round(a / 1e3)}${NBSP}k${NBSP}Ar`;
  return fmtAr(v);
}

/** Pourcentage entier (0,5 vers le haut) : 45.5 -> "46 %". Accepte une fraction si `fraction` est vrai. */
export function fmtPct(x, fraction = false) {
  const v = Number(x) || 0;
  return `${Math.floor((fraction ? v * 100 : v) + 0.5)}${NBSP}%`;
}

/** Durée en secondes de jeu : "45 min", "3 h", "3 h 20", "2 j 4 h". */
export function fmtDuree(seconds) {
  const s = Math.max(0, Math.round(Number(seconds) || 0));
  const m = Math.round(s / 60);
  if (m < 60) return `${m}${NBSP}min`;
  const h = Math.floor(m / 60), rm = m % 60;
  if (h < 24) return rm ? `${h}${NBSP}h${NBSP}${String(rm).padStart(2, '0')}` : `${h}${NBSP}h`;
  const d = Math.floor(h / 24), rh = h % 24;
  return rh ? `${d}${NBSP}j${NBSP}${rh}${NBSP}h` : `${d}${NBSP}j`;
}

/** Heure de jeu "07:05" à partir des minutes du jour (ou d'un calendrier {hour, minute}). */
export function fmtHeure(cal) {
  const minute = typeof cal === 'number' ? cal : (cal.minute ?? 0);
  const hh = Math.floor(minute / 60) % 24, mm = Math.floor(minute % 60);
  return `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`;
}

export function monthName(m) { return MONTHS[((m | 0) - 1 + 12) % 12] || ''; }

/** Date de jeu : "12 octobre, année 1". `short` : "12 oct.". */
export function fmtDate(cal, short = false) {
  if (!cal) return '';
  const name = monthName(cal.month);
  if (short) return `${cal.day}${NBSP}${MONTHS_SHORT[((cal.month | 0) - 1 + 12) % 12]}`;
  return `${cal.day} ${name}, année ${cal.year}`;
}
