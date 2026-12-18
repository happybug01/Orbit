"""Tests du module :mod:`orbit.qr` (unittest, bibliothèque standard uniquement).

Les empreintes SHA-256 figées ci-dessous ont été produites par ``orbit.qr`` puis
retrouvées à l'identique avec ``python-qrcode`` en forçant le même masque : elles
ne dépendent donc pas d'un bug d'une implémentation unique. Le cas « HELLO WORLD »
au niveau Q occupe exactement la capacité de la version 1 : il est, de ce fait,
identique à la sortie de ``segno`` et sert de référence connue.

Exécution ::

    python -m unittest tests.test_qr -v
    python tests/test_qr.py
"""

from __future__ import annotations

import ast
import base64
import hashlib
import pathlib
import sys
import unittest
import xml.etree.ElementTree

RACINE = pathlib.Path(__file__).resolve().parents[1]
if str(RACINE) not in sys.path:  # permet d'exécuter le fichier directement
    sys.path.insert(0, str(RACINE))

from orbit import qr  # noqa: E402

ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~/?:&=+"

#: Empreintes de matrices : (texte, niveau, version attendue, empreinte SHA-256).
EMPREINTES: tuple[tuple[str, str, int, str], ...] = (
    ("HELLO WORLD", "Q", 1, "7dde2e7cd1825ca01e2991318140b079bc9f0f4d8bfd00a2cdabb866129495ac"),
    ("HELLO WORLD", "L", 1, "0bb0e1cba45ef4477bfe860de3762e1e354daeae61907ceb769914d72312def5"),
    (
        "https://exemple.fr",
        "M",
        2,
        "b874f691697f9285113772e47030178991981b4a302514fec9a9f2b2b9ea63c9",
    ),
    (
        "https://orbit.local/join?token=abc123&session=42",
        "M",
        4,
        "647c63a7683233cc282f7620d97151582a1109e768ddb0ec1cbd7c44bc86a6da",
    ),
    (
        "Bonjour, ça va ? Élise — naïve œuvre, garçon, Noël",
        "Q",
        5,
        "052c55d6c8d4c999b9af840dd730bd35ccc190e6b9f17dd5260124144b213502",
    ),
    (
        "Orbit 🛰️ décollage 🚀",
        "H",
        4,
        "4119a363046bfac9787fc874947c942c868125981c4afd9044590fc7caab3f3c",
    ),
    ("0123456789" * 3, "Q", 3, "5721582a79a6da0d1f9360cbb9dd319c255e0754aba3fa884ac3b71962c86a81"),
    (" ", "H", 1, "d45c75e5cf107b961a0034bf0527f9a3b786eb2c5936368856ddf21127d964d4"),
)

#: Une longueur de texte par version, au niveau L : (longueur, version, empreinte).
EMPREINTES_VERSIONS: tuple[tuple[int, int, str], ...] = (
    (17, 1, "1d752093c8555dbfeeed844e79778dd8471b63489705fdcce32536650ad305c9"),
    (30, 2, "2909b09a54fb916c659c9019e442d7a9f5df83905528441fa361e593cee7c135"),
    (50, 3, "96cbe7d926170aed954f9402175c18854922e19cf0b937a4ac6b8456d274d1ef"),
    (75, 4, "01904087352825e60bab484fb5f8a003228e7b8758ef1dc56fef45fa0c1c7170"),
    (100, 5, "895d45ba53d67a2b81efcfc2e22cf071c7376b456124ba9f62c47f705b378111"),
    (130, 6, "d16a3df74305d10be3619a0b9ae05cb03eeb77585a2bc5ccf9deadf235bbf8e0"),
    (150, 7, "6286eea128fa540114fed2d0d506139cafc09a12085b80c9289ba82b185f3d70"),
    (190, 8, "791f4b4cf7955dff38fc4d740171a454aca2eafb9ca3441e54b3e63d99395d0b"),
    (225, 9, "9fcc57ea6d44a1abf112800d3ec45e36e5948168881f63c9fda3e05200d41966"),
    (270, 10, "ca33b4f87c32a39c75f3e1ec67165492b6b6226e7d21c5ef2b1f991df96ec72a"),
)

