"""Tests du système de mise à jour : manifeste signé, archive vérifiée, bascule."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from orbit import ed25519
from orbit.config import Store
from orbit.updater import (
    UpdateError,
    Updater,
    build_manifest,
    canonical_bytes,
    is_newer,
    parse_version,
    platform_key,
    sign_manifest,
    verify_manifest,
)


class VersionTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_version("1.2.3"), (1, 2, 3, 1))
        self.assertEqual(parse_version("v2.0.0-rc1"), (2, 0, 0, 0))
        self.assertEqual(parse_version("1.2"), (1, 2, 0, 1))

    def test_order(self):
        self.assertTrue(is_newer("1.0.1", "1.0.0"))
        self.assertTrue(is_newer("1.10.0", "1.9.9"))
        self.assertFalse(is_newer("1.0.0", "1.0.0"))
        self.assertFalse(is_newer("2.0.0-rc1", "2.0.0"))
        self.assertTrue(is_newer("2.0.0", "2.0.0-rc1"))

    def test_invalid(self):
        with self.assertRaises(UpdateError):
            parse_version("version inconnue")


class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.seed, self.public = ed25519.keypair(b"\x11" * 32)
        self.payload = {
            "schema": 1,
            "app": "Orbit",
            "channel": "stable",
            "version": "1.2.0",
            "released_at": 1700000000.0,
            "notes": "Nouveautés",
            "assets": {"macos-universal": {"url": "x", "sha256": "a" * 64, "size": 1}},
        }

    def test_roundtrip(self):
        signed = sign_manifest(self.payload, self.seed)
        self.assertTrue(verify_manifest(signed, self.public))

    def test_canonical_is_stable(self):
        reordered = {key: self.payload[key] for key in reversed(list(self.payload))}
        self.assertEqual(canonical_bytes(self.payload), canonical_bytes(reordered))
        self.assertNotIn(b"signature", canonical_bytes({**self.payload, "signature": "zzz"}))

    def test_any_field_change_breaks_signature(self):
        signed = sign_manifest(self.payload, self.seed)
        for field, value in (("version", "9.9.9"), ("notes", "autre"), ("released_at", 1.0)):
            tampered = dict(signed, **{field: value})
            self.assertFalse(verify_manifest(tampered, self.public), field)
        asset_tampered = json.loads(json.dumps(signed))
        asset_tampered["assets"]["macos-universal"]["sha256"] = "b" * 64
        self.assertFalse(verify_manifest(asset_tampered, self.public))

    def test_wrong_key(self):
        other = ed25519.keypair(b"\x22" * 32)[1]
        self.assertFalse(verify_manifest(sign_manifest(self.payload, self.seed), other))

    def test_missing_or_broken_signature(self):
        self.assertFalse(verify_manifest(self.payload, self.public))
        self.assertFalse(verify_manifest(dict(self.payload, signature="pas du base64 !"), self.public))


class PlatformTest(unittest.TestCase):
    def test_names(self):
        key = platform_key()
        self.assertIn(key, {"macos-universal", "windows-x64", "windows-arm64", "linux-x64", "linux-arm64"})


def _make_zip(path: Path, files: dict[str, str]) -> None:
    with zipfile.ZipFile(path, "w") as bundle:
        for name, content in files.items():
            bundle.writestr(name, content)


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "home")
        self.seed, self.public = ed25519.keypair(b"\x33" * 32)
        self.version = "9.9.9"

        # L'asset doit correspondre à la plateforme du runner : Windows et
        # Linux ne doivent pas recevoir un manifeste réservé à macOS.
        self.archive = self.root / f"Orbit-{platform_key()}.zip"
        _make_zip(self.archive, {"Orbit.app/Contents/Info.plist": "nouvelle version"})

        manifest = build_manifest(
            version=self.version,
            assets=[self.archive],
            notes="Corrections",
            base_url="",
            seed=self.seed,
        )
        # URL locales (file://) pour ne pas dépendre du réseau
        for asset in manifest["assets"].values():
            asset["url"] = self.archive.as_uri()
        manifest = sign_manifest({k: v for k, v in manifest.items() if k != "signature"}, self.seed)
        self.manifest_path = self.root / "latest.json"
        self.manifest_path.write_text(json.dumps(manifest))

    def tearDown(self):
        self.tmp.cleanup()

    def updater(self, **kwargs) -> Updater:
        return Updater(
            self.store,
            manifest_url=self.manifest_path.as_uri(),
            public_key_hex=self.public.hex(),
            **kwargs,
        )

    def test_check_available(self):
        result = self.updater().check()
        self.assertTrue(result.ok, result.error)
        self.assertTrue(result.available)
        self.assertEqual(result.version, self.version)
        self.assertEqual(result.asset.sha256, Updater._sha256(self.archive))

    def test_check_rejects_bad_signature(self):
        payload = json.loads(self.manifest_path.read_text())
        payload["version"] = "99.0.0"
        self.manifest_path.write_text(json.dumps(payload))
        result = self.updater().check()
        self.assertFalse(result.ok)
        self.assertFalse(result.available)
        self.assertIn("signature", result.error)

    def test_check_rejects_unknown_schema(self):
        payload = json.loads(self.manifest_path.read_text())
        payload["schema"] = 7
        self.manifest_path.write_text(json.dumps(payload))
        self.assertFalse(self.updater().check().ok)

    def test_not_configured(self):
        updater = Updater(self.store, manifest_url="", public_key_hex="")
        self.assertFalse(updater.configured())
        self.assertIn("configurée", updater.check().error)

    def test_download_and_stage(self):
        updater = self.updater()
        result = updater.check()
        progress = []
        archive = updater.download(result.asset, progress=lambda r, d: progress.append(r))
        self.assertTrue(archive.is_file())
        self.assertEqual(Updater._sha256(archive), result.asset.sha256)
        self.assertTrue(progress)
        staged = updater.stage(archive, self.version)
        self.assertTrue((staged / "Orbit.app" / "Contents" / "Info.plist").is_file())

    def test_download_rejects_wrong_digest(self):
        updater = self.updater()
        result = updater.check()
        result.asset.sha256 = "0" * 64
        with self.assertRaises(UpdateError):
            updater.download(result.asset)

    def test_zip_slip_is_refused(self):
        evil = self.root / "evil.zip"
        _make_zip(evil, {"../échap.txt": "x"})
        with self.assertRaises(UpdateError):
            self.updater().stage(evil, "1.0.0")
        self.assertFalse((self.root / "échap.txt").exists())

    def test_install_requires_packaged_app(self):
        updater = self.updater()
        result = updater.check()
        archive = updater.download(result.asset)
        staged = updater.stage(archive, self.version)
        with mock.patch("orbit.updater.install_root", return_value=None):
            with self.assertRaises(UpdateError):
                updater.install(staged)


class ApplyTest(unittest.TestCase):
    """Bascule réelle des fichiers, sans lancer d'application."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.target = self.root / "Applications" / "Orbit.app"
        (self.target / "Contents").mkdir(parents=True)
        (self.target / "Contents" / "version.txt").write_text("ancienne")
        self.payload = self.root / "staging" / "Orbit.app"
        (self.payload / "Contents").mkdir(parents=True)
        (self.payload / "Contents" / "version.txt").write_text("nouvelle")
        self.backup = self.root / "backup"

    def tearDown(self):
        self.tmp.cleanup()

    def test_apply_replaces_and_backs_up(self):
        from orbit.updater import apply_update

        code = apply_update(self.payload, self.target, wait_pid=0, relaunch=False, backup_root=self.backup)
        self.assertEqual(code, 0)
        self.assertEqual((self.target / "Contents" / "version.txt").read_text(), "nouvelle")
        backups = list(self.backup.glob("*/Orbit.app/Contents/version.txt"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), "ancienne")

    def test_rollback_restores_previous(self):
        from orbit.updater import apply_update

        apply_update(self.payload, self.target, 0, relaunch=False, backup_root=self.backup)
        saved = next(self.backup.glob("*/Orbit.app"))
        code = apply_update(saved, self.target, 0, relaunch=False, backup_root=self.backup)
        self.assertEqual(code, 0)
        self.assertEqual((self.target / "Contents" / "version.txt").read_text(), "ancienne")

    def test_missing_payload(self):
        from orbit.updater import apply_update

        code = apply_update(self.root / "absent", self.target, 0, relaunch=False, backup_root=self.backup)
        self.assertEqual(code, 3)

    def test_wait_for_exit(self):
        from orbit.updater import wait_for_exit

        self.assertTrue(wait_for_exit(0, timeout=1))
        self.assertFalse(wait_for_exit(os.getpid(), timeout=0.6))

    def test_backup_follows_active_home(self):
        """La sauvegarde doit aller dans le dossier de configuration actif."""
        from orbit.updater import apply_update

        home = self.root / "home-utilisateur"
        with mock.patch.dict(os.environ, {"ORBIT_HOME": str(home)}):
            code = apply_update(self.payload, self.target, 0, relaunch=False)
        self.assertEqual(code, 0)
        self.assertTrue(list((home / "updates" / "backup").glob("*/Orbit.app")))

    def test_failed_copy_restores_previous_version(self):
        """Une copie interrompue ne doit pas laisser un bundle à moitié remplacé."""
        from orbit.updater import apply_update

        def exploding_copytree(source, destination, **kwargs):
            Path(destination).mkdir(parents=True, exist_ok=True)
            (Path(destination) / "partiel.txt").write_text("moitié")
            raise OSError("disque plein")

        with mock.patch("orbit.updater.shutil.copytree", side_effect=exploding_copytree):
            code = apply_update(self.payload, self.target, 0, relaunch=False, backup_root=self.backup)
        self.assertEqual(code, 4)
        self.assertEqual((self.target / "Contents" / "version.txt").read_text(), "ancienne")
        self.assertFalse((self.target / "partiel.txt").exists())


