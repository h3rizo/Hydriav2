# -*- coding: utf-8 -*-
"""Compare a l'oeil de la machine les PDF <n>.python.pdf et <n>.rust.pdf d'un dossier. Code 1 si une page differe."""
import glob, os, sys

import pymupdf

mauvais = 0
for a in sorted(glob.glob(os.path.join(sys.argv[1], '*.python.pdf'))):
    b = a.replace('.python.pdf', '.rust.pdf')
    if open(a, 'rb').read() == open(b, 'rb').read(): continue
    da, db = pymupdf.open(a), pymupdf.open(b)
    vues = [[p.get_pixmap(matrix=pymupdf.Matrix(400 / p.rect.width, 400 / p.rect.width), colorspace=pymupdf.csGRAY) for p in d] for d in (da, db)]
    pire = 0
    for pa, pb in zip(*vues):
        l, h = min(pa.width, pb.width), min(pa.height, pb.height)
        ecarts = [abs(pa.samples[y * pa.stride + x] - pb.samples[y * pb.stride + x]) for y in range(0, h, 3) for x in range(0, l, 3)]
        pire = max(pire, sum(ecarts) / len(ecarts))
    ok = len(da) == len(db) and pire < 6
    mauvais += not ok
    print(f'     {os.path.basename(b)} : {len(db)} page(s) contre {len(da)}, {round(db[0].rect.width)} x {round(db[0].rect.height)} points, ecart moyen {pire:.1f} sur 255' + ('' if ok else '  <-- DIFFERENT'))
sys.exit(bool(mauvais))