#: Capacités maximales de la version 10 : (longueur, niveau, version, empreinte).
EMPREINTES_CAPACITES: tuple[tuple[int, str, int, str], ...] = (
    (119, "H", 10, "fdf6885cc8413416d9b095a99baf65ac9b7fa20305dae37a329f6d5440b20ff2"),
    (151, "Q", 10, "181397036e252b8d7d592464b4956b3d2c1d7f38a5e9ea75452a878058f3b472"),
    (200, "M", 10, "3a79a112e8b8c7c452d7500dbab1a29923a2c4474b0ded3fb1714a717b9e811e"),
)

#: Empreintes produites par segno, reproduites par ``BOURRAGE_COMPATIBLE_SEGNO``.
EMPREINTES_SEGNO: tuple[tuple[str, str, int, str], ...] = (
    ("a", "L", 1, "f509ff1d9498cb8bba84eee2ef7c696e89a0cac196cfb7a883b83e5a1a8c6d2b"),
    ("HELLO WORLD", "Q", 1, "7dde2e7cd1825ca01e2991318140b079bc9f0f4d8bfd00a2cdabb866129495ac"),
    (
        "https://exemple.fr",
        "M",
        2,
        "51beb5e345fa8afce4bf8b8bbce59ca5511d0794e4881c6bf01504acf6b50711",
    ),
)

#: Scores de pénalité des huit masques, contrôlés avec segno.encoder.evaluate_mask.
PENALITES: dict[tuple[str, str], list[int]] = {
    ("HELLO WORLD", "Q"): [1183, 1197, 1170, 1088, 1097, 1128, 1166, 1146],
    ("https://exemple.fr", "M"): [1291, 1275, 1261, 1288, 1227, 1291, 1266, 1267],
}


def empreinte(matrice: list[list[bool]]) -> str:
    """Empreinte SHA-256 canonique d'une matrice (une ligne de 0/1 par rangée)."""
    texte = "\n".join("".join("1" if module else "0" for module in ligne) for ligne in matrice)
    return hashlib.sha256(texte.encode("ascii")).hexdigest()


def texte_ascii(longueur: int) -> str:
    """Texte déterministe, identique à celui qui a produit les empreintes figées."""
    return "".join(ALPHABET[(i * 11 + 1) % len(ALPHABET)] for i in range(longueur))


def candidats(texte: str, ecc: str) -> list[list[list[bool]]]:
    """Matrices finales pour les huit masques, sans le choix automatique.

    Reconstruit le pipeline à partir des fonctions internes afin de vérifier que
    ``matrix`` retient bien le masque de plus faible pénalité.
    """
    niveau = ecc.strip().upper()
    donnees = texte.encode("utf-8")
    version = qr._version_minimale(len(donnees), niveau)
    modules, reserve = qr._matrice_de_base(version)
    codewords = qr._codewords_finaux(
        qr._flux_donnees(donnees, version, niveau), version, niveau
    )
    qr._placer_codewords(modules, reserve, codewords)
    resultats: list[list[list[bool]]] = []
    for masque in range(8):
        candidat = [ligne[:] for ligne in modules]
        qr._appliquer_masque(candidat, reserve, masque)
        qr._ecrire_format(candidat, niveau, masque)
        qr._ecrire_version(candidat, version)
        resultats.append(candidat)
    return resultats


def scores(texte: str, ecc: str) -> list[int]:
    """Scores de pénalité des huit masques, calculés avant écriture du format."""
    niveau = ecc.strip().upper()
    donnees = texte.encode("utf-8")
    version = qr._version_minimale(len(donnees), niveau)
    modules, reserve = qr._matrice_de_base(version)
    codewords = qr._codewords_finaux(
        qr._flux_donnees(donnees, version, niveau), version, niveau
    )
    qr._placer_codewords(modules, reserve, codewords)
    resultats = []
    for masque in range(8):
        candidat = [ligne[:] for ligne in modules]
        qr._appliquer_masque(candidat, reserve, masque)
        resultats.append(qr._penalite(candidat))
    return resultats


