import { pathToFileURL, fileURLToPath } from 'node:url';
import path from 'node:path';

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, '..', 'static', 'serious_game', 'academy3d');

export async function resolve(specifier, context, next) {
  if (specifier === 'three' || specifier.startsWith('three/')) {
    throw new Error(`Import interdit de three dans un module de simulation : ${context.parentURL}`);
  }
  if (specifier.startsWith('a3d/')) {
    return { url: pathToFileURL(path.join(root, specifier.slice(4))).href, format: 'module', shortCircuit: true };
  }
  return next(specifier, context);
}
