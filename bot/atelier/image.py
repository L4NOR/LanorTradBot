"""
Comparer deux versions d'une page
==================================
Deux images entrent, une image sort. Pillow fait tout, sans réseau ni
Discord. Trois usages :

  ecart(a, b)               les zones qui ont changé
  cote_a_cote(a, b, zones)  AVANT | APRÈS, avec les zones encadrées
  zooms(a, b, zones)        chaque correction agrandie, avant et après

Ce sont des calculs : le cog les lance dans un thread à part pour ne pas
figer le bot.
"""
import io
from typing import NamedTuple

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

# La comparaison se fait en petit : assez pour voir une virgule changer,
# assez peu pour rester rapide.
LARGEUR_CALCUL = 900
CASE = 12                       # côté d'une case de la grille, en pixels
SEUIL = 45                      # écart de gris à partir duquel ça compte (0-255)
PART_CASE = 0.06                # part d'une case à changer pour l'allumer
TOUT_CHANGE = 0.60              # au-delà, encadrer n'aide plus

FOND = (24, 25, 28)
ROUGE = (237, 66, 69)
VERT = (59, 165, 93)
CLAIR = (242, 243, 245)

BANDEAU = 56
ECART = 16
PANNEAU_MAX = 1100              # largeur d'un côté dans l'image envoyée
ZOOMS_MAX = 4


class Ecart(NamedTuple):
    zones: list                 # [(x0, y0, x1, y1)], de 0 à 1
    part: float                 # part de la page qui a changé, de 0 à 1

    @property
    def identique(self) -> bool:
        return not self.zones

    @property
    def totale(self) -> bool:
        return self.part >= TOUT_CHANGE


def ouvrir(octets: bytes) -> Image.Image:
    """L'image, redressée, transparence posée sur du blanc."""
    image = ImageOps.exif_transpose(Image.open(io.BytesIO(octets)))
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        image = image.convert("RGBA")
        fond = Image.new("RGBA", image.size, "white")
        image = Image.alpha_composite(fond, image)
    return image.convert("RGB")


# ═══════════════════════════════════════════════════════
# Trouver ce qui a changé
# ═══════════════════════════════════════════════════════

def _ilots(grille: list, large: int, haut: int) -> list:
    """Les groupes de cases allumées qui se touchent, en rectangles."""
    vues, boites = set(), []
    for depart, allumee in enumerate(grille):
        if not allumee or depart in vues:
            continue
        pile, x0, y0, x1, y1 = [depart], large, haut, -1, -1
        vues.add(depart)
        while pile:
            case = pile.pop()
            x, y = case % large, case // large
            x0, y0, x1, y1 = min(x0, x), min(y0, y), max(x1, x), max(y1, y)
            # Deux cases d'écart au plus : les mots d'une même bulle se
            # rejoignent au lieu de faire dix petits cadres.
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    nx, ny = x + dx, y + dy
                    voisine = ny * large + nx
                    if (0 <= nx < large and 0 <= ny < haut
                            and grille[voisine] and voisine not in vues):
                        vues.add(voisine)
                        pile.append(voisine)
        boites.append((x0, y0, x1 + 1, y1 + 1))
    return boites


def _souder(zones: list) -> list:
    """Réunit les cadres qui se chevauchent : une bulle, un cadre."""
    zones = list(zones)
    i = 0
    while i < len(zones):
        a = zones[i]
        j = next((k for k in range(i + 1, len(zones))
                  if a[0] <= zones[k][2] and zones[k][0] <= a[2]
                  and a[1] <= zones[k][3] and zones[k][1] <= a[3]), None)
        if j is None:
            i += 1
            continue
        b = zones.pop(j)
        zones[i] = (min(a[0], b[0]), min(a[1], b[1]),
                    max(a[2], b[2]), max(a[3], b[3]))
        i = 0                   # le cadre a grandi : on revérifie tout
    return zones