def masque_retenu(texte: str, ecc: str) -> int:
    """Numéro du masque retenu par ``matrix`` (le plus petit en cas d'égalité)."""
    table = scores(texte, ecc)
    return min(range(8), key=lambda m: table[m])


def lire_format(matrice: list[list[bool]]) -> tuple[int, int]:
    """Relit les deux copies de l'information de format (valeur 15 bits)."""
    taille = len(matrice)
    premiere = 0
    for i in range(8):  # colonne 8, bits 0 à 7
        ligne = i if i < 6 else i + 1
        premiere |= int(matrice[ligne][8]) << i
    for i in range(8):  # ligne 8, bits 14 à 7
        colonne = i if i < 6 else i + 1
        premiere |= int(matrice[8][colonne]) << (14 - i)
    seconde = 0
    for i in range(8):  # ligne 8 côté droit, bits 0 à 7
        seconde |= int(matrice[8][taille - 1 - i]) << i
    for i in range(7):  # colonne 8 vers le bas, bits 14 à 8
        seconde |= int(matrice[taille - 1 - i][8]) << (14 - i)
    return premiere, seconde


def lire_version(matrice: list[list[bool]]) -> tuple[int, int]:
    """Relit les deux copies de l'information de version (valeur 18 bits)."""
    taille = len(matrice)
    bas_gauche = 0
    haut_droit = 0
    for i in range(6):
        for k in range(3):
            bit = 3 * i + k
            bas_gauche |= int(matrice[taille - 11 + k][i]) << bit
            haut_droit |= int(matrice[i][taille - 11 + k]) << bit
    return bas_gauche, haut_droit


class TestFluxDeDonnees(unittest.TestCase):
    """Encodage du mode octet, Reed-Solomon et remplissage."""

    def test_reed_solomon_exemple_de_la_norme(self) -> None:
        """Annexe I de l'ISO/IEC 18004 : « 01234567 » en 1-M, 10 codewords de contrôle."""
        donnees = [
            0x10, 0x20, 0x0C, 0x56, 0x61, 0x80, 0xEC, 0x11,
            0xEC, 0x11, 0xEC, 0x11, 0xEC, 0x11, 0xEC, 0x11,
        ]
        attendu = [0xA5, 0x24, 0xD4, 0xC1, 0xED, 0x36, 0xC7, 0x87, 0x2C, 0x55]
        self.assertEqual(qr._reste_reed_solomon(donnees, 10), attendu)

    def test_tables_de_codewords(self) -> None:
        """Capacités de la norme : données par version/niveau et total par version."""
        attendu = {
            1: {"L": 19, "M": 16, "Q": 13, "H": 9},
            2: {"L": 34, "M": 28, "Q": 22, "H": 16},
            5: {"L": 108, "M": 86, "Q": 62, "H": 46},
            7: {"L": 156, "M": 124, "Q": 88, "H": 66},
            10: {"L": 274, "M": 216, "Q": 154, "H": 122},
        }
        for version, niveaux in attendu.items():
            for niveau, valeur in niveaux.items():
                self.assertEqual(
                    qr._codewords_donnees(version, niveau), valeur, f"v{version}{niveau}"
                )
        totaux = {1: 26, 2: 44, 3: 70, 4: 100, 5: 134, 6: 172, 7: 196, 8: 242, 9: 292, 10: 346}
        for version, total in totaux.items():
            for niveau in "LMQH":
                blocs = qr._BLOCS_CORRECTION[version][niveau]
                self.assertEqual(sum(n * t for n, t, _d in blocs), total, f"v{version}{niveau}")

    def test_terminateur_et_remplissage(self) -> None:
        """Mode octet, un caractère : mode 0100, longueur, donnée, puis EC/11."""
        codewords = qr._flux_donnees(b"a", 1, "L")
        self.assertEqual(len(codewords), 19)
        # 0100 + longueur 00000001 + 01100001 + terminateur 0000, soit 24 bits.
        self.assertEqual(codewords[:3], [0x40, 0x16, 0x10])
        # Aucun octet nul : la spécification n'ajoute pas de bourrage quand le
        # flux est déjà aligné sur l'octet (7.4.10).
        self.assertEqual(codewords[3], 0xEC)
        self.assertEqual(codewords[4], 0x11)
        self.assertEqual(codewords[3::2], [0xEC] * 8)

    def test_remplissage_compatible_segno(self) -> None:
        """La bascule de compatibilité reproduit l'octet de bourrage de segno."""
        ancien = qr.BOURRAGE_COMPATIBLE_SEGNO
        qr.BOURRAGE_COMPATIBLE_SEGNO = True
        try:
            codewords = qr._flux_donnees(b"a", 1, "L")
        finally:
            qr.BOURRAGE_COMPATIBLE_SEGNO = ancien
        self.assertEqual(len(codewords), 19)
        self.assertEqual(codewords[:3], [0x40, 0x16, 0x10])
        self.assertEqual(codewords[3], 0x00)
        self.assertEqual(codewords[4], 0xEC)
        self.assertEqual(qr.matrix("a", "L"), qr.matrix("a", "L"))


