#!/usr/bin/env python3
"""Drives an iDeck test build on the iPad plugged into this computer.

The build has to be made with remote_control (ios.yml). It then listens on a
port of the device's own loopback interface (ios/iDeck/Runtime/
RemoteControl.swift), and this tool reaches that port through the USB cable:
Apple's USB service on the computer (it comes with Apple Devices or iTunes;
127.0.0.1:27015 on Windows, /var/run/usbmuxd elsewhere) opens a connection to
a port on the device. Nothing else has to be installed, and nothing goes over
the network.

What it can do while iDeck is open: read its state, change settings, start and
shut down Linux, send requests to the agent in Linux and to QEMU's monitor,
run the Steam benchmark, take pictures of the Linux screen and of iDeck, and
copy the Logs folder. What it cannot do is open iDeck or enable JIT: that is
one launch through StikDebug on the device for every start of Linux.

The first computer that connects sets a token in iDeck; it is kept in
dist/ipad-lab-token.txt (not in git) and sent with every request.

    python tools/ipad_lab.py status
    python tools/ipad_lab.py start
    python tools/ipad_lab.py wait running
    python tools/ipad_lab.py agent steam.status
    python tools/ipad_lab.py set steamSmallMode=false
    python tools/ipad_lab.py bench
    python tools/ipad_lab.py screen out/linux.png
    python tools/ipad_lab.py pull dist/device-logs/Logs-now
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import plistlib
import secrets
import socket
import struct
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKEN_FILE = ROOT / "dist" / "ipad-lab-token.txt"
PORT = 27100  # RemoteControl.port

# usbmux: a 16-byte header (length, version 1, message 8 = plist, tag), then
# an XML property list.
MUX_VERSION = 1
MUX_PLIST = 8
MUX_IDENTITY = {"ClientVersionString": "ideck-lab", "ProgName": "ideck-lab", "kLibUSBMuxVersion": 3}


def mux_pack(message: dict, tag: int = 1) -> bytes:
    body = plistlib.dumps({**MUX_IDENTITY, **message})
    return struct.pack("<IIII", 16 + len(body), MUX_VERSION, MUX_PLIST, tag) + body


def mux_unpack(header: bytes) -> int:
    """The length of the body that follows this header."""
    length, _version, kind, _tag = struct.unpack("<IIII", header)
    if kind != MUX_PLIST or length < 16:
        raise ConnectionError(f"usbmux: unexpected message type {kind}")
    return length - 16


def recv_exact(sock: socket.socket, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise ConnectionError("connection closed")
        data += chunk
    return data


def mux_socket() -> socket.socket:
    try:
        if os.name == "nt":
            return socket.create_connection(("127.0.0.1", 27015), timeout=10)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(10)
        s.connect("/var/run/usbmuxd")
        return s
    except OSError as e:
        raise ConnectionError(f"Apple's USB service does not answer ({e}); is Apple Devices or iTunes installed?") from e


def mux_call(sock: socket.socket, message: dict) -> dict:
    sock.sendall(mux_pack(message))
    return plistlib.loads(recv_exact(sock, mux_unpack(recv_exact(sock, 16))))


def usb_devices() -> list:
    """The devices on a cable, as usbmux lists them."""
    with mux_socket() as s:
        devices = mux_call(s, {"MessageType": "ListDevices"}).get("DeviceList", [])
    return [d for d in devices if d.get("Properties", {}).get("ConnectionType") == "USB"]


def device_port(port: int = PORT) -> socket.socket:
    """A connection to a TCP port on the device, through the cable."""
    devices = usb_devices()
    if not devices:
        raise ConnectionError("no iPad or iPhone on a USB cable")
    s = mux_socket()
    # The port goes over the wire in network byte order inside a host-order field.
    answer = mux_call(s, {"MessageType": "Connect", "DeviceID": devices[0]["DeviceID"],
                          "PortNumber": socket.htons(port)})
    if answer.get("Number") != 0:
        s.close()
        raise ConnectionRefusedError(
            f"nothing listens on port {port} of the device: iDeck is closed or in the background, "
            "or this build was not made with remote_control")
    return s


class LabError(RuntimeError):
    pass


class Lab:
    """Requests to iDeck: one JSON object per line each way."""

    def __init__(self, sock: socket.socket, token: str):
        self.sock = sock
        self.token = token
        self.buffer = b""
        self.next_id = 0

    def close(self) -> None:
        self.sock.close()

    def __enter__(self) -> "Lab":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def call(self, op: str, args: dict | None = None, timeout: float = 120):
        self.next_id += 1
        request = {"id": self.next_id, "token": self.token, "op": op, "args": args or {}}
        self.sock.settimeout(timeout)
        self.sock.sendall(json.dumps(request).encode() + b"\n")
        while True:
            while b"\n" not in self.buffer:
                chunk = self.sock.recv(1 << 16)
                if not chunk:
                    raise ConnectionError("iDeck closed the connection")
                self.buffer += chunk
            line, self.buffer = self.buffer.split(b"\n", 1)
            answer = json.loads(line)
            if answer.get("id") != self.next_id:
                continue  # the answer to a request that timed out here
            if not answer.get("ok"):
                raise LabError(f"{op}: {answer.get('error')}")
            return answer.get("result")

    def agent(self, op: str, args: dict | None = None, timeout: float = 30):
        """A request to the agent in Linux, as the CI boot test sends them."""
        return self.call("agent", {"op": op, "args": args or {}, "timeout": timeout}, timeout=timeout + 15)

    def qmp(self, op: str, args: dict | None = None):
        return self.call("qmp", {"op": op, "args": args} if args else {"op": op})

    def read_file(self, name: str) -> bytes:
        """A file of iDeck's Logs folder."""
        data = b""
        while True:
            part = self.call("file.read", {"name": name, "offset": len(data), "length": 1 << 18})
            data += base64.b64decode(part["base64"])
            if part["bytes"] < 1 << 18:
                return data

    def pull_logs(self, dest: Path, capture: bool = True) -> list:
        """Copies the Logs folder; with Linux up, its journals are read first."""
        if capture and phase_name(self.call("status")["phase"]) == "running":
            self.call("logs.capture", timeout=180)
        dest.mkdir(parents=True, exist_ok=True)
        names = []
        for entry in sorted(self.call("file.list"), key=lambda e: e["name"]):
            (dest / entry["name"]).write_bytes(self.read_file(entry["name"]))
            names.append(entry["name"])
        return names

    def picture(self, dest: Path, app: bool = False) -> Path:
        """The Linux screen, or iDeck's own window with app=True."""
        name = self.call("screen.app" if app else "screen.linux", timeout=60)["name"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.read_file(name))
        return dest

    def wait_phase(self, wanted: str, timeout: float = 600, poll: float = 2) -> dict:
        """Waits until iDeck's phase is `wanted`; a failed start ends it early."""
        deadline = time.time() + timeout
        while True:
            status = self.call("status")
            name = phase_name(status["phase"])
            if name == wanted:
                return status
            if name == "failed" or (wanted == "running" and name in ("needsJIT", "needsRelaunch", "notInstalled")):
                raise LabError(f"iDeck is in phase {status['phase']}, not {wanted}")
            if time.time() > deadline:
                raise TimeoutError(f"still {status['phase']} after {timeout:.0f} s, not {wanted}")
            time.sleep(poll)

    def bench(self, timeout: float = 2400, poll: float = 5) -> dict:
        """Runs the Steam benchmark and returns its report (steam-bench-*.json)."""
        before = {e["name"] for e in self.call("file.list")}
        self.call("bench.start")
        deadline = time.time() + timeout
        time.sleep(poll)
        while self.call("status").get("bench_step") is not None:
            if time.time() > deadline:
                raise TimeoutError(f"the Steam benchmark still runs after {timeout:.0f} s")
            time.sleep(poll)
        new = sorted(e["name"] for e in self.call("file.list")
                     if e["name"].startswith("steam-bench-") and e["name"] not in before)
        if not new:
            raise LabError("the Steam benchmark left no report: " + str(self.call("status").get("bench_summary")))
        return json.loads(self.read_file(new[-1]))


