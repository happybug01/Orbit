"""Génération de QR codes en Python pur, sans aucune dépendance externe.

Le module couvre le sous-ensemble suivant de la norme ISO/IEC 18004 :

* mode octet uniquement : le texte fourni est encodé en UTF-8 ;
* versions 1 à 10 (21 × 21 à 57 × 57 modules), niveaux de correction L, M, Q, H ;
* sélection automatique de la version minimale et du masque de données optimal
  (règles de pénalité 1 à 4 de la spécification) ;
* code correcteur Reed-Solomon sur GF(2⁸) et entrelacement des blocs ;
* informations de format et de version (codes BCH), y compris leur XOR de
  masquage 0x5412 pour l'information de format.

Trois fonctions publiques : :func:`matrix`, :func:`svg` et :func:`data_uri`.

Exemple ::

    >>> from orbit import qr
    >>> m = qr.matrix("https://exemple.fr", ecc="M")
    >>> len(m)
    29
    >>> open("qr.svg", "w").write(qr.svg("https://exemple.fr", size=320))

Aucune entrée ni sortie réseau n'est effectuée : le module ne fait que du calcul
et de la mise en forme de texte.
"""

from __future__ import annotations

import base64
from typing import Callable, Final, Sequence

__all__ = ["matrix", "svg", "data_uri"]

# ---------------------------------------------------------------------------
# Constantes de la spécification
# ---------------------------------------------------------------------------

#: Bits d'indication du niveau de correction dans l'information de format
#: (table 12 de la spécification : L = 01, M = 00, Q = 11, H = 10).
_BITS_NIVEAU: Final[dict[str, int]] = {"L": 0b01, "M": 0b00, "Q": 0b11, "H": 0b10}

#: Niveaux acceptés, du plus faible au plus fort (utilisé pour la validation).
_NIVEAUX: Final[tuple[str, ...]] = ("L", "M", "Q", "H")

#: Masque appliqué à l'information de format (spécification, 7.9).
_MASQUE_FORMAT: Final[int] = 0x5412

#: Polynômes générateurs des codes BCH (information de format / de version).
_POLY_FORMAT: Final[int] = 0x537  # x¹⁰ + x⁸ + x⁵ + x⁴ + x² + x + 1
_POLY_VERSION: Final[int] = 0x1F25  # x¹² + x¹¹ + x¹⁰ + x⁹ + x⁸ + x⁵ + x² + 1

#: Version maximale gérée (au-delà, les blocs de correction ne sont plus tabulés).
VERSION_MAX: Final[int] = 10

#: Blocs de correction d'erreurs par version et par niveau.
#:
#: Chaque entrée est un tuple de triplets ``(nombre de blocs, codewords totaux
#: par bloc, codewords de données par bloc)``. Les blocs d'un même niveau ont
#: tous le même nombre de codewords de correction ; les groupes 2 comportent un
#: codeword de données de plus que les groupes 1 (spécification, table 9).
_BLOCS_CORRECTION: Final[dict[int, dict[str, tuple[tuple[int, int, int], ...]]]] = {
    1: {"L": ((1, 26, 19),), "M": ((1, 26, 16),), "Q": ((1, 26, 13),), "H": ((1, 26, 9),)},
    2: {"L": ((1, 44, 34),), "M": ((1, 44, 28),), "Q": ((1, 44, 22),), "H": ((1, 44, 16),)},
    3: {
        "L": ((1, 70, 55),),
        "M": ((1, 70, 44),),
        "Q": ((2, 35, 17),),
        "H": ((2, 35, 13),),
    },
    4: {
        "L": ((1, 100, 80),),
        "M": ((2, 50, 32),),
        "Q": ((2, 50, 24),),
        "H": ((4, 25, 9),),
    },
    5: {
        "L": ((1, 134, 108),),
        "M": ((2, 67, 43),),
        "Q": ((2, 33, 15), (2, 34, 16)),
        "H": ((2, 33, 11), (2, 34, 12)),
    },
    6: {
        "L": ((2, 86, 68),),
        "M": ((4, 43, 27),),
        "Q": ((4, 43, 19),),
        "H": ((4, 43, 15),),
    },
    7: {
        "L": ((2, 98, 78),),
        "M": ((4, 49, 31),),
        "Q": ((2, 32, 14), (4, 33, 15)),
        "H": ((4, 39, 13), (1, 40, 14)),
    },
    8: {
        "L": ((2, 121, 97),),
        "M": ((2, 60, 38), (2, 61, 39)),
        "Q": ((4, 40, 18), (2, 41, 19)),
        "H": ((4, 40, 14), (2, 41, 15)),
    },
    9: {
        "L": ((2, 146, 116),),
        "M": ((3, 58, 36), (2, 59, 37)),
        "Q": ((4, 36, 16), (4, 37, 17)),
        "H": ((4, 36, 12), (4, 37, 13)),
    },
    10: {
        "L": ((2, 86, 68), (2, 87, 69)),
        "M": ((4, 69, 43), (1, 70, 44)),
        "Q": ((6, 43, 19), (2, 44, 20)),
        "H": ((6, 43, 15), (2, 44, 16)),
    },
}