class TestMatrice(unittest.TestCase):
    """Matrices de référence, choix de version et de masque, structure."""

    def test_empreintes_de_reference(self) -> None:
        for texte, niveau, version, digest in EMPREINTES:
            with self.subTest(texte=texte, niveau=niveau):
                matrice = qr.matrix(texte, niveau)
                self.assertEqual(len(matrice), 17 + 4 * version)
                self.assertEqual(empreinte(matrice), digest)

    def test_une_version_par_longueur(self) -> None:
        for longueur, version, digest in EMPREINTES_VERSIONS:
            with self.subTest(longueur=longueur):
                texte = texte_ascii(longueur)
                matrice = qr.matrix(texte, "L")
                self.assertEqual(len(matrice), 17 + 4 * version)
                self.assertEqual(empreinte(matrice), digest)

    def test_capacites_maximales(self) -> None:
        for longueur, niveau, version, digest in EMPREINTES_CAPACITES:
            with self.subTest(longueur=longueur, niveau=niveau):
                texte = texte_ascii(longueur)
                matrice = qr.matrix(texte, niveau)
                self.assertEqual(len(matrice), 17 + 4 * version)
                self.assertEqual(empreinte(matrice), digest)

    def test_reference_connue_hello_world(self) -> None:
        """« HELLO WORLD » en 1-Q occupe exactement la capacité : référence segno."""
        matrice = qr.matrix("HELLO WORLD", "Q")
        self.assertEqual(len(matrice), 21)
        self.assertEqual(
            empreinte(matrice),
            "7dde2e7cd1825ca01e2991318140b079bc9f0f4d8bfd00a2cdabb866129495ac",
        )
        self.assertEqual(masque_retenu("HELLO WORLD", "Q"), 3)

    def test_masque_de_penalite_minimale(self) -> None:
        """Le masque retenu est bien celui du score minimal (règles 1 à 4)."""
        for (texte, niveau), table in PENALITES.items():
            with self.subTest(texte=texte, niveau=niveau):
                self.assertEqual(scores(texte, niveau), table)
                retenu = min(range(8), key=lambda m: table[m])
                self.assertEqual(masque_retenu(texte, niveau), retenu)
                self.assertEqual(qr.matrix(texte, niveau), candidats(texte, niveau)[retenu])

    def test_information_de_format(self) -> None:
        """Les deux copies du format décodent le bon niveau et le bon masque."""
        for texte, niveau in (("HELLO WORLD", "Q"), ("https://exemple.fr", "M"), ("a", "H")):
            with self.subTest(texte=texte, niveau=niveau):
                matrice = qr.matrix(texte, niveau)
                attendu = qr._info_format(niveau, masque_retenu(texte, niveau))
                self.assertEqual(lire_format(matrice), (attendu, attendu))

    def test_information_de_version(self) -> None:
        """Les deux copies de la version sont cohérentes à partir de la version 7."""
        for longueur in (150, 190, 270):
            texte = texte_ascii(longueur)
            matrice = qr.matrix(texte, "L")
            version = (len(matrice) - 17) // 4
            self.assertGreaterEqual(version, 7)
            attendu = qr._info_version(version)
            self.assertEqual(lire_version(matrice), (attendu, attendu))

    def test_version_minimale_et_limite(self) -> None:
        """La version retenue est la plus petite qui contient les octets UTF-8."""
        self.assertEqual(qr._capacite_octets(1, "L"), 17)
        self.assertEqual(qr._capacite_octets(10, "H"), 119)
        for niveau in "LMQH":
            capacite = qr._capacite_octets(1, niveau)
            self.assertEqual(len(qr.matrix("a" * capacite, niveau)), 21)
            if capacite + 1 <= qr._capacite_octets(qr.VERSION_MAX, niveau):
                self.assertEqual(len(qr.matrix("a" * (capacite + 1), niveau)), 25)
        # 271 octets tiennent en version 10 au niveau L, 272 non.
        self.assertEqual(len(qr.matrix("a" * 271, "L")), 57)
        with self.assertRaises(ValueError):
            qr.matrix("a" * 272, "L")

    def test_longueur_en_octets_utf8(self) -> None:
        """Les caractères accentués comptent pour leur poids UTF-8."""
        deux_octets = "é" * 8  # 16 octets en UTF-8, 8 caractères
        self.assertEqual(len(qr.matrix(deux_octets, "L")), 17 + 4 * 1)
        self.assertEqual(len(qr.matrix("a" * 16, "L")), 17 + 4 * 1)
        self.assertEqual(len(qr.matrix("é" * 9, "L")), 17 + 4 * 2)
        self.assertNotEqual(qr.matrix("é", "L"), qr.matrix("e", "L"))

    def test_motifs_fixes(self) -> None:
        """Motifs de positionnement, séparateurs, synchronisation, module sombre."""
        for longueur in (1, 17, 50, 130, 200):
            texte = texte_ascii(longueur)
            matrice = qr.matrix(texte, "M")
            taille = len(matrice)
            with self.subTest(taille=taille):
                for ligne0, colonne0 in ((0, 0), (0, taille - 7), (taille - 7, 0)):
                    for dr in range(7):
                        for dc in range(7):
                            attendu = (
                                dr in (0, 6)
                                or dc in (0, 6)
                                or (2 <= dr <= 4 and 2 <= dc <= 4)
                            )
                            self.assertEqual(
                                matrice[ligne0 + dr][colonne0 + dc], attendu, "motif"
                            )
                # Séparateurs : bande claire d'un module le long des motifs.
                for i in range(8):
                    self.assertFalse(matrice[7][i])
                    self.assertFalse(matrice[i][7])
                    self.assertFalse(matrice[7][taille - 1 - i])
                    self.assertFalse(matrice[i][taille - 8])
                # Motif de synchronisation : alternance à partir du module 8.
                for i in range(8, taille - 8):
                    self.assertEqual(matrice[6][i], i % 2 == 0)
                    self.assertEqual(matrice[i][6], i % 2 == 0)
                # Module sombre et information de version réservée.
                self.assertTrue(matrice[taille - 8][8])

    def test_erreurs_de_parametres(self) -> None:
        with self.assertRaises(ValueError):
            qr.matrix("")
        with self.assertRaises(ValueError):
            qr.matrix("ok", "X")
        with self.assertRaises(TypeError):
            qr.matrix(b"ok")  # type: ignore[arg-type]
        self.assertEqual(qr.matrix("ok", "m"), qr.matrix("ok", "M"))

    def test_determinisme_et_independance(self) -> None:
        """Deux appels donnent le même résultat, sans état partagé."""
        premier = qr.matrix("https://exemple.fr", "M")
        second = qr.matrix("https://exemple.fr", "M")
        self.assertEqual(premier, second)
        self.assertIsNot(premier, second)
        premier[0][0] = not premier[0][0]
        self.assertEqual(qr.matrix("https://exemple.fr", "M"), second)