def ecart(avant: Image.Image, apres: Image.Image) -> Ecart:
    """Ce qui a changé entre deux versions d'une page."""
    large = LARGEUR_CALCUL
    haut = max(CASE, round(large * avant.height / avant.width))
    petites = [im.convert("L").resize((large, haut), Image.Resampling.BILINEAR)
               # Un ré-export décale les contours d'un demi-pixel : le flou
               # évite de prendre ça pour une correction.
               .filter(ImageFilter.GaussianBlur(1.6)) for im in (avant, apres)]
    masque = ImageChops.difference(*petites).point(
        lambda v: 255 if v > SEUIL else 0)

    gl, gh = -(-large // CASE), -(-haut // CASE)
    cases = masque.resize((gl, gh), Image.Resampling.BOX)
    grille = [v > 255 * PART_CASE for v in cases.tobytes()]
    part = sum(grille) / len(grille)

    marge = 1                   # une case d'air autour de chaque zone
    zones = _souder([(max(0, x0 - marge) / gl, max(0, y0 - marge) / gh,
              min(gl, x1 + marge) / gl, min(gh, y1 + marge) / gh)
             for x0, y0, x1, y1 in _ilots(grille, gl, gh)])
    return Ecart(sorted(zones, key=lambda z: (z[1], z[0])), part)


# ═══════════════════════════════════════════════════════
# Dessiner
# ═══════════════════════════════════════════════════════

# La police fournie avec Pillow évite d'en installer une sur le serveur, mais
# elle n'a pas de « È » : l'accent se dessine à la main.
_TITRES = {"avant": ("AVANT", None), "apres": ("APRES", 3)}


def _bandeau(dessin, x, largeur, cote, couleur):
    """« AVANT » en rouge, « APRÈS » en vert, au-dessus de chaque côté."""
    texte, accent = _TITRES[cote]
    police = ImageFont.load_default(30)
    dessin.rectangle((x, 0, x + largeur, BANDEAU - 8), fill=couleur)
    gauche = x + (largeur - dessin.textlength(texte, font=police)) / 2
    milieu = (BANDEAU - 8) / 2 + 3
    dessin.text((gauche, milieu), texte, font=police, fill="white", anchor="lm")
    if accent is not None:
        debut = gauche + dessin.textlength(texte[:accent], font=police)
        centre = debut + dessin.textlength(texte[accent], font=police) / 2
        haut = dessin.textbbox((gauche, milieu), texte, font=police,
                               anchor="lm")[1]
        dessin.line((centre - 5, haut - 8, centre + 3, haut - 3),
                    fill="white", width=3)


def _jpeg(image) -> bytes:
    sortie = io.BytesIO()
    image.save(sortie, "JPEG", quality=88, optimize=True)
    return sortie.getvalue()


def cote_a_cote(avant, apres, zones=()) -> bytes:
    """La page entière, avant à gauche et après à droite.

    Un des deux peut être None : son côté reste vide.
    """
    presentes = [im for im in (avant, apres) if im is not None]
    large = min(PANNEAU_MAX, max(im.width for im in presentes))
    haut = max(round(large * im.height / im.width) for im in presentes)
    toile = Image.new("RGB", (2 * large + ECART, BANDEAU + haut), FOND)
    dessin = ImageDraw.Draw(toile)
    for x, im, cote, couleur in ((0, avant, "avant", ROUGE),
                                 (large + ECART, apres, "apres", VERT)):
        _bandeau(dessin, x, large, cote, couleur)
        if im is None:
            continue
        h = round(large * im.height / im.width)
        toile.paste(im.resize((large, h), Image.Resampling.LANCZOS), (x, BANDEAU))
        trait = max(3, large // 220)
        for x0, y0, x1, y1 in zones:
            dessin.rectangle((x + x0 * large, BANDEAU + y0 * h,
                              x + x1 * large, BANDEAU + y1 * h),
                             outline=couleur, width=trait)
    return _jpeg(toile)


def _cadrer(zone, image):
    """Une zone élargie pour garder la bulle autour du mot corrigé."""
    x0, y0, x1, y1 = zone
    l, h = image.size
    mini = 0.30                 # jamais moins de 30 % de la largeur
    cx, cy = (x0 + x1) / 2 * l, (y0 + y1) / 2 * h
    dl = max((x1 - x0) * l * 1.15, mini * l) / 2
    dh = max((y1 - y0) * h * 1.15, mini * l * 0.6) / 2
    dl, dh = min(dl, l / 2), min(dh, h / 2)
    cx = min(max(cx, dl), l - dl)
    cy = min(max(cy, dh), h - dh)
    return tuple(round(v) for v in (cx - dl, cy - dh, cx + dl, cy + dh))


def _agrandir(image, zone, large, couleur=None):
    """Une zone agrandie. `couleur` : un filet autour de ce qui a changé."""
    cadre = _cadrer(zone, image)
    morceau = image.crop(cadre)
    echelle = large / morceau.width
    morceau = morceau.resize((large, max(1, round(morceau.height * echelle))),
                             Image.Resampling.LANCZOS)
    if couleur is None:
        return morceau
    l, h = image.size
    coins = [round((v * cote - origine) * echelle) for v, cote, origine in
             zip(zone, (l, h, l, h), (cadre[0], cadre[1]) * 2)]
    ImageDraw.Draw(morceau).rectangle(coins, outline=couleur, width=3)
    return morceau


def zooms(avant, apres, zones, cadres=True) -> bytes:
    """Les corrections agrandies, une par ligne, dans l'ordre de la page.

    S'il y en a trop pour une image, les plus grandes passent d'abord.
    """
    choix = sorted(zones, key=lambda z: (z[0] - z[2]) * (z[3] - z[1]))[:ZOOMS_MAX]
    choix.sort(key=lambda z: (z[1], z[0]))
    large = 760
    rouge, vert = (ROUGE, VERT) if cadres else (None, None)
    lignes = [(_agrandir(avant, z, large, rouge), _agrandir(apres, z, large, vert))
              for z in choix]

    haut = BANDEAU + sum(max(c.height for c in paire) + ECART
                         for paire in lignes) - ECART
    toile = Image.new("RGB", (2 * large + ECART, haut), FOND)
    dessin = ImageDraw.Draw(toile)
    _bandeau(dessin, 0, large, "avant", ROUGE)
    _bandeau(dessin, large + ECART, large, "apres", VERT)
    y = BANDEAU
    for gauche, droite in lignes:
        toile.paste(gauche, (0, y))
        toile.paste(droite, (large + ECART, y))
        y += max(gauche.height, droite.height) + ECART
    return _jpeg(toile)