#: Abscisses (et ordonnées) des centres des motifs d'alignement, par version
#: (annexe E de la spécification). Vide pour la version 1.
_POSITIONS_ALIGNEMENT: Final[dict[int, tuple[int, ...]]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
}

#: Motif 1:1:3:1:1 recherché par la règle de pénalité 3.
_MOTIF_PENALITE: Final[tuple[bool, ...]] = (True, False, True, True, True, False, True)

#: Bourrage des données : reproduction d'une anomalie de la bibliothèque segno.
#:
#: La spécification (ISO/IEC 18004, 7.4.10) n'ajoute des bits de bourrage que si
#: le flux de données ne se termine pas sur une frontière d'octet. En mode octet
#: le terminateur fait toujours exactement quatre bits, si bien que le flux est
#: toujours aligné : aucun bit de bourrage n'est ajouté et le remplissage commence
#: directement par le codeword 0xEC.
#:
#: segno calcule à cet endroit ``8 - (longueur % 8)`` sans condition et ajoute donc
#: huit bits nuls même lorsque le flux est déjà aligné (anomalie amont signalée
#: dans les tickets #123 et #148, corrigée par la proposition #153). Le symbole
#: reste décodable (les décodeurs ignorent le remplissage) mais il n'est pas
#: strictement conforme, et il diffère de celui de zxing, qrencode ou
#: python-qrcode.
#:
#: ``False`` (défaut) produit des symboles conformes. Passer la valeur à ``True``
#: reproduit segno module pour module, ce qui permet de rejouer une comparaison
#: avec cette référence ; le module n'est pas modifié par cette bascule ailleurs
#: que dans la construction du flux de données.
BOURRAGE_COMPATIBLE_SEGNO = False


# ---------------------------------------------------------------------------
# Corps de Galois GF(2⁸) et code correcteur Reed-Solomon
# ---------------------------------------------------------------------------


def _construire_tables_gf() -> tuple[list[int], list[int]]:
    """Construit les tables d'exponentielles et de logarithmes de GF(2⁸).

    Le corps est engendré par le polynôme primitif 0x11D (x⁸ + x⁴ + x³ + x² + 1),
    celui que la spécification impose pour Reed-Solomon (table 6).
    """
    exponentielle = [0] * 512
    logarithme = [0] * 256
    valeur = 1
    for i in range(255):
        exponentielle[i] = valeur
        logarithme[valeur] = i
        valeur <<= 1
        if valeur & 0x100:
            valeur ^= 0x11D
    # La table est dupliquée pour éviter un modulo dans les multiplications.
    for i in range(255, 512):
        exponentielle[i] = exponentielle[i - 255]
    return exponentielle, logarithme


