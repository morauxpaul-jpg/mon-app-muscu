"""L'icône de l'app suit le style « Instrument » : noir et vert, rien d'autre.

L'ancienne était un haltère bleu « en verre », avec reflets et halo : le
style que le propriétaire a voulu quitter. Ces tests gardent la porte
fermée à un retour du dégradé, et vérifient que l'icône supporte d'être
rognée en rond (le manifeste la sert aussi en « maskable »).
"""
import math

import pytest
from PIL import Image, ImageChops

FOND = (0x00, 0x00, 0x00)
VERT = (0xC8, 0xF0, 0x31)


@pytest.mark.parametrize("taille", [192, 512])
def test_licone_a_la_taille_annoncee_par_le_manifeste(taille):
    with Image.open(f"static/icon-{taille}.png") as im:
        assert im.size == (taille, taille)


@pytest.mark.parametrize("taille", [192, 512])
def test_licone_na_que_le_noir_et_le_vert_de_lapp(taille):
    """Tout pixel est du noir, du vert, ou un mélange des deux sur un bord
    adouci. Une troisième couleur, un dégradé ou un reflet sortirait de ce
    segment."""
    with Image.open(f"static/icon-{taille}.png") as im:
        im = im.convert("RGB")
        intrus = []
        for x in range(taille):
            for y in range(taille):
                r, v, b = im.getpixel((x, y))
                t = v / VERT[1]
                attendu = tuple(round(c * t) for c in VERT)
                if max(abs(a - e) for a, e in zip((r, v, b), attendu)) > 6:
                    intrus.append((x, y, (r, v, b)))
        assert not intrus, intrus[:5]


def test_lhaltere_tient_dans_le_cercle_que_android_garde():
    """Une icône « maskable » peut être rognée jusqu'au cercle de 80 % du
    côté. Un disque qui en dépasse serait coupé sur l'écran d'accueil."""
    with Image.open("static/icon-512.png") as im:
        im = im.convert("RGB")
        hors = [(x, y) for x in range(512) for y in range(512)
                if im.getpixel((x, y)) != FOND
                and math.hypot(x - 256, y - 256) > 0.4 * 512]
    assert not hors, hors[:5]


def test_le_logo_du_sprite_est_le_meme_haltere_que_licone():
    """La page de connexion montre l'haltère en vectoriel (sprite), l'écran
    d'accueil du téléphone en PNG (tools/dessiner_icone.py). Deux copies de
    la même géométrie : ce test les empêche de diverger."""
    import re
    import sys
    sys.path.insert(0, "tools")
    from dessiner_icone import HALTERE
    sprite = open("static/img/icons.svg", encoding="utf-8").read()
    bloc = re.search(r'<symbol id="logo".*?</symbol>', sprite, re.S).group(0)
    rects = []
    for attributs in re.findall(r"<rect ([^>]*)/>", bloc):
        val = dict(re.findall(r'(\w+)="([\d.]+)"', attributs))
        rects.append((int(val["x"]), int(val["y"]), int(val["width"]),
                      int(val["height"]), int(val.get("rx", 0))))
    assert rects == HALTERE


def test_lapp_android_a_la_meme_icone_que_le_site():
    """Le 14/10, seule l'icône du site a changé : l'app installée le 25/12
    montrait encore l'haltère bleu, à l'accueil du téléphone et au démarrage."""
    import sys
    sys.path.insert(0, "tools")
    from dessiner_icone import fichiers
    perimes = []
    for chemin, voulue in fichiers().items():
        with Image.open(chemin) as im:
            if im.size != voulue.size:
                perimes.append(chemin)
                continue
            # Une autre version de Pillow peut arrondir un bord d'un cheveu.
            ecart = ImageChops.difference(im.convert("RGBA"), voulue.convert("RGBA")).getextrema()
            if max(haut for _, haut in ecart) > 12:
                perimes.append(chemin)
    assert not perimes, f"relancer tools/dessiner_icone.py : {perimes}"


def test_le_fond_de_licone_android_est_le_noir_de_lapp():
    fond = open("../android/app/src/main/res/values/ic_launcher_background.xml", encoding="utf-8").read()
    assert ">#000000<" in fond


def test_lhaltere_android_tient_dans_la_zone_jamais_rognee():
    """Icône adaptative : 108 unités de côté, seul le disque central de 66
    est garanti, quelle que soit la forme choisie par le téléphone."""
    with Image.open("../android/app/src/main/res/mipmap-xxxhdpi/ic_launcher_foreground.png") as im:
        cote, a = im.width, im.convert("RGBA").getchannel("A")
        hors = [(x, y) for x in range(cote) for y in range(cote)
                if a.getpixel((x, y)) and math.hypot(x + .5 - cote / 2, y + .5 - cote / 2) > cote * 33 / 108]
    assert not hors, hors[:5]
