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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ipad_lab as lab  # noqa: E402


class FakeDeck(threading.Thread):
    """Answers request lines the way RemoteControl.swift does."""

    def __init__(self, sock: socket.socket, token: str, files: dict):
        super().__init__(daemon=True)
        self.sock, self.token, self.files = sock, token, files
        self.requests = []
        self.phases = ["booting(\"Booting Linux\")", "running"]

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
            return [{"id": rid, "ok": True, "result": {"phase": phase, "bench_step": None}}]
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
        self.assertEqual(self.lab.agent("steam.status", timeout=5),
                         {"echo": {"op": "steam.status", "args": {}, "timeout": 5}})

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
