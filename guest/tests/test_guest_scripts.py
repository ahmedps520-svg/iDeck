"""Tests for guest helper scripts that run inside Linux (library listing,
provisioning hash checks, kernel extraction)."""
import gzip
import importlib
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "guest" / "rootfs" / "usr" / "lib" / "ideck"))
sys.path.insert(0, str(ROOT / "tools"))


class ProvisionStepStateTests(unittest.TestCase):
    def test_optional_failure_is_a_warning(self):
        import provision
        c = lambda cid, ok, req: {"id": cid, "ok": ok, "required": req, "detail": ""}
        self.assertEqual(provision.step_state([c("opengl", True, True), c("vulkan", True, False)]), "done")
        self.assertEqual(provision.step_state([c("opengl", True, True), c("vulkan", False, False)]), "warning")
        self.assertEqual(provision.step_state([c("opengl", False, True), c("vulkan", True, False)]), "failed")
        self.assertEqual(provision.step_state([]), "failed")


class SteamLibraryTests(unittest.TestCase):
    def test_lists_installed_and_downloading(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            steam = home / ".local/share/Steam"
            apps = steam / "steamapps"
            apps.mkdir(parents=True)
            (apps / "libraryfolders.vdf").write_text('"libraryfolders" { "0" { "path" "%s" } }' % steam)
            (apps / "appmanifest_70.acf").write_text(
                '"AppState" { "appid" "70" "name" "Half-Life" "StateFlags" "4" "SizeOnDisk" "500" }')
            (apps / "appmanifest_620.acf").write_text(
                '"AppState" { "appid" "620" "name" "Portal 2" "StateFlags" "1026" '
                '"BytesToDownload" "1000" "BytesDownloaded" "250" }')
            (apps / "appmanifest_1493710.acf").write_text(
                '"AppState" { "appid" "1493710" "name" "Proton Experimental" "StateFlags" "4" }')
            cfg = steam / "userdata/1/config"
            cfg.mkdir(parents=True)
            (cfg / "localconfig.vdf").write_text(
                '"UserLocalConfigStore" { "Software" { "Valve" { "Steam" { "apps" { "70" { "LastPlayed" "1700000000" } } } } } }')
            old_home = os.environ.get("HOME")
            os.environ["HOME"] = str(home)
            try:
                import steam_library
                importlib.reload(steam_library)
                steam_library.STEAM = steam
                from io import StringIO
                buf, old = StringIO(), sys.stdout
                sys.stdout = buf
                try:
                    self.assertEqual(steam_library.main(), 0)
                finally:
                    sys.stdout = old
                out = json.loads(buf.getvalue())
            finally:
                if old_home is not None:
                    os.environ["HOME"] = old_home
            games = {g["appid"]: g for g in out["games"]}
            self.assertEqual(games[70]["state"], "installed")
            self.assertEqual(games[70]["last_played"], 1700000000)
            self.assertEqual(games[620]["state"], "update-queued")
            self.assertEqual(games[620]["bytes_downloaded"], 250)
            self.assertTrue(games[1493710]["is_tool"])
            self.assertEqual(out["games"][0]["appid"], 70)  # most recently played first


class ExtractKernelTests(unittest.TestCase):
    def _image(self):
        b = bytearray(0x100)
        b[0x38:0x3C] = b"ARM\x64"
        return bytes(b)

    def test_raw_gzip_and_zboot(self):
        import extract_kernel as ek
        img = self._image()
        self.assertEqual(ek.extract(img), img)
        self.assertEqual(ek.extract(gzip.compress(img)), img)
        payload = gzip.compress(img)
        hdr = bytearray(0x40)
        hdr[0:2] = b"MZ"
        hdr[4:8] = b"zimg"
        struct.pack_into("<II", hdr, 0x08, 0x40, len(payload))
        hdr[0x18:0x18 + 4] = b"gzip"
        self.assertEqual(ek.extract(bytes(hdr) + payload), img)
        with self.assertRaises(ValueError):
            ek.extract(b"\x00" * 128)


class ManifestToolTests(unittest.TestCase):
    def test_make_manifest_round_trip(self):
        import make_manifest as mm
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "Image").write_bytes(self._k())
            (d / "system.img").write_bytes(b"\0" * 65536 + b"data")
            out = d / "dist"
            sys.argv = ["make_manifest.py", "--version", "0.1.0", "--base-url", "https://example.org/r",
                        "--out", str(out), "--kernel", str(d / "Image"), "--system", str(d / "system.img")]
            self.assertEqual(mm.main(), 0)
            m = json.loads((out / "manifest.json").read_text())
            self.assertEqual(m["schema"], 1)
            self.assertEqual([a["role"] for a in m["artifacts"]], ["kernel", "system-disk"])
            sysart = m["artifacts"][1]
            self.assertTrue(sysart["sparse"])
            self.assertEqual(sysart["installed_size"], 65540)
            import lzma
            self.assertEqual(lzma.decompress((out / "system.img.xz").read_bytes())[-4:], b"data")

    @staticmethod
    def _k():
        b = bytearray(0x100)
        b[0x38:0x3C] = b"ARM\x64"
        return bytes(b)