class TestCompatibiliteSegno(unittest.TestCase):
    """Reproduction à l'identique de la bibliothèque de référence segno."""

    def test_empreintes_segno(self) -> None:
        ancien = qr.BOURRAGE_COMPATIBLE_SEGNO
        qr.BOURRAGE_COMPATIBLE_SEGNO = True
        try:
            for texte, niveau, version, digest in EMPREINTES_SEGNO:
                with self.subTest(texte=texte, niveau=niveau):
                    matrice = qr.matrix(texte, niveau)
                    self.assertEqual(len(matrice), 17 + 4 * version)
                    self.assertEqual(empreinte(matrice), digest)
        finally:
            qr.BOURRAGE_COMPATIBLE_SEGNO = ancien


class TestRendu(unittest.TestCase):
    """Document SVG et URI de données."""

    def test_svg_structure(self) -> None:
        matrice = qr.matrix("https://exemple.fr", "M")
        taille = len(matrice)
        document = qr.svg("https://exemple.fr", size=320, ecc="M", margin=4, dark="#123456")
        self.assertTrue(document.startswith("<svg "))
        self.assertTrue(document.endswith("</svg>"))
        self.assertIn('width="320"', document)
        self.assertIn('height="320"', document)
        self.assertIn(f'viewBox="0 0 {taille + 8} {taille + 8}"', document)
        # Document XML bien formé : un fond puis un unique chemin.
        racine = xml.etree.ElementTree.fromstring(document)
        self.assertTrue(racine.tag.endswith("svg"))
        self.assertEqual(
            [enfant.tag.rsplit("}", 1)[-1] for enfant in racine], ["rect", "path"]
        )
        self.assertIn('fill="#123456"', document)
        self.assertEqual(document.count("<path"), 1)
        self.assertEqual(qr.svg("x", margin=0).count('viewBox="0 0 21 21"'), 1)
        # Autant de sous-formes que de plages horizontales sombres.
        plages = sum(
            1
            for ligne in matrice
            for i, module in enumerate(ligne)
            if module and (i == 0 or not ligne[i - 1])
        )
        self.assertEqual(document.count("M"), plages)

    def test_svg_echappement(self) -> None:
        document = qr.svg("ok", dark='#000"&<>', light="white")
        self.assertIn("&quot;&amp;&lt;&gt;", document)
        self.assertNotIn('#000"&<>', document)

    def test_svg_parametres_invalides(self) -> None:
        with self.assertRaises(ValueError):
            qr.svg("ok", size=0)
        with self.assertRaises(ValueError):
            qr.svg("ok", margin=-1)

    def test_data_uri(self) -> None:
        uri = qr.data_uri("https://exemple.fr", size=64, ecc="M")
        prefixe = "data:image/svg+xml;base64,"
        self.assertTrue(uri.startswith(prefixe))
        decode = base64.b64decode(uri[len(prefixe) :]).decode("utf-8")
        self.assertEqual(decode, qr.svg("https://exemple.fr", size=64, ecc="M"))

    def test_aucune_dependance_externe(self) -> None:
        """Le module n'importe que des éléments de la bibliothèque standard."""
        source = (RACINE / "orbit" / "qr.py").read_text(encoding="utf-8")
        arbre = ast.parse(source)
        importes: set[str] = set()
        for noeud in ast.walk(arbre):
            if isinstance(noeud, ast.Import):
                importes.update(alias.name.split(".")[0] for alias in noeud.names)
            elif isinstance(noeud, ast.ImportFrom) and noeud.module:
                importes.add(noeud.module.split(".")[0])
        self.assertEqual(importes, {"__future__", "base64", "typing"})
        self.assertNotIn("socket", source)
        self.assertNotIn("urllib", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