_GF_EXP, _GF_LOG = _construire_tables_gf()


def _gf_mul(a: int, b: int) -> int:
    """Multiplie deux éléments de GF(2⁸)."""
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


#: Cache des polynômes générateurs, indexé par le nombre de codewords de contrôle.
_GENERATEURS: dict[int, tuple[int, ...]] = {}


def _generateur(degre: int) -> tuple[int, ...]:
    """Renvoie le polynôme générateur ``(x - α⁰)(x - α¹)…`` de degré donné.

    Les coefficients sont rangés du degré le plus élevé au plus faible ; le
    coefficient de tête vaut toujours 1.
    """
    if degre not in _GENERATEURS:
        poly: list[int] = [1]
        for i in range(degre):
            # Multiplication du polynôme courant par (x + αⁱ) dans GF(2⁸).
            suivant = [0] * (len(poly) + 1)
            alpha = _GF_EXP[i]
            for k, coefficient in enumerate(poly):
                suivant[k] ^= coefficient  # décalage : multiplication par x
                suivant[k + 1] ^= _gf_mul(coefficient, alpha)
            poly = suivant
        _GENERATEURS[degre] = tuple(poly)
    return _GENERATEURS[degre]


def _reste_reed_solomon(donnees: Sequence[int], longueur: int) -> list[int]:
    """Calcule les ``longueur`` codewords de contrôle d'un bloc de données.

    Implémentation classique par registre à décalage : le reste de la division
    du message multiplié par x^longueur par le polynôme générateur.
    """
    generateur = _generateur(longueur)
    reste = [0] * longueur
    for octet in donnees:
        facteur = octet ^ reste[0]
        del reste[0]
        reste.append(0)
        if facteur:
            for i in range(longueur):
                reste[i] ^= _gf_mul(generateur[i + 1], facteur)
    return reste


# ---------------------------------------------------------------------------
# Codes BCH : information de format et de version
# ---------------------------------------------------------------------------


def _bch(donnees: int, poly: int, bits_donnees: int, bits_controle: int) -> int:
    """Calcule un code BCH systématique : données suivies du reste de division.

    ``poly`` est le polynôme générateur, de degré ``bits_controle``, donné avec
    son bit de tête en position ``bits_controle``.
    """
    reste = donnees << bits_controle
    for bit in range(bits_donnees + bits_controle - 1, bits_controle - 1, -1):
        if reste & (1 << bit):
            reste ^= poly << (bit - bits_controle)
    return (donnees << bits_controle) | reste


def _info_format(niveau: str, masque: int) -> int:
    """Information de format sur 15 bits : niveau + masque, BCH(15,5), XOR 0x5412."""
    donnees = (_BITS_NIVEAU[niveau] << 3) | masque
    return _bch(donnees, _POLY_FORMAT, 5, 10) ^ _MASQUE_FORMAT


def _info_version(version: int) -> int:
    """Information de version sur 18 bits (versions 7 et suivantes) : BCH(18,6)."""
    return _bch(version, _POLY_VERSION, 6, 12)


# ---------------------------------------------------------------------------
# Encodage des données (mode octet)
# ---------------------------------------------------------------------------


def _niveau(ecc: str) -> str:
    """Normalise et valide le niveau de correction demandé."""
    if not isinstance(ecc, str):
        raise TypeError("ecc doit être une chaîne parmi 'L', 'M', 'Q', 'H'")
    niveau = ecc.strip().upper()
    if niveau not in _NIVEAUX:
        raise ValueError(f"niveau de correction inconnu : {ecc!r} (attendu : L, M, Q ou H)")
    return niveau


def _codewords_donnees(version: int, niveau: str) -> int:
    """Nombre de codewords de données disponibles pour une version et un niveau."""
    return sum(nombre * donnees for nombre, _total, donnees in _BLOCS_CORRECTION[version][niveau])


