"""Ed25519 (RFC 8032) en Python pur : signature et vérification.

Le système de mise à jour d'Orbit refuse tout manifeste qui n'est pas signé par
la clé de publication. Vérifier une signature ne demande que des additions et
des multiplications modulaires ; les implémenter ici évite d'ajouter une
dépendance au seul endroit du programme où la moindre dépendance serait une
surface d'attaque.

Le module n'est pas utilisé pour du chiffrement : uniquement pour signer (outil
de publication) et vérifier (client) des manifestes de mise à jour.
"""

from __future__ import annotations

import hashlib

# Courbe : -x² + y² = 1 + d·x²·y² sur F_q, avec q = 2²⁵⁵ - 19.
Q = 2**255 - 19
L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, Q - 2, Q)) % Q
_I = pow(2, (Q - 1) // 4, Q)

Point = tuple[int, int, int, int]  # coordonnées étendues (X, Y, Z, T)

_BX = 15112221349535400772501151409588531511454012693041857206046113283949847762202
_BY = 46316835694926478169428394003475163141307993866256225615783033603165251855960
BASE: Point = (_BX % Q, _BY % Q, 1, (_BX * _BY) % Q)
IDENTITY: Point = (0, 1, 1, 0)


# ---------------------------------------------------------------------------
# Arithmétique de courbe
# ---------------------------------------------------------------------------


def _add(p: Point, q: Point) -> Point:
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = ((y1 - x1) * (y2 - x2)) % Q
    b = ((y1 + x1) * (y2 + x2)) % Q
    c = (2 * t1 * t2 * _D) % Q
    d = (2 * z1 * z2) % Q
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % Q, g * h % Q, f * g % Q, e * h % Q)


def _double(p: Point) -> Point:
    x1, y1, z1, _ = p
    a = x1 * x1 % Q
    b = y1 * y1 % Q
    c = 2 * z1 * z1 % Q
    e = ((x1 + y1) * (x1 + y1) - a - b) % Q
    g = b - a
    f = g - c
    h = -a - b
    return (e * f % Q, g * h % Q, f * g % Q, e * h % Q)


def _mul(scalar: int, point: Point) -> Point:
    result = IDENTITY
    while scalar > 0:
        if scalar & 1:
            result = _add(result, point)
        point = _double(point)
        scalar >>= 1
    return result


def _encode(point: Point) -> bytes:
    x, y, z, _ = point
    zinv = pow(z, Q - 2, Q)
    x = x * zinv % Q
    y = y * zinv % Q
    encoded = y | ((x & 1) << 255)
    return encoded.to_bytes(32, "little")


def _decode(data: bytes) -> Point | None:
    if len(data) != 32:
        return None
    value = int.from_bytes(data, "little")
    sign = value >> 255
    y = value & ((1 << 255) - 1)
    if y >= Q:
        return None
    x_squared = (y * y - 1) * pow(_D * y * y + 1, Q - 2, Q) % Q
    if x_squared == 0:
        return None if sign else (0, y, 1, 0)
    x = pow(x_squared, (Q + 3) // 8, Q)
    if (x * x - x_squared) % Q != 0:
        x = x * _I % Q
    if (x * x - x_squared) % Q != 0:
        return None
    if (x & 1) != sign:
        x = Q - x
    return (x, y, 1, x * y % Q)


def _hash_to_scalar(*parts: bytes) -> int:
    digest = hashlib.sha512(b"".join(parts)).digest()
    return int.from_bytes(digest, "little") % L


# ---------------------------------------------------------------------------
# API publique
# ---------------------------------------------------------------------------


def public_key(seed: bytes) -> bytes:
    """Clé publique (32 octets) dérivée d'une graine secrète de 32 octets."""
    if len(seed) != 32:
        raise ValueError("graine Ed25519 de 32 octets attendue")
    digest = hashlib.sha512(seed).digest()
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    return _encode(_mul(scalar, BASE))


def sign(seed: bytes, message: bytes) -> bytes:
    """Signature détachée (64 octets) d'un message."""
    if len(seed) != 32:
        raise ValueError("graine Ed25519 de 32 octets attendue")
    digest = hashlib.sha512(seed).digest()
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    prefix = digest[32:]
    pub = _encode(_mul(scalar, BASE))
    r = _hash_to_scalar(prefix, message)
    r_point = _encode(_mul(r, BASE))
    k = _hash_to_scalar(r_point, pub, message)
    s = (r + k * scalar) % L
    return r_point + s.to_bytes(32, "little")


def _in_prime_subgroup(point: Point) -> bool:
    """Rejette les points d'ordre faible (identité et points de torsion).

    Un point est dans le sous-groupe d'ordre premier L si L·P est l'identité ;
    l'identité elle-même est exclue, sinon la clé publique nulle validerait
    n'importe quelle signature composée de zéros.
    """
    if point == IDENTITY or _encode(point) == _encode(IDENTITY):
        return False
    return _encode(_mul(L, point)) == _encode(IDENTITY)


def verify(public: bytes, signature: bytes, message: bytes) -> bool:
    """Vérifie une signature ; ne lève jamais, renvoie False en cas de doute."""
    if len(public) != 32 or len(signature) != 64:
        return False
    a_point = _decode(public)
    r_point = _decode(signature[:32])
    if a_point is None or r_point is None:
        return False
    if not _in_prime_subgroup(a_point) or not _in_prime_subgroup(r_point):
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= L:
        return False
    k = _hash_to_scalar(signature[:32], public, message)
    # S·B == R + k·A
    return _encode(_mul(s, BASE)) == _encode(_add(r_point, _mul(k, a_point)))


def keypair(seed: bytes | None = None) -> tuple[bytes, bytes]:
    """Renvoie (graine, clé publique) ; une graine aléatoire si non fournie."""
    import os

    seed = seed or os.urandom(32)
    return seed, public_key(seed)


def fingerprint(public: bytes) -> str:
    """Empreinte lisible d'une clé publique, pour la documentation."""
    return hashlib.sha256(public).hexdigest()[:16]
