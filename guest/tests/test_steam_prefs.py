"""Tests for steam_prefs.py (Steam's light-interface settings)."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs" / "usr" / "lib" / "ideck"))
import steam_prefs as sp  # noqa: E402

LOCALCONFIG = '''"UserLocalConfigStore"
{
\t"Broadcast"
\t{
\t\t"Permissions"\t\t"1"
\t}
\t"system"
\t{
\t\t"InGameOverlayShowFPSCorner"\t\t"0"
\t\t"LibraryLowPerfMode"\t\t"0"
\t}
\t"LibraryLowPerfMode"\t\t"0"
\t"friends"
\t{
\t\t"PersonaName"\t\t"a \\"quoted\\" name {not a brace}"
\t}
\t"News"
\t{
\t\t"NotifyAvailableGames"\t\t"1"
\t}
\t"ShowCopyCountInLibrary"\t\t"1"
}
'''
LIBRARY = {"LibraryLowPerfMode": "1", "LibraryLowBandwidthMode": "1"}
MINIMAL = '"UserLocalConfigStore"\n{\n}\n'


class SetValuesTests(unittest.TestCase):
    def test_replaces_existing_and_appends_missing(self):
        out = sp.set_values(LOCALCONFIG, LIBRARY)
        self.assertIn('\t"LibraryLowPerfMode"\t\t"1"\n\t"friends"', out)
        # The key of the same name inside "system" is not the root setting.
        self.assertIn('\t\t"LibraryLowPerfMode"\t\t"0"\n\t}', out)
        self.assertTrue(out.endswith('\t"ShowCopyCountInLibrary"\t\t"1"\n\t"LibraryLowBandwidthMode"\t\t"1"\n}\n'))
        # Everything else byte-for-byte, including the escaped quotes and braces in a string.
        self.assertIn('"a \\"quoted\\" name {not a brace}"', out)
        self.assertEqual(out.replace('"1"\n\t"friends"', '"0"\n\t"friends"')
                         .replace('\t"LibraryLowBandwidthMode"\t\t"1"\n', ''), LOCALCONFIG)

    def test_paths_use_the_block_steam_wrote_whatever_its_case(self):
        out = sp.set_values(LOCALCONFIG, {"news/NotifyAvailableGames": "0"})
        self.assertEqual(out, LOCALCONFIG.replace('"NotifyAvailableGames"\t\t"1"', '"NotifyAvailableGames"\t\t"0"'))

    def test_a_missing_key_goes_to_the_end_of_its_block(self):
        out = sp.set_values(LOCALCONFIG, {"system/EnableUISounds": "0"})
        self.assertEqual(out, LOCALCONFIG.replace(
            '\t\t"LibraryLowPerfMode"\t\t"0"\n\t}',
            '\t\t"LibraryLowPerfMode"\t\t"0"\n\t\t"EnableUISounds"\t\t"0"\n\t}'))

    def test_missing_blocks_are_created_once(self):
        self.assertEqual(sp.set_values(MINIMAL, {"A/x": "1", "A/y": "2", "b/c/d": "3", "E": "4"}),
                         '"UserLocalConfigStore"\n{\n'
                         '\t"A"\n\t{\n\t\t"x"\t\t"1"\n\t\t"y"\t\t"2"\n\t}\n'
                         '\t"b"\n\t{\n\t\t"c"\n\t\t{\n\t\t\t"d"\t\t"3"\n\t\t}\n\t}\n'
                         '\t"E"\t\t"4"\n'
                         '}\n')

    def test_light_settings_on_a_real_shaped_file(self):
        out = sp.set_values(LOCALCONFIG, sp.LIGHT)
        self.assertIn('\t"LibraryLowPerfMode"\t\t"1"\n\t"friends"', out)
        self.assertIn('\t"News"\n\t{\n\t\t"NotifyAvailableGames"\t\t"0"\n\t}', out)
        self.assertTrue(out.endswith('\t"ShowCopyCountInLibrary"\t\t"1"\n'
                                     '\t"LibraryLowBandwidthMode"\t\t"1"\n'
                                     '\t"Accessibility"\n\t{\n\t\t"ReduceMotion"\t\t"1"\n\t}\n'
                                     '}\n'))

    def test_idempotent(self):
        once = sp.set_values(LOCALCONFIG, sp.LIGHT)
        self.assertEqual(sp.set_values(once, sp.LIGHT), once)

    def test_the_first_of_two_blocks_with_one_name_is_used(self):
        text = '"UserLocalConfigStore"\n{\n\t"n"\n\t{\n\t\t"k"\t\t"1"\n\t}\n\t"N"\n\t{\n\t\t"k"\t\t"1"\n\t}\n}\n'
        self.assertEqual(sp.set_values(text, {"n/k": "0", "n/new": "2"}),
                         '"UserLocalConfigStore"\n{\n\t"n"\n\t{\n\t\t"k"\t\t"0"\n\t\t"new"\t\t"2"\n\t}\n'
                         '\t"N"\n\t{\n\t\t"k"\t\t"1"\n\t}\n}\n')

    def test_crlf_files_keep_crlf(self):
        text = LOCALCONFIG.replace("\n", "\r\n")
        out = sp.set_values(text, {"LibraryLowBandwidthMode": "1", "Accessibility/ReduceMotion": "1"})
        self.assertIn('\t"LibraryLowBandwidthMode"\t\t"1"\r\n\t"Accessibility"\r\n\t{\r\n\t\t"ReduceMotion"\t\t"1"\r\n\t}\r\n}', out)
        self.assertNotIn("\r\r", out)
        self.assertEqual(out.count("\n"), out.count("\r\n"))

    def test_minimal_one_line_and_broken_files(self):
        self.assertEqual(sp.set_values(MINIMAL, {"A": "1"}), '"UserLocalConfigStore"\n{\n\t"A"\t\t"1"\n}\n')
        self.assertEqual(sp.set_values('"UserLocalConfigStore" { "A" "0" }', {"B": "1"}),
                         '"UserLocalConfigStore" { "A" "0" \n\t"B"\t\t"1"\n}')
        with self.assertRaises(ValueError):
            sp.set_values('"SomethingElse"\n{\n}\n', {"A": "1"})
        with self.assertRaises(ValueError):
            sp.set_values('"UserLocalConfigStore"\n{\n\t"A"\t\t"0"\n', {"A": "1"})
        with self.assertRaises(ValueError):
            sp.set_values('"UserLocalConfigStore"\n{\n\t"A"\n\t{\n\t\t"x"\t\t"0"\n}\n', {"A/x": "1"})

    def test_apply_writes_every_user_and_skips_broken(self):
        with tempfile.TemporaryDirectory() as tmp:
            steam = Path(tmp)
            good = steam / "userdata" / "123" / "config" / "localconfig.vdf"
            bad = steam / "userdata" / "456" / "config" / "localconfig.vdf"
            for p in (good, bad):
                p.parent.mkdir(parents=True)
            good.write_text(LOCALCONFIG, encoding="utf-8", newline="")
            bad.write_text("garbage", encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                changed = sp.apply(sp.LIGHT, steam)
            self.assertEqual(changed, [str(good)])
            written = good.read_bytes().decode("utf-8")
            self.assertEqual(written, sp.set_values(LOCALCONFIG, sp.LIGHT))
            self.assertEqual(bad.read_text(encoding="utf-8"), "garbage")
            # What Steam had is reported, without the account's folder name.
            self.assertEqual(out.getvalue().strip(),
                             "steam_prefs: light settings written (LibraryLowPerfMode was 0, "
                             "LibraryLowBandwidthMode was absent, Accessibility/ReduceMotion was absent, "
                             "news/NotifyAvailableGames was 1)")
            self.assertIn("456", err.getvalue())
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(sp.apply(sp.LIGHT, steam), [])   # nothing to change the second time


if __name__ == "__main__":
    unittest.main()