def _bits_longueur(version: int) -> int:
    """Taille de l'indicateur de longueur en mode octet (table 3)."""
    return 8 if version <= 9 else 16


def _capacite_octets(version: int, niveau: str) -> int:
    """Nombre maximal d'octets encodables en mode octet pour ce couple."""
    bits_disponibles = 8 * _codewords_donnees(version, niveau) - 4 - _bits_longueur(version)
    return max(bits_disponibles // 8, 0)


def _version_minimale(taille: int, niveau: str) -> int:
    """Plus petite version capable de contenir ``taille`` octets."""
    for version in range(1, VERSION_MAX + 1):
        if taille <= _capacite_octets(version, niveau):
            return version
    maximum = _capacite_octets(VERSION_MAX, niveau)
    raise ValueError(
        f"texte trop long : {taille} octets en UTF-8, maximum {maximum} "
        f"pour la version {VERSION_MAX} au niveau {niveau}"
    )


def _flux_donnees(donnees: bytes, version: int, niveau: str) -> list[int]:
    """Construit la suite de codewords de données du mode octet.

    Enchaîne l'indicateur de mode (0100), l'indicateur de longueur, les octets
    du texte, le terminateur, l'alignement sur l'octet puis les octets de
    remplissage 0xEC / 0x11 alternés (spécification, 7.4.9 et 7.4.10).

    Les bits de bourrage après le terminateur ne sont ajoutés que si le flux ne
    se termine pas sur une frontière d'octet ; voir ``BOURRAGE_COMPATIBLE_SEGNO``
    pour la variante qui reproduit segno.
    """
    codewords = _codewords_donnees(version, niveau)
    capacite_bits = 8 * codewords
    flux = 0b0100 << _bits_longueur(version) | len(donnees)
    if donnees:
        flux = flux << 8 * len(donnees) | int.from_bytes(donnees, "big")
    ecrits = 4 + _bits_longueur(version) + 8 * len(donnees)

    # Terminateur : au plus quatre zéros, dans la limite de la capacité restante.
    zeros = min(4, capacite_bits - ecrits)
    flux <<= zeros
    ecrits += zeros

    # Alignement sur la frontière d'octet (uniquement si nécessaire).
    if ecrits % 8 or BOURRAGE_COMPATIBLE_SEGNO:
        complement = 8 - ecrits % 8
        flux <<= complement
        ecrits += complement

    octets = bytearray(flux.to_bytes(ecrits // 8, "big"))
    del octets[codewords:]  # l'octet de bourrage peut déborder de la capacité
    # Octets de remplissage, en alternant 0xEC et 0x11.
    for i in range(codewords - len(octets)):
        octets.append(0xEC if i % 2 == 0 else 0x11)
    return list(octets)


def _codewords_finaux(donnees: Sequence[int], version: int, niveau: str) -> list[int]:
    """Découpe en blocs, ajoute les contrôles puis entrelace (7.6).

    Les codewords de données sont lus bloc par bloc (colonnes du tableau de
    blocs), suivis des codewords de contrôle lus de la même façon.
    """
    blocs_donnees: list[list[int]] = []
    blocs_controle: list[list[int]] = []
    position = 0
    for nombre, total, taille in _BLOCS_CORRECTION[version][niveau]:
        for _ in range(nombre):
            bloc = list(donnees[position : position + taille])
            position += taille
            blocs_donnees.append(bloc)
            blocs_controle.append(_reste_reed_solomon(bloc, total - taille))
    if position != len(donnees):  # pragma: no cover - garde-fou interne
        raise AssertionError("répartition des codewords incohérente")

    entrelaces: list[int] = []
    for i in range(max(len(bloc) for bloc in blocs_donnees)):
        entrelaces.extend(bloc[i] for bloc in blocs_donnees if i < len(bloc))
    for i in range(max(len(bloc) for bloc in blocs_controle)):
        entrelaces.extend(bloc[i] for bloc in blocs_controle if i < len(bloc))
    return entrelaces


# ---------------------------------------------------------------------------
# Construction de la matrice
# ---------------------------------------------------------------------------


def _matrice_de_base(version: int) -> tuple[list[list[bool]], list[list[bool]]]:
    """Crée la matrice des motifs fonctionnels et le masque des zones réservées.

    Renvoie ``(modules, reserve)``. ``reserve[i][j]`` vaut ``True`` pour tout
    module qui n'appartient pas à la zone de données : motifs de positionnement,
    séparateurs, motifs de synchronisation, motifs d'alignement, module sombre et
    zones réservées aux informations de format et de version. Ces zones sont
    initialisées à clair, ce qui correspond à l'état évalué lors du choix du
    masque (l'information de format n'est écrite qu'ensuite, cf. 7.8).
    """
    taille = 17 + 4 * version
    modules = [[False] * taille for _ in range(taille)]
    reserve = [[False] * taille for _ in range(taille)]

    def poser(ligne: int, colonne: int, sombre: bool) -> None:
        modules[ligne][colonne] = sombre
        reserve[ligne][colonne] = True

    # Motifs de positionnement (7 × 7) et séparateurs (bord clair d'un module).
    for ligne_origine, colonne_origine in ((0, 0), (0, taille - 7), (taille - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                ligne = ligne_origine + dr
                colonne = colonne_origine + dc
                if not (0 <= ligne < taille and 0 <= colonne < taille):
                    continue
                if 0 <= dr <= 6 and 0 <= dc <= 6:
                    # Anneau extérieur sombre, anneau clair, cœur 3 × 3 sombre.
                    sombre = (
                        dr in (0, 6)
                        or dc in (0, 6)
                        or (2 <= dr <= 4 and 2 <= dc <= 4)
                    )
                else:
                    sombre = False  # séparateur
                poser(ligne, colonne, sombre)

    # Motifs de synchronisation : ligne 6 et colonne 6, un module sur deux.
    for i in range(8, taille - 8):
        poser(6, i, i % 2 == 0)
        poser(i, 6, i % 2 == 0)

    # Motifs d'alignement (5 × 5), sauf sur les trois motifs de positionnement.
    positions = _POSITIONS_ALIGNEMENT[version]
    if positions:
        premier, dernier = positions[0], positions[-1]
        coins = {(premier, premier), (premier, dernier), (dernier, premier)}
        for centre_ligne in positions:
            for centre_colonne in positions:
                if (centre_ligne, centre_colonne) in coins:
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        sombre = max(abs(dr), abs(dc)) != 1
                        poser(centre_ligne + dr, centre_colonne + dc, sombre)

    # Zones réservées à l'information de format (15 modules, deux copies).
    for i in range(9):
        if i != 6:  # la ligne / colonne 6 porte le motif de synchronisation
            poser(8, i, False)
            poser(i, 8, False)
    for i in range(8):
        poser(8, taille - 1 - i, False)
    for i in range(7):
        poser(taille - 1 - i, 8, False)
    poser(taille - 8, 8, False)  # module sombre, fixé plus tard

    # Zones réservées à l'information de version (versions 7 et suivantes).
    if version >= 7:
        for i in range(6):
            for k in range(3):
                poser(taille - 11 + k, i, False)
                poser(i, taille - 11 + k, False)

    return modules, reserve


def _placer_codewords(
    modules: list[list[bool]], reserve: list[list[bool]], codewords: Sequence[int]
) -> None:
    """Place les codewords en zigzag, deux colonnes à la fois, de droite à gauche.

    Les bits restants après épuisement des codewords (bits de bourrage finaux)
    restent à clair (spécification, 7.7.3).
    """
    taille = len(modules)
    total_bits = 8 * len(codewords)
    index = 0
    monte = True
    colonne = taille - 1
    while colonne > 0:
        if colonne == 6:  # on saute la colonne de synchronisation
            colonne -= 1
        for k in range(taille):
            ligne = taille - 1 - k if monte else k
            for c in (colonne, colonne - 1):
                if reserve[ligne][c]:
                    continue
                bit = False
                if index < total_bits:
                    bit = bool((codewords[index >> 3] >> (7 - (index & 7))) & 1)
                modules[ligne][c] = bit
                index += 1
        monte = not monte
        colonne -= 2


# ---------------------------------------------------------------------------
# Masquage des données
# ---------------------------------------------------------------------------


def _masque_0(i: int, j: int) -> bool:
    return (i + j) % 2 == 0


def _masque_1(i: int, j: int) -> bool:
    return i % 2 == 0


def _masque_2(i: int, j: int) -> bool:
    return j % 3 == 0


def _masque_3(i: int, j: int) -> bool:
    return (i + j) % 3 == 0


def _masque_4(i: int, j: int) -> bool:
    return (i // 2 + j // 3) % 2 == 0


def _masque_5(i: int, j: int) -> bool:
    return (i * j) % 2 + (i * j) % 3 == 0


def _masque_6(i: int, j: int) -> bool:
    return ((i * j) % 2 + (i * j) % 3) % 2 == 0


def _masque_7(i: int, j: int) -> bool:
    return ((i + j) % 2 + (i * j) % 3) % 2 == 0


#: Conditions de masquage, table 10 de la spécification (indice = numéro du masque).
_MASQUES: Final[tuple[Callable[[int, int], bool], ...]] = (
    _masque_0,
    _masque_1,
    _masque_2,
    _masque_3,
    _masque_4,
    _masque_5,
    _masque_6,
    _masque_7,
)


def _appliquer_masque(
    modules: list[list[bool]], reserve: list[list[bool]], masque: int
) -> None:
    """Applique (ou retire) un masque : XOR sur les seuls modules de données."""
    fonction = _MASQUES[masque]
    for i, ligne in enumerate(modules):
        reserve_ligne = reserve[i]
        for j in range(len(ligne)):
            if not reserve_ligne[j] and fonction(i, j):
                ligne[j] = not ligne[j]


def _penalite_series(sequence: Sequence[bool]) -> int:
    """Règle 1 : suites de 5 modules ou plus de même couleur (3 + longueur - 5)."""
    score = 0
    longueur = 1
    for i in range(1, len(sequence)):
        if sequence[i] == sequence[i - 1]:
            longueur += 1
        else:
            if longueur >= 5:
                score += longueur - 2
            longueur = 1
    if longueur >= 5:
        score += longueur - 2
    return score


def _penalite_motif(sequence: Sequence[bool]) -> int:
    """Règle 3 : motif 1:1:3:1:1 clair-sombre-clair-sombre-clair.

    Le motif compte 40 points lorsqu'il est précédé ou suivi d'une zone claire de
    quatre modules. Les bords du symbole sont traités comme clairs : la zone
    silencieuse prolonge le symbole.
    """
    score = 0
    taille = len(sequence)
    longueur_motif = len(_MOTIF_PENALITE)
    i = 0
    while i + longueur_motif <= taille:
        if tuple(sequence[i : i + longueur_motif]) == _MOTIF_PENALITE:
            avant = sequence[max(i - 4, 0) : i]
            apres = sequence[i + longueur_motif : i + longueur_motif + 4]
            bord = i == 0 or i + longueur_motif == taille
            if bord or not any(avant) or not any(apres):
                score += 40
                i += longueur_motif
                continue
            # Motif non entouré de clair : on reprend après les trois modules
            # sombres centraux pour ne pas manquer un motif imbriqué.
            i += 4
            continue
        i += 1
    return score


def _penalite(modules: list[list[bool]]) -> int:
    """Score de pénalité total (règles 1 à 4, spécification 7.8.3)."""
    taille = len(modules)
    score = 0
    sombres = 0

    for i in range(taille):
        ligne = modules[i]
        colonne = [modules[j][i] for j in range(taille)]
        for sequence in (ligne, colonne):
            score += _penalite_series(sequence)
            score += _penalite_motif(sequence)
        sombres += sum(ligne)

    # Règle 2 : chaque bloc 2 × 2 uniforme vaut 3 points.
    for i in range(taille - 1):
        ligne = modules[i]
        suivante = modules[i + 1]
        for j in range(taille - 1):
            if ligne[j] == ligne[j + 1] == suivante[j] == suivante[j + 1]:
                score += 3

    # Règle 4 : écart de la proportion de modules sombres par rapport à 50 %, en
    # tranches de 5 % (10 points par tranche). Le calcul est mené en entiers : le
    # quotient est exact, y compris sur une borne, que la norme ne tranche pas.
    ecart = 10 * abs(2 * sombres - taille * taille) // (taille * taille)
    score += 10 * ecart
    return score


def _choisir_masque(
    modules: list[list[bool]], reserve: list[list[bool]]
) -> tuple[int, list[list[bool]]]:
    """Essaie les huit masques et retient le score de pénalité le plus faible.

    En cas d'égalité, le plus petit numéro de masque est conservé.
    """
    meilleur_masque = 0
    meilleur_score: int | None = None
    meilleure_matrice: list[list[bool]] = []
    for masque in range(8):
        candidat = [ligne[:] for ligne in modules]
        _appliquer_masque(candidat, reserve, masque)
        score = _penalite(candidat)
        if meilleur_score is None or score < meilleur_score:
            meilleur_masque, meilleur_score, meilleure_matrice = masque, score, candidat
    return meilleur_masque, meilleure_matrice


# ---------------------------------------------------------------------------
# Écriture des informations de format et de version
# ---------------------------------------------------------------------------


def _ecrire_format(modules: list[list[bool]], niveau: str, masque: int) -> None:
    """Écrit les deux copies de l'information de format (7.9) et le module sombre."""
    taille = len(modules)
    info = _info_format(niveau, masque)
    # bits[i] = bit de poids i (bit 0 = poids faible).
    bits = [(info >> i) & 1 for i in range(15)]

    # Première copie : colonne 8 (bits 0 à 7), puis ligne 8 (bits 14 à 7).
    for i in range(8):
        ligne = i if i < 6 else i + 1  # on saute la ligne de synchronisation
        modules[ligne][8] = bool(bits[i])
    for i in range(8):
        colonne = i if i < 6 else i + 1
        modules[8][colonne] = bool(bits[14 - i])

    # Seconde copie : ligne 8 côté droit (bits 0 à 7), colonne 8 vers le bas.
    for i in range(8):
        modules[8][taille - 1 - i] = bool(bits[i])
    for i in range(7):
        modules[taille - 1 - i][8] = bool(bits[14 - i])

    modules[taille - 8][8] = True  # module toujours sombre


def _ecrire_version(modules: list[list[bool]], version: int) -> None:
    """Écrit les deux copies de l'information de version (versions 7 et plus)."""
    if version < 7:
        return
    taille = len(modules)
    info = _info_version(version)
    for i in range(6):
        for k in range(3):
            bit = bool((info >> (3 * i + k)) & 1)
            modules[taille - 11 + k][i] = bit  # bloc inférieur gauche
            modules[i][taille - 11 + k] = bit  # bloc supérieur droit


# ---------------------------------------------------------------------------
# API publique
# ---------------------------------------------------------------------------


def _construire(
    donnees: bytes, version: int, niveau: str, masque: int | None = None
) -> list[list[bool]]:
    """Construit la matrice complète pour une version et un masque donnés.

    Pipeline complet : codewords de données, blocs de contrôle et entrelacement,
    placement en zigzag, masquage (choisi automatiquement si ``masque`` est
    ``None``), puis informations de format et de version.
    """
    codewords = _codewords_finaux(_flux_donnees(donnees, version, niveau), version, niveau)
    modules, reserve = _matrice_de_base(version)
    _placer_codewords(modules, reserve, codewords)
    if masque is None:
        masque, modules = _choisir_masque(modules, reserve)
    else:
        _appliquer_masque(modules, reserve, masque)
    _ecrire_format(modules, niveau, masque)
    _ecrire_version(modules, version)
    return modules


def matrix(text: str, ecc: str = "M") -> list[list[bool]]:
    """Renvoie la matrice des modules du QR code de ``text``.

    :param text: texte à encoder, converti en UTF-8 (mode octet).
    :param ecc: niveau de correction d'erreurs ``"L"``, ``"M"``, ``"Q"`` ou ``"H"``.
    :returns: liste de lignes de booléens, ``True`` pour un module noir, sans la
        marge blanche. La taille vaut ``17 + 4 * version``.
    :raises ValueError: si ``text`` est vide, trop long pour la version 10, ou si
        ``ecc`` est inconnu.
    """
    niveau = _niveau(ecc)
    if not isinstance(text, str):
        raise TypeError("text doit être une chaîne de caractères")
    donnees = text.encode("utf-8")
    if not donnees:
        raise ValueError("le texte à encoder ne peut pas être vide")

    version = _version_minimale(len(donnees), niveau)
    return _construire(donnees, version, niveau)


def _echapper(valeur: str) -> str:
    """Échappe une valeur destinée à un attribut XML."""
    return (
        valeur.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def svg(
    text: str,
    size: int = 256,
    ecc: str = "M",
    margin: int = 4,
    dark: str = "#000",
    light: str = "transparent",
) -> str:
    """Renvoie le QR code sous forme d'élément ``<svg>`` autonome.

    :param text: texte à encoder.
    :param size: largeur et hauteur en pixels de l'élément produit.
    :param ecc: niveau de correction d'erreurs ``"L"``, ``"M"``, ``"Q"`` ou ``"H"``.
    :param margin: largeur de la zone silencieuse, en modules (4 recommandé).
    :param dark: couleur des modules sombres (tout format CSS accepté par SVG).
    :param light: couleur du fond ; ``"transparent"`` laisse le fond vide.
    :returns: le balisage SVG, sans déclaration XML.
    :raises ValueError: si ``size`` n'est pas strictement positif ou ``margin`` négatif.
    """
    if size <= 0:
        raise ValueError("size doit être strictement positif")
    if margin < 0:
        raise ValueError("margin ne peut pas être négatif")

    modules = matrix(text, ecc)
    cote = len(modules)
    dimension = cote + 2 * margin

    # Chaque plage horizontale de modules sombres devient une sous-forme d'un
    # seul chemin, ce qui garde le document compact et net.
    sous_formes: list[str] = []
    for i, ligne in enumerate(modules):
        j = 0
        while j < cote:
            if not ligne[j]:
                j += 1
                continue
            debut = j
            while j < cote and ligne[j]:
                j += 1
            longueur = j - debut
            sous_formes.append(f"M{margin + debut} {margin + i}h{longueur}v1h-{longueur}z")

    parties = [
        '<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{size}" height="{size}" viewBox="0 0 {dimension} {dimension}" '
        'shape-rendering="crispEdges" role="img">',
        f'<rect width="{dimension}" height="{dimension}" fill="{_echapper(light)}"/>',
    ]
    if sous_formes:
        parties.append(f'<path fill="{_echapper(dark)}" d="{"".join(sous_formes)}"/>')
    parties.append("</svg>")
    return "".join(parties)


def data_uri(text: str, size: int = 256, ecc: str = "M") -> str:
    """Renvoie le QR code en URI de données SVG encodée en base64.

    Pratique pour une balise ``<img src=...>`` ou un champ JSON autonome.
    """
    contenu = svg(text, size=size, ecc=ecc)
    encode = base64.b64encode(contenu.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{encode}"