def phase_name(phase: str) -> str:
    """'booting("Booting Linux")' -> 'booting': iDeck sends Swift's own text for its phase."""
    return phase.split("(", 1)[0]


def load_token(path: Path = TOKEN_FILE) -> str:
    if path.exists():
        token = path.read_text().strip()
        if len(token) >= 32:
            return token
    token = secrets.token_hex(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token + "\n")
    return token


def connect(port: int = PORT) -> Lab:
    return Lab(device_port(port), load_token())


def setting_value(text: str):
    """true, 4 and "x" as JSON; anything else as the text itself."""
    try:
        return json.loads(text)
    except ValueError:
        return text


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description="Drive an iDeck test build on the iPad plugged into this computer.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("devices", help="the devices Apple's USB service sees on a cable")
    sub.add_parser("status", help="iDeck's state")
    p = sub.add_parser("start", help="start Linux (iDeck must have been opened with JIT)")
    p.add_argument("--show", action="store_true", help="with the Linux screen in front, as Start Gaming does")
    sub.add_parser("shutdown", help="shut Linux down")
    p = sub.add_parser("wait", help="wait for a phase: running, stopped, needsRelaunch, ...")
    p.add_argument("phase")
    p.add_argument("--timeout", type=float, default=600)
    p = sub.add_parser("set", help="change settings: name=value ...")
    p.add_argument("pairs", nargs="+")
    sub.add_parser("settings", help="all settings")
    p = sub.add_parser("agent", help="a request to the agent in Linux")
    p.add_argument("op")
    p.add_argument("args", nargs="?", default="{}")
    p.add_argument("--timeout", type=float, default=30)
    p = sub.add_parser("qmp", help="a command for QEMU's monitor")
    p.add_argument("op")
    p.add_argument("args", nargs="?", default="")
    p = sub.add_parser("call", help="any op of RemoteControl.swift")
    p.add_argument("op")
    p.add_argument("args", nargs="?", default="{}")
    p.add_argument("--timeout", type=float, default=120)
    sub.add_parser("bench", help="run the Steam benchmark and print its report")
    p = sub.add_parser("screen", help="a picture of the Linux screen")
    p.add_argument("file", type=Path)
    p.add_argument("--app", action="store_true", help="iDeck's own window instead")
    p = sub.add_parser("pull", help="copy iDeck's Logs folder")
    p.add_argument("dir", type=Path)
    a = ap.parse_args(argv)

    def show(value) -> None:
        print(json.dumps(value, indent=2, sort_keys=True))

    try:
        if a.cmd == "devices":
            for d in usb_devices():
                # The serial number identifies the device; its end is enough to tell two apart.
                print(d.get("DeviceID"), "USB", "serial ..." + str(d.get("Properties", {}).get("SerialNumber", ""))[-4:])
            return 0
        with connect() as lab:
            if a.cmd == "status":
                show(lab.call("status"))
            elif a.cmd == "start":
                lab.call("linux.start", {"show": a.show})
            elif a.cmd == "shutdown":
                lab.call("linux.shutdown")
            elif a.cmd == "wait":
                show(lab.wait_phase(a.phase, a.timeout))
            elif a.cmd == "set":
                changes = {}
                for pair in a.pairs:
                    name, _, value = pair.partition("=")
                    changes[name] = setting_value(value)
                after = lab.call("settings.set", changes, timeout=180)
                show({name: after.get(name) for name in changes})
            elif a.cmd == "settings":
                show(lab.call("settings.get"))
            elif a.cmd == "agent":
                show(lab.agent(a.op, json.loads(a.args), a.timeout))
            elif a.cmd == "qmp":
                show(lab.qmp(a.op, json.loads(a.args) if a.args else None))
            elif a.cmd == "call":
                show(lab.call(a.op, json.loads(a.args), a.timeout))
            elif a.cmd == "bench":
                show(lab.bench())
            elif a.cmd == "screen":
                print(lab.picture(a.file, app=a.app))
            elif a.cmd == "pull":
                for name in lab.pull_logs(a.dir):
                    print(name)
        return 0
    except (LabError, ConnectionError, TimeoutError) as e:
        print(f"ipad_lab: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
