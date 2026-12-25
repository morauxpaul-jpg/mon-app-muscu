# -*- coding: utf-8 -*-
"""Dessine l'icône de l'app, site et Android : un haltère vert sur fond noir (style « Instrument »).

Choisie par le propriétaire le 14/10/2026 parmi trois propositions. Deux
couleurs seulement, celles de l'app : fond `--bg-base` (#000000) et
`--accent` (#c8f031). Ni dégradé, ni ombre, ni reflet.

La géométrie est écrite ici, sur une grille de 512 : l'icône se redessine
à l'identique, à n'importe quelle taille, sans fichier source à retrouver.
Le dessin est fait à 8 fois la taille puis réduit par moyenne (BOX), pour
des bords lisses. Pas LANCZOS : il « surcompense » aux angles et laissait
des pixels plus clairs que le vert de l'app (halo vu par tests/test_icone.py).

L'haltère tient dans le cercle central de 80 % : le manifeste sert le même
fichier en « maskable », et Android peut rogner l'icône en rond.

Dessine aussi l'icône et l'écran de démarrage de l'app Android : oubliés le
14/10, ils montraient encore l'haltère bleu le 25/12. Ils sont figés dans
l'APK, il faut donc en recompiler un pour les voir changer.

    cd pwa && python tools/dessiner_icone.py
"""
import os
import sys

from PIL import Image, ImageDraw

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FOND = (0x00, 0x00, 0x00)
VERT = (0xC8, 0xF0, 0x31)
GRILLE = 512
SURECHANTILLON = 8

# (x, y, largeur, hauteur, rayon des coins), sur la grille de 512.
HALTERE = [
    (86, 234, 20, 44, 4),     # embout gauche
    (112, 178, 38, 156, 6),   # petit disque gauche
    (158, 142, 42, 228, 6),   # grand disque gauche
    (200, 243, 112, 26, 0),   # barre
    (312, 142, 42, 228, 6),   # grand disque droit
    (362, 178, 38, 156, 6),   # petit disque droit
    (406, 234, 20, 44, 4),    # embout droit
]

DOSSIER = os.path.join(os.path.dirname(__file__), "..", "static")


# Android : densité -> côté de l'icône simple. Le premier plan de l'icône
# adaptative fait 108 unités pour 48, dont Android ne montre que 72 au centre.
RES = os.path.join(os.path.dirname(__file__), "..", "..", "android", "app", "src", "main", "res")
ICONES = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}
ECRANS = {
    "drawable": (480, 320),
    "drawable-land-mdpi": (480, 320), "drawable-land-hdpi": (800, 480),
    "drawable-land-xhdpi": (1280, 720), "drawable-land-xxhdpi": (1600, 960),
    "drawable-land-xxxhdpi": (1920, 1280),
    "drawable-port-mdpi": (320, 480), "drawable-port-hdpi": (480, 800),
    "drawable-port-xhdpi": (720, 1280), "drawable-port-xxhdpi": (960, 1600),
    "drawable-port-xxxhdpi": (1280, 1920),
}


def _tracer(im, couleur):
    """L'haltère, sur une image carrée déjà à sa grande taille."""
    echelle = im.width / GRILLE
    d = ImageDraw.Draw(im)
    for x, y, l, h, r in HALTERE:
        boite = [x * echelle, y * echelle,
                 (x + l) * echelle - 1, (y + h) * echelle - 1]
        if r:
            d.rounded_rectangle(boite, radius=r * echelle, fill=couleur)
        else:
            d.rectangle(boite, fill=couleur)
    return im


def dessiner(taille):
    grand = taille * SURECHANTILLON
    return _tracer(Image.new("RGB", (grand, grand), FOND), VERT).resize((taille, taille), Image.BOX)


def dessiner_ronde(taille):
    grand = taille * SURECHANTILLON
    rond = Image.new("L", (grand, grand), 0)
    ImageDraw.Draw(rond).ellipse([0, 0, grand - 1, grand - 1], fill=255)
    im = dessiner(taille).convert("RGBA")
    im.putalpha(rond.resize((taille, taille), Image.BOX))
    return im


def dessiner_premier_plan(cote):
    """Haltère sur fond transparent, dans les 72 unités visibles sur 108 :
    il a la même taille que sur l'icône du site."""
    visible = cote * 72 // 108
    im = Image.new("RGBA", (cote, cote), VERT + (0,))
    grand = visible * SURECHANTILLON
    masque = _tracer(Image.new("L", (grand, grand), 0), 255).resize((visible, visible), Image.BOX)
    haltere = Image.new("RGBA", (visible, visible), VERT + (0,))
    haltere.putalpha(masque)
    im.paste(haltere, ((cote - visible) // 2,) * 2)
    return im


def dessiner_ecran(largeur, hauteur):
    """Écran de démarrage : l'icône au centre, sur le noir de l'app."""
    cote = min(largeur, hauteur) * 2 // 5
    im = Image.new("RGB", (largeur, hauteur), FOND)
    im.paste(dessiner(cote), ((largeur - cote) // 2, (hauteur - cote) // 2))
    return im


def fichiers():
    """Tout ce que l'outil écrit : chemin -> image."""
    f = {os.path.join(DOSSIER, f"icon-{t}.png"): dessiner(t) for t in (512, 192)}
    for densite, cote in ICONES.items():
        d = os.path.join(RES, f"mipmap-{densite}")
        f[os.path.join(d, "ic_launcher.png")] = dessiner(cote)
        f[os.path.join(d, "ic_launcher_round.png")] = dessiner_ronde(cote)
        f[os.path.join(d, "ic_launcher_foreground.png")] = dessiner_premier_plan(cote * 108 // 48)
    for dossier, (l, h) in ECRANS.items():
        f[os.path.join(RES, dossier, "splash.png")] = dessiner_ecran(l, h)
    return f


if __name__ == "__main__":
    for chemin, im in fichiers().items():
        im.save(chemin, optimize=True)
        print(f"{os.path.normpath(chemin)} : {os.path.getsize(chemin) / 1024:.1f} ko")
