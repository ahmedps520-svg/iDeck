#!/usr/bin/env python3
"""Sets Steam's own light-interface settings before the client starts.

  steam_prefs.py --light     (run by ideck-steam-launch as user deck)

Steam's client settings name their store and key (SteamDatabase/Protobufs,
steammessages_clientsettings.proto):

  library_low_perf_mode        ConfigStore_UserLocal  "LibraryLowPerfMode"
  library_low_bandwidth_mode   ConfigStore_UserLocal  "LibraryLowBandwidthMode"
  accessibility_reduce_motion  ConfigStore_UserLocal  "Accessibility/ReduceMotion"
  enable_marketing_messages    ConfigStore_UserLocal  "news\\NotifyAvailableGames"

The UserLocal store is userdata/<account>/config/localconfig.vdf, root key
"UserLocalConfigStore". A name with "/" or "\\" in it is a path of blocks;
other names sit directly under the root.
- Low Performance Mode turns off the library's animations, blur and
  trailers; Low Bandwidth Mode loads smaller images and no animated content.
- Reduce Motion (Settings > Accessibility) limits animations in the rest of
  the client.
- NotifyAvailableGames off: no news window after sign-in (Settings >
  Interface, "Notify me about additions or changes to my games...").
Under emulation, drawing is the most expensive thing Steam's software-drawn
UI does (Skia's floating-point raster and image decoding), and every frame
of an animation is drawn again.

Only these keys are changed. The rest of the file keeps its exact bytes, so
nothing Steam wrote is reformatted or lost. Steam reads the file at start
and writes it back on exit with the values it loaded. Settings in Steam's
roaming store (they follow the account to other computers) are not touched.

Steam's start waits for this script, and Python is emulated: it imports
only os and sys (argparse, tempfile and pathlib together took longer to
import than a 200 KB localconfig.vdf takes to edit).
"""
import os
import sys

STEAM = os.path.join(os.path.expanduser("~"), ".local", "share", "Steam")
LIGHT = {
    "LibraryLowPerfMode": "1",
    "LibraryLowBandwidthMode": "1",
    "Accessibility/ReduceMotion": "1",
    "news/NotifyAvailableGames": "0",
}


def _tokens(text: str):
    """(kind, start, end, value) for "strings", { and }; skips // comments."""
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
        elif c == "/" and text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
        elif c in "{}":
            yield (c, i, i + 1, c)
            i += 1
        elif c == '"':
            j, out = i + 1, []
            while j < n and text[j] != '"':
                if text[j] == "\\" and j + 1 < n:
                    out.append(text[j:j + 2])
                    j += 2
                else:
                    out.append(text[j])
                    j += 1
            yield ("str", i, j + 1, "".join(out))
            i = j + 1
        else:  # unquoted token
            j = i
            while j < n and text[j] not in " \t\r\n{}\"":
                j += 1
            yield ("str", i, j, text[i:j])
            i = j


def _render(tree: dict, depth: int, nl: str) -> str:
    out = []
    for key, value in tree.items():
        tabs = "\t" * depth
        if isinstance(value, dict):
            out.append(f'{tabs}"{key}"{nl}{tabs}{{{nl}{_render(value, depth + 1, nl)}{tabs}}}{nl}')
        else:
            out.append(f'{tabs}"{key}"\t\t"{value}"{nl}')
    return "".join(out)


