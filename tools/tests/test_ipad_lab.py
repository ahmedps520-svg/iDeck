"""Tests for tools/ipad_lab.py: the usbmux framing and the request lines,
against a stand-in for iDeck on the other end of a socket pair."""
import base64
import json
import plistlib
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ipad_lab as lab  # noqa: E402


class FakeDeck(threading.Thread):
    """Answers request lines the way RemoteControl.swift does."""

    def __init__(self, sock: socket.socket, token: str, files: dict):
        super().__init__(daemon=True)
        self.sock, self.token, self.files = sock, token, files
        self.requests = []
        self.phases = ["booting(\"Booting Linux\")", "running"]
        self.bench_steps = []
        self.jit = True

    def run(self) -> None:
        buffer = b""
        while True:
            try:
                chunk = self.sock.recv(1 << 16)
            except OSError:
                return
            if not chunk:
                return
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                request = json.loads(line)
                self.requests.append(request)
                for answer in self.answers(request):
                    self.sock.sendall(json.dumps(answer).encode() + b"\n")

    def answers(self, request: dict) -> list:
        op, args, rid = request["op"], request["args"], request["id"]
        if request["token"] != self.token:
            return [{"id": rid, "ok": False, "error": "this iDeck is paired with another computer's token"}]
        if op == "status":
            phase = self.phases.pop(0) if len(self.phases) > 1 else self.phases[0]
            bench = self.bench_steps.pop(0) if self.bench_steps else None
            return [{"id": rid, "ok": True, "result": {
                "phase": phase, "bench_step": bench, "bench_summary": "window 9.0 s", "steam_update": None,
                "app_build": "55", "runtime": "0.1.20", "jit_available": self.jit, "qemu_started": False,
                "guest": {"steam_running": True}}}]
        if op in ("linux.start", "logs.capture"):
            return [{"id": rid, "ok": True, "result": {}}]
        if op == "jit.request":
            self.jit = True  # the person at the device confirmed in StikDebug
            return [{"id": rid, "ok": True, "result": {}}]
        if op == "screen.linux":
            self.files["remote-linux.png"] = b"\x89PNG picture"
            return [{"id": rid, "ok": True, "result": {"name": "remote-linux.png"}}]
        if op == "bench.start":
            self.bench_steps = ["starting", "start 1 of 2"]
            self.files["steam-bench-20261219T150000Z.json"] = json.dumps({"starts": [{"window_s": 9.0}]}).encode()
            return [{"id": rid, "ok": True, "result": {}}]
        if op == "agent" and args["op"] == "steam.status":
            return [{"id": rid, "ok": True, "result": {"service": "active", "pids": [311, 340]}}]
        if op == "file.list":
            return [{"id": rid, "ok": True, "result": [{"name": n, "bytes": len(d)} for n, d in self.files.items()]}]
        if op == "file.read":
            part = self.files[args["name"]][args["offset"]:args["offset"] + args["length"]]
            return [{"id": rid, "ok": True,
                     "result": {"offset": args["offset"], "bytes": len(part), "base64": base64.b64encode(part).decode()}}]
        if op == "late":
            # The answer to an earlier request that timed out arrives first.
            return [{"id": rid - 1, "ok": True, "result": "old"}, {"id": rid, "ok": True, "result": "new"}]
        if op == "agent":
            return [{"id": rid, "ok": True, "result": {"echo": args}}]
        return [{"id": rid, "ok": False, "error": f"unknown op {op}"}]


class UsbmuxFraming(unittest.TestCase):
    def test_a_message_is_a_header_and_a_property_list(self):
        packed = lab.mux_pack({"MessageType": "ListDevices"}, tag=7)
        self.assertEqual(lab.mux_unpack(packed[:16]), len(packed) - 16)
        message = plistlib.loads(packed[16:])
        self.assertEqual(message["MessageType"], "ListDevices")
        self.assertEqual(message["ProgName"], "ideck-lab")

    def test_anything_but_a_property_list_is_refused(self):
        import struct
        with self.assertRaises(ConnectionError):
            lab.mux_unpack(struct.pack("<IIII", 20, 1, 3, 1))