class SetResolutionModeline(unittest.TestCase):
    """set-resolution builds its own modeline (Debian 13 has no cvt)."""

    def modeline(self, *args):
        import shutil
        import subprocess
        bash = shutil.which("bash")
        if os.name == "nt" or not bash:
            self.skipTest("needs bash")
        script = ROOT / "guest" / "rootfs" / "usr" / "lib" / "ideck" / "set-resolution"
        return subprocess.run([bash, str(script), "--modeline", *map(str, args)],
                              capture_output=True, text=True)

    def test_refresh_rate_is_exact(self):
        for w, h, hz in ((1280, 720, 120), (1280, 720, 60), (1920, 1080, 120), (960, 540, 30)):
            r = self.modeline(w, h, hz)
            self.assertEqual(r.returncode, 0, r.stderr)
            f = r.stdout.split()
            clock = float(f[0])
            hdisp, hss, hse, htotal, vdisp, vss, vse, vtotal = map(int, f[1:9])
            self.assertEqual((hdisp, vdisp), (w, h))
            self.assertTrue(hdisp < hss < hse < htotal and vdisp < vss < vse < vtotal, r.stdout)
            self.assertAlmostEqual(clock * 1e6 / (htotal * vtotal), hz, delta=0.01)

    def test_1280x720_at_120(self):
        r = self.modeline(1280, 720, 120)
        self.assertEqual(r.stdout.strip(), "129.600 1280 1328 1360 1440 720 723 728 750 +hsync -vsync")

    def test_rejects_bad_arguments(self):
        self.assertEqual(self.modeline(1280, 720, 500).returncode, 2)
        self.assertEqual(self.modeline("12x", 720, 60).returncode, 2)
        self.assertEqual(self.modeline(100000, 720, 60).returncode, 2)