def _edit(text: str, values: dict, root: str):
    """Returns (new text, {key: the value it had, None if it was absent})."""
    toks = list(_tokens(text))
    start = None
    for k in range(len(toks) - 1):
        if toks[k][0] == "str" and toks[k][3] == root and toks[k + 1][0] == "{":
            start = k + 2
            break
    if start is None:
        raise ValueError(f"no {root} block")
    # Names compare without case, as in Steam's KeyValues ("News" is "news").
    want = {tuple(part.lower() for part in key.split("/")): key for key in values}
    before = {key: None for key in values}
    edits = []    # (begin, end, replacement), applied back to front
    closes = {}   # path of a block below the root -> offset of its "}"
    path = []     # the blocks we are inside
    k = start
    while k < len(toks):
        kind, b, _, val = toks[k]
        if kind == "}":
            # Of two blocks with one name Steam reads the first.
            closes.setdefault(tuple(path), b)
            if not path:
                break
            path.pop()
            k += 1
        elif kind == "{":  # a block without a name
            path.append("")
            k += 1
        elif k + 1 < len(toks) and toks[k + 1][0] == "{":
            path.append(val.lower())
            k += 2
        elif k + 1 < len(toks) and toks[k + 1][0] == "str":
            key = want.get(tuple(path) + (val.lower(),))
            if key is not None and before[key] is None:
                before[key] = toks[k + 1][3]
                edits.append((toks[k + 1][1], toks[k + 1][2], f'"{values[key]}"'))
            k += 2
        else:
            k += 1
    if () not in closes:
        raise ValueError(f"unterminated {root} block")
    # Missing keys go to the end of the deepest block that exists, with any
    # blocks still needed around them.
    pending = {}
    for lowered, key in want.items():
        if before[key] is not None:
            continue
        depth = next(n for n in range(len(lowered) - 1, -1, -1) if lowered[:n] in closes)
        node = pending.setdefault(lowered[:depth], {})
        names = key.split("/")
        for name in names[depth:-1]:
            node = node.setdefault(name, {})
        node[names[-1]] = values[key]
    nl = "\r\n" if "\r\n" in text else "\n"
    for anchor, tree in pending.items():
        close_at = closes[anchor]
        line_start = text.rfind("\n", 0, close_at) + 1
        body = _render(tree, len(anchor) + 1, nl)
        if text[line_start:close_at].strip():  # the "}" shares its line
            edits.append((close_at, close_at, nl + body + "\t" * len(anchor)))
        else:
            edits.append((line_start, line_start, body))
    for b, e, rep in sorted(edits, reverse=True):
        text = text[:b] + rep + text[e:]
    return text, before


def set_values(text: str, values: dict, root: str = "UserLocalConfigStore") -> str:
    """Sets string values under `root`, keeping every other byte.

    A key is a name directly under the root or a "/"-separated path of
    blocks ("news/NotifyAvailableGames")."""
    return _edit(text, values, root)[0]


def apply(values: dict, steam=STEAM) -> list:
    """Sets `values` for every account under `steam` (a path); returns the
    files it changed."""
    changed = []
    userdata = os.path.join(os.fspath(steam), "userdata")
    try:
        accounts = sorted(os.listdir(userdata))
    except OSError:
        accounts = []  # nobody has signed in yet
    for account in accounts:
        cfg = os.path.join(userdata, account, "config", "localconfig.vdf")
        if not os.path.isfile(cfg):
            continue
        try:
            # newline="": the file's own line ends, as they are.
            with open(cfg, encoding="utf-8", newline="") as f:
                old = f.read()
            new, before = _edit(old, values, "UserLocalConfigStore")
        except (OSError, UnicodeDecodeError, ValueError) as e:
            print(f"steam_prefs: {cfg}: {e}", file=sys.stderr)
            continue
        if new != old:
            # A new file next to it, then renamed over it: Steam never sees
            # half of it. Only the account's owner may read it.
            tmp = os.path.join(os.path.dirname(cfg), f".localconfig.{os.getpid()}")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(new)
            os.replace(tmp, cfg)
            changed.append(cfg)
            # What Steam had there: a key Steam wrote itself confirms where
            # it keeps that setting.
            was = ", ".join(f"{key} was {'absent' if before[key] is None else before[key]}"
                            for key in values if before[key] != values[key])
            print(f"steam_prefs: light settings written ({was})")
    return changed


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv != ["--light"]:
        print(__doc__, file=sys.stderr)
        return 2
    # Low Performance and Low Bandwidth library modes and Reduce Motion on,
    # news window off.
    apply(LIGHT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