class HelperEntryTest(unittest.TestCase):
    def test_without_flag(self):
        from orbit.updater import maybe_run_helper

        self.assertFalse(maybe_run_helper(["start"]))
        self.assertFalse(maybe_run_helper([]))

    def test_with_flag_runs_and_exits(self):
        from orbit.updater import maybe_run_helper

        with self.assertRaises(SystemExit) as ctx:
            maybe_run_helper(["--apply-update", "/inexistant", "/tmp/x", "0", "--no-relaunch"])
        self.assertEqual(ctx.exception.code, 3)


if __name__ == "__main__":
    unittest.main()


def _make_zip_with_links(path: Path, files: dict[str, str], links: dict[str, str]) -> None:
    """Écrit une archive zip contenant de vrais liens symboliques."""
    with zipfile.ZipFile(path, "w") as bundle:
        for name, content in files.items():
            bundle.writestr(name, content)
        for name, target in links.items():
            info = zipfile.ZipInfo(name)
            info.create_system = 3  # Unix, pour que le mode soit interprété
            info.external_attr = (0o120777 << 16)
            bundle.writestr(info, target)


class ArchiveLinkTest(unittest.TestCase):
    """Les bundles macOS contiennent des liens légitimes, mais pas hors de l'archive."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.updater = Updater(Store(self.root / "home"), manifest_url="", public_key_hex="")
        self.payload = self.root / "payload"
        self.payload.mkdir()
        (self.payload / "Orbit.app" / "Contents" / "Frameworks").mkdir(parents=True)
        (self.payload / "Orbit.app" / "Contents" / "Frameworks" / "Python").write_text("binaire")

    def tearDown(self):
        self.tmp.cleanup()

    def test_relative_link_inside_archive_is_kept(self):
        archive = self.root / "Orbit-macos-universal.zip"
        _make_zip_with_links(
            archive,
            {"Orbit.app/Contents/Frameworks/Python": "binaire"},
            {"Orbit.app/Contents/Resources/Python": "../Frameworks/Python"},
        )
        staged = self.updater.stage(archive, "3.0.0")
        link = staged / "Orbit.app" / "Contents" / "Resources" / "Python"
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), "../Frameworks/Python")
        self.assertEqual(link.resolve().read_text(), "binaire")

    def test_escaping_link_is_refused(self):
        archive = self.root / "Orbit-macos-universal.zip"
        _make_zip_with_links(
            archive,
            {"Orbit.app/Contents/Info.plist": "x"},
            {"Orbit.app/Contents/exploit": "../../../../../etc/passwd"},
        )
        with self.assertRaises(UpdateError) as caught:
            self.updater.stage(archive, "3.0.0")
        self.assertIn("lien", str(caught.exception))

    def test_absolute_link_is_refused(self):
        archive = self.root / "Orbit-macos-universal.zip"
        _make_zip_with_links(
            archive,
            {"Orbit.app/Contents/Info.plist": "x"},
            {"Orbit.app/Contents/absolu": "/etc/passwd"},
        )
        with self.assertRaises(UpdateError):
            self.updater.stage(archive, "3.0.0")

    def test_tar_relative_link_is_kept_and_escaping_refused(self):
        import io
        import tarfile

        def make(targets: dict[str, str]) -> Path:
            path = self.root / f"Orbit-linux-x64-{len(targets)}.tar.gz"
            with tarfile.open(path, "w:gz") as bundle:
                data = b"binaire"
                info = tarfile.TarInfo("Orbit/lib/version")
                info.size = len(data)
                bundle.addfile(info, io.BytesIO(data))
                for name, link in targets.items():
                    member = tarfile.TarInfo(name)
                    member.type = tarfile.SYMTYPE
                    member.linkname = link
                    bundle.addfile(member)
            return path

        kept = self.updater.stage(make({"Orbit/current": "lib/version"}), "3.0.1")
        self.assertTrue((kept / "Orbit" / "current").is_symlink())

        with self.assertRaises(UpdateError):
            self.updater.stage(make({"Orbit/evade": "../../../../etc/passwd"}), "3.0.2")


class AppEntryTest(unittest.TestCase):
    """Le binaire empaqueté doit exécuter l'assistant avant d'ouvrir la fenêtre."""

    def test_apply_update_flag_is_intercepted(self):
        try:
            from orbit import app as app_module
        except ImportError:  # tkinter absent (CI minimale)
            self.skipTest("tkinter indisponible")
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "Orbit.app"
            with self.assertRaises(SystemExit) as caught:
                app_module.main(["--apply-update", str(missing), str(Path(tmp) / "cible"), "0",
                                 "--no-relaunch"])
            # 3 = charge utile absente ; 2 serait une erreur d'argparse (option inconnue)
            self.assertEqual(caught.exception.code, 3)

    def test_helpful_parse_still_works(self):
        try:
            from orbit import app as app_module
        except ImportError:
            self.skipTest("tkinter indisponible")
        with self.assertRaises(SystemExit) as caught:
            app_module.main(["--inconnu"])
        self.assertEqual(caught.exception.code, 2)


class ExtractionModeTest(unittest.TestCase):
    """Les droits d'exécution doivent survivre à l'extraction (sinon plus de lancement)."""

    def test_zip_keeps_executable_bit(self):
        import zipfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "Orbit-macos-universal.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                info = zipfile.ZipInfo("Orbit.app/Contents/MacOS/Orbit")
                info.create_system = 3
                info.external_attr = (0o100755 << 16)
                bundle.writestr(info, "#!/bin/sh\n")
            updater = Updater(Store(root / "home"), manifest_url="", public_key_hex="")
            staged = updater.stage(archive, "4.0.0")
            executable = staged / "Orbit.app" / "Contents" / "MacOS" / "Orbit"
            self.assertTrue(os.access(executable, os.X_OK), oct(executable.stat().st_mode))
