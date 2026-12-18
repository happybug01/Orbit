"""Tests d'Ed25519 : vecteurs RFC 8032, aller-retour, rejets, comparaison OpenSSL."""

from __future__ import annotations

import unittest

from orbit import ed25519


class RfcVectors(unittest.TestCase):
    def test_vector_1_empty(self):
        seed = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        public = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        signature = bytes.fromhex(
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555f"
            "b8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
        )
        self.assertEqual(ed25519.public_key(seed), public)
        self.assertEqual(ed25519.sign(seed, b""), signature)
        self.assertTrue(ed25519.verify(public, signature, b""))
        self.assertFalse(ed25519.verify(public, signature, b"x"))

    def test_vector_2_one_byte(self):
        seed = bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
        public = bytes.fromhex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
        signature = bytes.fromhex(
            "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
            "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
        )
        self.assertEqual(ed25519.public_key(seed), public)
        self.assertEqual(ed25519.sign(seed, b"\x72"), signature)
        self.assertTrue(ed25519.verify(public, signature, b"\x72"))


class RoundTrip(unittest.TestCase):
    def test_sign_verify(self):
        for size in (0, 1, 32, 1000):
            seed, public = ed25519.keypair()
            message = bytes(range(256)) * (size // 256) + b"x" * (size % 256)
            signature = ed25519.sign(seed, message)
            self.assertEqual(len(signature), 64)
            self.assertTrue(ed25519.verify(public, signature, message))
            self.assertFalse(ed25519.verify(public, signature, message + b"!"))

    def test_deterministic(self):
        seed = b"\x07" * 32
        self.assertEqual(ed25519.sign(seed, b"orbit"), ed25519.sign(seed, b"orbit"))

    def test_tampering(self):
        seed, public = ed25519.keypair()
        signature = bytearray(ed25519.sign(seed, b"manifeste"))
        for index in (0, 31, 32, 63):
            broken = bytearray(signature)
            broken[index] ^= 0x01
            self.assertFalse(ed25519.verify(public, bytes(broken), b"manifeste"), index)

    def test_small_order_and_degenerate_keys(self):
        """Une clé ou un R d'ordre faible ne doit jamais valider une signature."""
        self.assertFalse(ed25519.verify(b"\x00" * 32, b"\x00" * 64, b"x"))
        self.assertFalse(ed25519.verify(b"\x01" + b"\x00" * 31, b"\x00" * 64, b"x"))
        self.assertFalse(ed25519.verify(b"\x01" + b"\x00" * 31, b"\x01" + b"\x00" * 63, b"x"))
        self.assertFalse(ed25519.verify(b"\x00" * 32, b"\xff" * 64, b"y"))

    def test_wrong_lengths(self):
        self.assertFalse(ed25519.verify(b"", b"", b""))
        self.assertFalse(ed25519.verify(b"\x02" * 31, b"\x03" * 64, b"z"))
        with self.assertRaises(ValueError):
            ed25519.sign(b"trop court", b"z")

    def test_openssl_agreement(self):
        """Si `cryptography` est présent, les signatures doivent être identiques."""
        try:
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        except Exception:
            self.skipTest("cryptography absent")
        for index in range(4):
            seed = bytes([index + 1]) * 32
            message = b"orbit-" + bytes([index])
            reference = Ed25519PrivateKey.from_private_bytes(seed).sign(message)
            self.assertEqual(ed25519.sign(seed, message), reference)
            public = Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw
            )
            self.assertEqual(ed25519.public_key(seed), public)
            self.assertTrue(ed25519.verify(public, reference, message))

    def test_keypair(self):
        seed, public = ed25519.keypair()
        self.assertEqual(len(seed), 32)
        self.assertEqual(ed25519.public_key(seed), public)
        self.assertEqual(len(ed25519.fingerprint(public)), 16)


if __name__ == "__main__":
    unittest.main()
