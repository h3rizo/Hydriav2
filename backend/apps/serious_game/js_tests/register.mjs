// Tests Node du mode Gestionnaire : mappe les spécificateurs a3d/<chemin>.js vers le dossier statique.
// Tout import de three échoue, ce qui garantit le caractère « sans three » de manager/sim/*.
// Usage (depuis backend/apps/serious_game) : node --import ./js_tests/register.mjs --test js_tests/manager/
import { register } from 'node:module';

register('./hooks.mjs', import.meta.url);