class Requests(unittest.TestCase):
    def setUp(self):
        self.files = {"ideck.log": b"line\n" * 10, "big.bin": bytes(range(256)) * 1500}  # 384000 bytes: two parts
        here, there = socket.socketpair()
        self.deck = FakeDeck(there, "t" * 64, self.files)
        self.deck.start()
        self.lab = lab.Lab(here, "t" * 64)
        self.addCleanup(here.close)
        self.addCleanup(there.close)

    def test_an_error_from_ideck_is_raised_with_its_text(self):
        with self.assertRaises(lab.LabError) as raised:
            self.lab.call("nothing")
        self.assertIn("unknown op nothing", str(raised.exception))

    def test_a_wrong_token_is_refused(self):
        self.lab.token = "x" * 64
        with self.assertRaises(lab.LabError):
            self.lab.call("status")

    def test_a_file_longer_than_one_part_is_read_whole(self):
        self.assertEqual(self.lab.read_file("big.bin"), self.files["big.bin"])
        self.assertEqual(self.lab.read_file("ideck.log"), self.files["ideck.log"])

    def test_an_answer_to_an_older_request_is_skipped(self):
        self.lab.call("status")
        self.assertEqual(self.lab.call("late"), "new")

    def test_agent_requests_carry_their_own_timeout(self):
        self.assertEqual(self.lab.agent("top", {"limit": 5}, timeout=5),
                         {"echo": {"op": "top", "args": {"limit": 5}, "timeout": 5}})

    def test_waiting_for_a_phase(self):
        self.assertEqual(self.lab.wait_phase("running", timeout=10, poll=0)["phase"], "running")
        self.deck.phases = ["needsRelaunch"]
        with self.assertRaises(lab.LabError):
            self.lab.wait_phase("running", timeout=10, poll=0)

    def test_the_logs_folder_is_copied(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.deck.phases = ["stopped"]
            names = self.lab.pull_logs(Path(tmp) / "Logs")
            self.assertEqual(names, ["big.bin", "ideck.log"])
            self.assertEqual((Path(tmp) / "Logs" / "big.bin").read_bytes(), self.files["big.bin"])
            # Linux was not running: nothing asked it for its journals.
            self.assertNotIn("logs.capture", [r["op"] for r in self.deck.requests])


class Session(unittest.TestCase):
    """The hands-off session, against the stand-in and without its waits."""

    def run_session(self, phases, bench=True, jit=True):
        here, there = socket.socketpair()
        self.addCleanup(here.close)
        self.addCleanup(there.close)
        deck = FakeDeck(there, "t" * 64, {"ideck.log": b"this launch\n", "ideck.previous.log": b"the one before\n"})
        deck.phases = phases
        deck.jit = jit
        deck.start()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        dest = Path(tmp.name) / "session"
        with mock.patch.object(lab, "await_app", lambda *a, **k: lab.Lab(here, "t" * 64)), \
                mock.patch.object(lab.time, "sleep", lambda s: None):
            report = lab.session(dest, bench=bench, log=lambda line: None)
        return deck, dest, report

    def test_a_whole_session(self):
        deck, dest, report = self.run_session(["stopped", "stopped", "booting(\"Booting Linux\")", "running"])
        self.assertTrue(report["ok"], report["steps"])
        ops = [r["op"] for r in deck.requests]
        # Linux is started before anything else is read: JIT does not wait.
        self.assertEqual(ops[:2], ["status", "linux.start"])
        self.assertLess(ops.index("linux.start"), ops.index("file.list"))
        self.assertEqual((dest / "Logs-at-open" / "ideck.previous.log").read_bytes(), b"the one before\n")
        self.assertEqual(json.loads((dest / "steam-bench.json").read_text()), {"starts": [{"window_s": 9.0}]})
        self.assertTrue((dest / "linux-before.png").exists() and (dest / "linux-after.png").exists())
        self.assertIn("steam-bench-20261219T150000Z.json", [p.name for p in (dest / "Logs").iterdir()])
        self.assertIn("logs.capture", ops)
        self.assertEqual(json.loads((dest / "session.json").read_text())["app_build"], "55")

    def test_ideck_opened_without_jit(self):
        deck, dest, report = self.run_session(["stopped", "needsJIT"], bench=False)
        self.assertFalse(report["ok"])
        failed = [s for s in report["steps"] if not s["ok"]]
        self.assertEqual([s["step"] for s in failed], ["session"])
        self.assertIn("needsJIT", failed[0]["detail"])
        # The logs are still copied.
        self.assertTrue((dest / "Logs" / "ideck.log").exists())

    def test_ideck_opened_from_the_home_screen_gets_jit_first(self):
        deck, _dest, report = self.run_session(["stopped", "stopped", "stopped", "running"], bench=False, jit=False)
        self.assertTrue(report["ok"], report["steps"])
        ops = [r["op"] for r in deck.requests]
        self.assertEqual(ops[:4], ["status", "jit.request", "status", "linux.start"])

    def test_linux_already_running_is_not_started_again(self):
        deck, _dest, report = self.run_session(["running"], bench=False)
        self.assertTrue(report["ok"], report["steps"])
        self.assertNotIn("linux.start", [r["op"] for r in deck.requests])


class WaitingForIDeck(unittest.TestCase):
    def test_what_stands_in_the_way_is_logged_when_it_changes(self):
        here, there = socket.socketpair()
        self.addCleanup(here.close)
        self.addCleanup(there.close)
        FakeDeck(there, "t" * 64, {}).start()
        unplugged = ConnectionError("no iPad or iPhone on a USB cable")
        closed = ConnectionRefusedError("nothing listens on port 27100 of the device")
        answers = [unplugged, unplugged, closed, closed, unplugged, lab.Lab(here, "t" * 64)]
        lines = []
        with mock.patch.object(lab, "connect", mock.Mock(side_effect=answers)), \
                mock.patch.object(lab.time, "sleep", lambda s: None):
            found = lab.await_app(60, log=lines.append)
        self.assertEqual(found.call("status")["app_build"], "55")
        self.assertEqual([line.split(" ", 3)[3] for line in lines], [str(unplugged), str(closed), str(unplugged)])

    def test_an_ideck_that_takes_the_connection_and_stays_silent_is_named(self):
        here, there = socket.socketpair()
        self.addCleanup(here.close)
        self.addCleanup(there.close)
        silent = lab.Lab(here, "t" * 64)
        with mock.patch.object(lab, "connect", lambda port: silent), \
                mock.patch.object(silent, "call", mock.Mock(side_effect=TimeoutError("timed out"))), \
                mock.patch.object(lab.time, "sleep", lambda s: None), \
                self.assertRaises(TimeoutError) as caught:
            lab.await_app(-1)
        self.assertIn("took the connection and did not answer (timed out)", str(caught.exception))


class SmallThings(unittest.TestCase):
    def test_phase_names(self):
        self.assertEqual(lab.phase_name('booting("Booting Linux")'), "booting")
        self.assertEqual(lab.phase_name("running"), "running")

    def test_setting_values(self):
        self.assertIs(lab.setting_value("true"), True)
        self.assertEqual(lab.setting_value("4096"), 4096)
        self.assertEqual(lab.setting_value("max"), "max")

    def test_the_token_is_made_once_and_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dist" / "token.txt"
            first = lab.load_token(path)
            self.assertEqual(len(first), 64)
            self.assertEqual(lab.load_token(path), first)


if __name__ == "__main__":
    unittest.main()