class SteamInstalledCheck(unittest.TestCase):
    """steam-installed.sh: the launcher's install check without Python. It
    may say yes only where steam_bootstrap.is_installed does."""

    LIB = ROOT / "guest" / "rootfs" / "usr" / "lib" / "ideck" / "steam-installed.sh"

    def setUp(self):
        import shutil
        self.bash = shutil.which("bash")
        # The script runs in the Debian guest: GNU od (-w), exec bits.
        if not sys.platform.startswith("linux") or not self.bash or not shutil.which("od"):
            self.skipTest("needs Linux with bash and GNU od")

    def both(self, root: Path, state: Path) -> tuple:
        import subprocess
        import steam_bootstrap as sb
        r = subprocess.run([self.bash, "-c", '. "$1"; steam_installed "$2" "$3"', "sh",
                            str(self.LIB), str(root), str(state)], capture_output=True, text=True)
        self.assertIn(r.returncode, (0, 1), r.stderr)
        self.assertEqual(r.stderr, "")
        return r.returncode == 0, sb.is_installed(root, state)

    @staticmethod
    def elf(machine: int, data: int = 1) -> bytes:
        order = "<" if data == 1 else ">"
        return b"\x7fELF" + bytes([2, data, 1, 0]) + bytes(8) + struct.pack(order + "HH", 3, machine) + bytes(44)

    def install(self, d: str, exe: bytes = None, state: dict = None, mode: int = 0o755):
        import steam_bootstrap as sb
        root, state_path = Path(d) / "Steam", Path(d) / "ideck" / "steam-bootstrap.json"
        (root / "steamrtarm64").mkdir(parents=True)
        binary = root / "steamrtarm64" / "steam"
        binary.write_bytes(self.elf(183) if exe is None else exe)
        binary.chmod(mode)
        # Written the way the bootstrap writes it.
        sb.write_state(state_path, {"schema": 1, "version": "1794536281", "mode": "full",
                                    "packages": {"bins": {"file": "a.zip", "files": 3}},
                                    "status": "installed", **(state or {})})
        return root, state_path

    def test_a_full_install_is_seen_by_both(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.both(*self.install(d)), (True, True))

    def test_what_python_refuses_the_shell_refuses(self):
        cases = {
            "an x86-64 binary": dict(exe=self.elf(62)),
            "not an ELF file": dict(exe=b"#!/bin/sh\nexit 0\n" + bytes(40)),
            "a short file": dict(exe=b"\x7fELF"),
            "not executable": dict(mode=0o644),
            "an install that did not finish": dict(state={"status": "installing"}),
            "a failed install": dict(state={"status": "failed", "error": '"status": "installed"'}),
            "a minimal install": dict(state={"mode": "minimal"}),
        }
        for name, how in cases.items():
            with tempfile.TemporaryDirectory() as d:
                self.assertEqual(self.both(*self.install(d, **how)), (False, False), name)

    def test_the_shell_is_the_stricter_one(self):
        # Big-endian AArch64: Python reads e_machine in the file's byte
        # order and accepts it; the shell knows the little-endian form only
        # and leaves the answer to Python.
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.both(*self.install(d, exe=self.elf(183, data=2))), (False, True))

    def test_missing_pieces(self):
        with tempfile.TemporaryDirectory() as d:
            root, state = self.install(d)
            state.unlink()
            self.assertEqual(self.both(root, state), (False, False), "no state file")
        with tempfile.TemporaryDirectory() as d:
            root, state = self.install(d)
            state.write_text("{not json")
            self.assertEqual(self.both(root, state), (False, False), "a broken state file")
        with tempfile.TemporaryDirectory() as d:
            root, state = self.install(d)
            (root / "steamrtarm64" / "steam").unlink()
            self.assertEqual(self.both(root, state), (False, False), "no binary")
        with tempfile.TemporaryDirectory() as d:
            root, state = self.install(d)
            (root / "steamrt64").symlink_to("steamrtarm64")  # the layout of early builds
            self.assertEqual(self.both(root, state), (False, False), "the old layout")

    def test_the_launcher_uses_it_before_python(self):
        text = (self.LIB.parent / "ideck-steam-launch").read_text(encoding="utf-8")
        self.assertIn('. /usr/lib/ideck/steam-installed.sh\n'
                      'if ! steam_installed "$STEAMROOT" "$HOME/.local/share/ideck/steam-bootstrap.json"'
                      ' && ! "${bootstrap[@]}" --check; then', text)
        # The state file the launcher names is the one the bootstrap writes.
        import steam_bootstrap as sb
        self.assertIn('state_path = args.home / ".local/share/ideck/steam-bootstrap.json"',
                      Path(sb.__file__).read_text(encoding="utf-8"))


