"""Tests des primitives cryptographiques (vecteurs RFC + propriétés)."""

from __future__ import annotations

import unittest

from orbit import crypto


class TestX25519(unittest.TestCase):
    # RFC 7748, §5.2
    A = bytes.fromhex("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a")
    A_PUB = bytes.fromhex("8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a")
    B = bytes.fromhex("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb")
    B_PUB = bytes.fromhex("de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f")
    SHARED = bytes.fromhex("4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742")

    def test_rfc_vector(self):
        self.assertEqual(crypto.x25519_public(self.A), self.A_PUB)
        self.assertEqual(crypto.x25519_public(self.B), self.B_PUB)
        self.assertEqual(crypto.x25519(self.A, self.B_PUB), self.SHARED)
        self.assertEqual(crypto.x25519(self.B, self.A_PUB), self.SHARED)

    def test_exchange(self):
        alice, bob = crypto.new_private_key(), crypto.new_private_key()
        self.assertEqual(
            crypto.x25519(alice, crypto.x25519_public(bob)),
            crypto.x25519(bob, crypto.x25519_public(alice)),
        )

    def test_invalid_length(self):
        with self.assertRaises(ValueError):
            crypto.x25519(b"short", b"\x00" * 32)


class TestChaCha20Block(unittest.TestCase):
    def test_unrolled_matches_reference(self):
        import os

        for index in range(50):
            key, nonce = os.urandom(32), os.urandom(12)
            counter = index * 977
            self.assertEqual(
                crypto._chacha20_block(key, counter, nonce),
                crypto._chacha20_block_reference(key, counter, nonce),
                f"bloc {index} divergent",
            )

    def test_keystream_advances(self):
        key, nonce = crypto.new_private_key(), bytes(12)
        first = crypto._chacha20_block(key, 0, nonce)
        second = crypto._chacha20_block(key, 1, nonce)
        self.assertNotEqual(first, second)
        self.assertEqual(len(first), 64)


class TestChaCha20Poly1305(unittest.TestCase):
    # RFC 8439, §2.8.2
    KEY = bytes.fromhex("808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9f")
    NONCE = bytes.fromhex("070000004041424344454647")
    AAD = bytes.fromhex("50515253c0c1c2c3c4c5c6c7")
    PLAIN = (
        b"Ladies and Gentlemen of the class of '99: If I could offer you only one tip "
        b"for the future, sunscreen would be it."
    )
    SEALED = bytes.fromhex(
        "d31a8d34648e60db7b86afbc53ef7ec2a4aded51296e08fea9e2b5a736ee62d6"
        "3dbea45e8ca9671282fafb69da92728b1a71de0a9e060b2905d6a5b67ecd3b36"
        "92ddbd7f2d778b8c9803aee328091b58fab324e4fad675945585808b4831d7bc"
        "3ff4def08e4b7a9de576d26586cec64b6116"
        "1ae10b594f09e26a7e902ecbd0600691"
    )

    def test_rfc_vector(self):
        self.assertEqual(
            crypto.chacha20_poly1305_seal(self.KEY, self.NONCE, self.PLAIN, self.AAD),
            self.SEALED,
        )
        self.assertEqual(
            crypto.chacha20_poly1305_open(self.KEY, self.NONCE, self.SEALED, self.AAD),
            self.PLAIN,
        )

    def test_tamper_rejected(self):
        sealed = bytearray(self.SEALED)
        sealed[-1] ^= 0xFF
        with self.assertRaises(ValueError):
            crypto.chacha20_poly1305_open(self.KEY, self.NONCE, bytes(sealed), self.AAD)

    def test_empty_message(self):
        sealed = crypto.chacha20_poly1305_seal(self.KEY, self.NONCE, b"", b"")
        self.assertEqual(len(sealed), crypto.TAG_SIZE)
        self.assertEqual(crypto.chacha20_poly1305_open(self.KEY, self.NONCE, sealed, b""), b"")

    def test_random_roundtrip(self):
        for size in (1, 63, 64, 65, 4096, 100_000):
            key, nonce = crypto.new_private_key(), bytes(12)
            data = bytes((i * 7 + size) % 256 for i in range(size))
            sealed = crypto.chacha20_poly1305_seal(key, nonce, data, b"ad")
            self.assertNotEqual(sealed[:size], data)
            self.assertEqual(crypto.chacha20_poly1305_open(key, nonce, sealed, b"ad"), data)


class TestKdf(unittest.TestCase):
    def test_hkdf_lengths(self):
        ikm = bytes(range(22)) * 2
        salt = b"\x00\x01\x02\x03"
        info = b"orbit"
        output = crypto.hkdf(ikm, salt, info, 96)
        self.assertEqual(len(output), 96)
        self.assertEqual(output[:32], crypto.hkdf(ikm, salt, info, 32))
        self.assertNotEqual(output[:32], output[32:64])

    def test_sas_is_six_digits_and_stable(self):
        shared = crypto.new_private_key()
        code = crypto.sas_code(shared)
        self.assertEqual(len(code), 6)
        self.assertTrue(code.isdigit())
        self.assertEqual(code, crypto.sas_code(shared))
        self.assertNotEqual(code, crypto.sas_code(crypto.new_private_key()))

    def test_fingerprint_format(self):
        label = crypto.fingerprint(crypto.new_private_key())
        self.assertEqual(len(label.split()), 4)


if __name__ == "__main__":
    unittest.main()
