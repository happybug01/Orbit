"""Primitives cryptographiques d'Orbit, sans aucune dépendance externe.

Contenu :
  * X25519 (RFC 7748)          -> échange de clés
  * HKDF-SHA256 (RFC 5869)     -> dérivation de clés / code d'appairage
  * ChaCha20-Poly1305 (RFC 8439) -> chiffrement authentifié des trames

Si le paquet `cryptography` est installé, il est utilisé automatiquement
(beaucoup plus rapide pour les gros fichiers). Le code pur Python reste le
chemin par défaut afin qu'Orbit fonctionne sur une machine nue.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import struct

try:  # accélérateur optionnel
    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey,
        X25519PublicKey,
    )
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
    _FAST = True
except Exception:  # pragma: no cover - dépend de l'environnement
    _FAST = False

TAG_SIZE = 16
KEY_SIZE = 32
NONCE_SIZE = 12


def has_fast_backend() -> bool:
    return _FAST


# --------------------------------------------------------------------------
# X25519
# --------------------------------------------------------------------------

_P = 2**255 - 19
_A24 = 121665


def _clamp(k: bytes) -> int:
    b = bytearray(k)
    b[0] &= 248
    b[31] &= 127
    b[31] |= 64
    return int.from_bytes(bytes(b), "little")


def _x25519_scalar_mult(k: int, u: int) -> int:
    """Montgomery ladder (RFC 7748, §5)."""
    x1 = u % _P
    x2, z2 = 1, 0
    x3, z3 = x1, 1
    swap = 0
    for t in reversed(range(255)):
        kt = (k >> t) & 1
        swap ^= kt
        if swap:
            x2, x3 = x3, x2
            z2, z3 = z3, z2
        swap = kt
        a = (x2 + z2) % _P
        aa = a * a % _P
        b = (x2 - z2) % _P
        bb = b * b % _P
        e = (aa - bb) % _P
        c = (x3 + z3) % _P
        d = (x3 - z3) % _P
        da = d * a % _P
        cb = c * b % _P
        x3 = (da + cb) % _P
        x3 = x3 * x3 % _P
        z3 = (da - cb) % _P
        z3 = z3 * z3 % _P * x1 % _P
        x2 = aa * bb % _P
        z2 = e * (aa + _A24 * e) % _P
    if swap:
        x2, x3 = x3, x2
        z2, z3 = z3, z2
    return x2 * pow(z2, _P - 2, _P) % _P


def x25519(priv: bytes, peer_pub: bytes) -> bytes:
    """Calcule le secret partagé X25519 (32 octets)."""
    if len(priv) != 32 or len(peer_pub) != 32:
        raise ValueError("clé X25519 de taille invalide")
    if _FAST:
        try:
            sk = X25519PrivateKey.from_private_bytes(priv)
            return sk.exchange(X25519PublicKey.from_public_bytes(peer_pub))
        except Exception:
            pass
    u = int.from_bytes(peer_pub, "little") & ((1 << 255) - 1)
    out = _x25519_scalar_mult(_clamp(priv), u)
    return out.to_bytes(32, "little")


def x25519_public(priv: bytes) -> bytes:
    return x25519(priv, (9).to_bytes(32, "little"))


def new_private_key() -> bytes:
    return os.urandom(32)


# --------------------------------------------------------------------------
# HKDF-SHA256
# --------------------------------------------------------------------------


def hkdf(ikm: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    if salt == b"":
        salt = b"\x00" * 32
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    out = b""
    t = b""
    counter = 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes([counter]), hashlib.sha256).digest()
        out += t
        counter += 1
    return out[:length]


# --------------------------------------------------------------------------
# ChaCha20 (RFC 8439 §2.3)
# --------------------------------------------------------------------------

_SIGMA = (0x61707865, 0x3320646E, 0x79622D32, 0x6B206574)
_MASK = 0xFFFFFFFF


def _rotl32(v: int, c: int) -> int:
    return ((v << c) | (v >> (32 - c))) & _MASK


_REF_QR = (
    (0, 4, 8, 12), (1, 5, 9, 13), (2, 6, 10, 14), (3, 7, 11, 15),
    (0, 5, 10, 15), (1, 6, 11, 12), (2, 7, 8, 13), (3, 4, 9, 14),
)


def _chacha20_block_reference(key: bytes, counter: int, nonce: bytes) -> bytes:
    """Implémentation lisible (lente), utilisée comme référence de test."""
    state = list(_SIGMA)
    state += list(struct.unpack("<8I", key))
    state.append(counter & _MASK)
    state += list(struct.unpack("<3I", nonce))
    x = state[:]
    for _ in range(10):
        for a, b, c, d in _REF_QR:
            x[a] = (x[a] + x[b]) & _MASK
            x[d] = _rotl32(x[d] ^ x[a], 16)
            x[c] = (x[c] + x[d]) & _MASK
            x[b] = _rotl32(x[b] ^ x[c], 12)
            x[a] = (x[a] + x[b]) & _MASK
            x[d] = _rotl32(x[d] ^ x[a], 8)
            x[c] = (x[c] + x[d]) & _MASK
            x[b] = _rotl32(x[b] ^ x[c], 7)
    return struct.pack("<16I", *[(x[i] + state[i]) & _MASK for i in range(16)])


def _build_block_function():
    """Génère une version déroulée du bloc ChaCha20.

    Le cœur de ChaCha20 est une suite fixe d'additions et de rotations. Décrite
    avec des boucles, elle coûte très cher en Python ; déroulée une fois pour
    toutes à l'import, elle va environ trois fois plus vite.
    """
    ops = []
    for _ in range(10):
        for a, b, c, d in _REF_QR:
            ops.extend(
                [
                    f"x{a} = (x{a} + x{b}) & M",
                    f"_t = x{d} ^ x{a}",
                    f"x{d} = ((_t << 16) | (_t >> 16)) & M",
                    f"x{c} = (x{c} + x{d}) & M",
                    f"_t = x{b} ^ x{c}",
                    f"x{b} = ((_t << 12) | (_t >> 20)) & M",
                    f"x{a} = (x{a} + x{b}) & M",
                    f"_t = x{d} ^ x{a}",
                    f"x{d} = ((_t << 8) | (_t >> 24)) & M",
                    f"x{c} = (x{c} + x{d}) & M",
                    f"_t = x{b} ^ x{c}",
                    f"x{b} = ((_t << 7) | (_t >> 25)) & M",
                ]
            )
    lines = [
        "def _block(key, counter, nonce):",
        "    k0, k1, k2, k3, k4, k5, k6, k7 = U8(key)",
        "    n0, n1, n2 = U3(nonce)",
        "    x0, x1, x2, x3 = 0x61707865, 0x3320646E, 0x79622D32, 0x6B206574",
        "    x4, x5, x6, x7, x8, x9, x10, x11 = k0, k1, k2, k3, k4, k5, k6, k7",
        "    x12 = counter & M",
        "    x13, x14, x15 = n0, n1, n2",
        "    s0, s1, s2, s3 = x0, x1, x2, x3",
        "    s4, s5, s6, s7 = x4, x5, x6, x7",
        "    s8, s9, s10, s11 = x8, x9, x10, x11",
        "    s12, s13, s14, s15 = x12, x13, x14, x15",
        *(f"    {op}" for op in ops),
        "    return PACK((x0 + s0) & M, (x1 + s1) & M, (x2 + s2) & M, (x3 + s3) & M,",
        "                (x4 + s4) & M, (x5 + s5) & M, (x6 + s6) & M, (x7 + s7) & M,",
        "                (x8 + s8) & M, (x9 + s9) & M, (x10 + s10) & M, (x11 + s11) & M,",
        "                (x12 + s12) & M, (x13 + s13) & M, (x14 + s14) & M, (x15 + s15) & M)",
        "",
    ]
    namespace = {
        "M": _MASK,
        "U8": struct.Struct("<8I").unpack,
        "U3": struct.Struct("<3I").unpack,
        "PACK": struct.Struct("<16I").pack,
    }
    exec(compile("\n".join(lines), "<chacha20-block>", "exec"), namespace)
    return namespace["_block"]


_chacha20_block = _build_block_function()


def chacha20_xor(key: bytes, counter: int, nonce: bytes, data: bytes) -> bytes:
    if len(key) != 32 or len(nonce) != 12:
        raise ValueError("clé/nonce ChaCha20 invalide")
    if not data:
        return b""
    blocks = [
        _chacha20_block(key, counter + index, nonce)
        for index in range((len(data) + 63) // 64)
    ]
    keystream = b"".join(blocks)[: len(data)]
    # XOR en un seul entier : bien plus rapide que de traiter octet par octet.
    mixed = int.from_bytes(data, "little") ^ int.from_bytes(keystream, "little")
    return mixed.to_bytes(len(data), "little")


def chacha20_poly1305_seal(key: bytes, nonce: bytes, plaintext: bytes, aad: bytes = b"") -> bytes:
    """Renvoie chiffré || tag (tag de 16 octets à la fin)."""
    if _FAST:
        try:
            return ChaCha20Poly1305(key).encrypt(nonce, plaintext, aad)
        except Exception:
            pass
    otk = _chacha20_block(key, 0, nonce)[:32]
    ct = chacha20_xor(key, 1, nonce, plaintext)
    tag = _poly1305_tag(otk, _aead_mac_data(aad, ct))
    return ct + tag


def chacha20_poly1305_open(key: bytes, nonce: bytes, sealed: bytes, aad: bytes = b"") -> bytes:
    if _FAST:
        try:
            return ChaCha20Poly1305(key).decrypt(nonce, sealed, aad)
        except Exception:
            raise ValueError("authentification échouée")
    if len(sealed) < TAG_SIZE:
        raise ValueError("trame trop courte")
    ct, tag = sealed[:-TAG_SIZE], sealed[-TAG_SIZE:]
    otk = _chacha20_block(key, 0, nonce)[:32]
    expected = _poly1305_tag(otk, _aead_mac_data(aad, ct))
    if not hmac.compare_digest(tag, expected):
        raise ValueError("authentification échouée")
    return chacha20_xor(key, 1, nonce, ct)


def _aead_mac_data(aad: bytes, ct: bytes) -> bytes:
    out = bytearray(aad)
    out += b"\x00" * (-len(aad) % 16)
    out += ct
    out += b"\x00" * (-len(ct) % 16)
    out += struct.pack("<QQ", len(aad), len(ct))
    return bytes(out)


def _poly1305_tag(otk: bytes, msg: bytes) -> bytes:
    r = int.from_bytes(otk[:16], "little") & 0x0FFFFFFC0FFFFFFC0FFFFFFC0FFFFFFF
    s = int.from_bytes(otk[16:], "little")
    p = (1 << 130) - 5
    acc = 0
    for i in range(0, len(msg), 16):
        block = msg[i : i + 16]
        n = int.from_bytes(block + b"\x01", "little")
        acc = ((acc + n) * r) % p
    acc = (acc + s) % (1 << 128)
    return acc.to_bytes(16, "little")


# --------------------------------------------------------------------------
# Divers
# --------------------------------------------------------------------------


def fingerprint(pubkey: bytes) -> str:
    """Empreinte lisible d'une clé publique (identification humaine)."""
    digest = hashlib.sha256(pubkey).hexdigest().upper()
    return " ".join(digest[i : i + 4] for i in range(0, 16, 4))


def sas_code(shared: bytes, info: bytes = b"orbit-sas-v1") -> str:
    """Code court à 6 chiffres, identique des deux côtés (comparaison humaine)."""
    digest = hkdf(shared, b"orbit-pairing", info, 8)
    value = int.from_bytes(digest[:6], "big") % 1_000_000
    return f"{value:06d}"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