class WebHelperShim(unittest.TestCase):
    """steam-path/taskset: what Steam's web helper is started with."""

    SHIM = ROOT / "guest" / "rootfs" / "usr" / "lib" / "ideck" / "steam-path" / "taskset"

    def run_shim(self, extra):
        import shutil
        import subprocess
        sh = shutil.which("sh")
        if os.name == "nt" or not sh:
            self.skipTest("needs a POSIX shell and exec bits")
        with tempfile.TemporaryDirectory() as d:
            helper = Path(d) / "steamwebhelper"
            helper.write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done\n')
            helper.chmod(0o755)
            r = subprocess.run([sh, str(self.SHIM), "0x7c", str(helper), "--steam-own", "--x=y z"],
                               capture_output=True, text=True,
                               env={**os.environ, "IDECK_STEAM_WEBHELPER_ARGS": extra})
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.splitlines()

    def test_cache_limit_comes_after_steams_switches(self):
        self.assertEqual(self.run_shim(""), ["--steam-own", "--x=y z", "--disk-cache-size=536870912"])

    def test_a_ci_runs_switches_come_last(self):
        # Chromium uses the last of two equal switches; "+" is a space, and a
        # "*" is not a file pattern.
        self.assertEqual(self.run_shim("--disk-cache-size=0 --js-flags=--a+--b --p=*"),
                         ["--steam-own", "--x=y z", "--disk-cache-size=536870912",
                          "--disk-cache-size=0", "--js-flags=--a --b", "--p=*"])


class SteamShmClean(unittest.TestCase):
    """steam-shm-clean: the shared memory a stopped Steam left in /dev/shm."""

    SCRIPT = ROOT / "guest" / "rootfs" / "usr" / "lib" / "ideck" / "steam-shm-clean"
    UNIT = ROOT / "guest" / "rootfs" / "etc" / "systemd" / "system" / "ideck-steam.service"

    def test_only_this_users_steam_files_go(self):
        import shutil
        import subprocess
        sh = shutil.which("sh")
        if os.name == "nt" or not sh or not shutil.which("find"):
            self.skipTest("needs a POSIX shell and find")
        uid = os.getuid()
        with tempfile.TemporaryDirectory() as d:
            shm = Path(d)
            for name in (f"u{uid}-Shm_1a2b3c", f"u{uid}-ValveIPCSharedObj-Steam", f"u{uid + 1}-Shm_1a2b3c",
                         "pulse-shm-1234", ".org.chromium.Chromium.AbCdEf", f"xu{uid}-Shm_1"):
                (shm / name).write_bytes(b"x" * 16)
            (shm / f"u{uid}-dir").mkdir()
            (shm / f"u{uid}-dir" / f"u{uid}-inside").write_bytes(b"x")
            outside = shm / "kept-target"
            outside.write_bytes(b"x")
            (shm / f"u{uid}-link").symlink_to(outside)
            r = subprocess.run([sh, str(self.SCRIPT), d], capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
            self.assertEqual(sorted(p.name for p in shm.iterdir()),
                             sorted([f"u{uid + 1}-Shm_1a2b3c", "pulse-shm-1234", ".org.chromium.Chromium.AbCdEf",
                                     f"xu{uid}-Shm_1", f"u{uid}-dir", "kept-target", f"u{uid}-link"]))
            self.assertTrue((shm / f"u{uid}-dir" / f"u{uid}-inside").exists())

    def test_a_missing_directory_is_no_error(self):
        import shutil
        import subprocess
        sh = shutil.which("sh")
        if os.name == "nt" or not sh or not shutil.which("find"):
            self.skipTest("needs a POSIX shell and find")
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sh, str(self.SCRIPT), str(Path(d) / "absent")], capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_the_service_runs_it_after_every_stop(self):
        self.assertIn("\nExecStopPost=/usr/lib/ideck/steam-shm-clean\n", self.UNIT.read_text())


if __name__ == "__main__":
    unittest.main()
