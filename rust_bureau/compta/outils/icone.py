# -*- coding: utf-8 -*-
"""Dessine l'icone : un registre et sa colonne de montants, sur le bleu d'Hydria.   python icone.py <dossier icons>"""
import os, sys
from PIL import Image, ImageDraw

BLEU, BLANC, EAU = (11, 110, 163, 255), (255, 255, 255, 255), (118, 198, 230, 255)
E = 4  # dessin agrandi puis reduit : bords lisses
im = Image.new('RGBA', (1024 * E, 1024 * E), (0, 0, 0, 0))
d = ImageDraw.Draw(im)
r = lambda x0, y0, x1, y1, rayon, c: d.rounded_rectangle([v * E for v in (x0, y0, x1, y1)], rayon * E, fill=c)
r(32, 32, 992, 992, 210, BLEU)
r(236, 188, 788, 836, 56, BLANC)
r(236, 188, 788, 330, 56, EAU); r(236, 280, 788, 330, 0, EAU)
for y in (410, 520, 630):
    r(300, y, 520, y + 44, 22, BLEU)
    r(596, y, 724, y + 44, 22, BLEU)
r(560, 742, 724, 764, 11, BLEU); r(560, 780, 724, 802, 11, BLEU)
grand = im.resize((1024, 1024), Image.LANCZOS)
dossier = sys.argv[1]
for nom, t in (('source.png', 1024), ('icon.png', 512), ('128x128@2x.png', 256), ('128x128.png', 128), ('64x64.png', 64), ('32x32.png', 32)):
    grand.resize((t, t), Image.LANCZOS).save(os.path.join(dossier, nom))
grand.resize((256, 256), Image.LANCZOS).save(os.path.join(dossier, 'icon.ico'), sizes=[(t, t) for t in (16, 24, 32, 48, 64, 128, 256)])
