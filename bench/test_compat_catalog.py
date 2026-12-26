"""Compare CLI contracts, not browser execution. Run with release tabkite on PATH."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from collections import Counter
from pathlib import Path

CATALOG = json.loads(Path(__file__).with_name("compat_catalog.json").read_text())
FLAGS = CATALOG["globals"]
VERSION = f"agent-browser {CATALOG['version']}\n".encode()
GUARD = "catalog-guard"
GUARD_ERROR = f"Invalid --restore-save value '{GUARD}'. Use auto, always, or never."


def routes():
    for kind, entries in CATALOG["routes"].items():
        for path in entries:
            yield path, (kind, entries[path] if isinstance(entries, dict) else [])


ROUTES = dict(routes())
for alias, target in CATALOG["aliases"].items():
    ROUTES[alias] = ROUTES[target]


def invoke(prefix, args, cwd, env):
    result = subprocess.run(
        [*prefix, *args],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=5,
        check=False,
    )
    return result.returncode, result.stdout, result.stderr


class CompatCatalog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        direct = shutil.which("agent-browser")
        wrapper = shutil.which("tabkite")
        if not direct or not wrapper:
            raise RuntimeError("Put agent-browser and the release tabkite on PATH")
        tmp = tempfile.TemporaryDirectory(prefix="catalog-")
        cls.addClassCleanup(tmp.cleanup)
        cls.cwd = Path(tmp.name)
        (cls.cwd / "config.json").write_text('{"json":true}')
        cls.env = {
            "PATH": os.environ["PATH"],
            "HOME": tmp.name,
            "TMPDIR": tmp.name,
            "NO_COLOR": "1",
            "AGENT_BROWSER_SESSION": "catalog",
            "AGENT_BROWSER_NAMESPACE": "catalog",
            "AGENT_BROWSER_SOCKET_DIR": str(cls.cwd / "sockets"),
            "AGENT_BROWSER_AUTO_CONNECT": "false",
            "AGENT_BROWSER_NO_VERSION_CHECK": "1",
            "AGENT_BROWSER_EXECUTABLE_PATH": str(cls.cwd / "no-browser"),
        }
        cls.direct = [direct]
        cls.wrapped = [wrapper, "--backend", "agent-browser"]
        cls.by_env = [wrapper]
        cls.attempted = Counter()
        cls.passed = Counter()
        # Fail closed before relying on 0.45.1's help and validation ordering.
        for prefix in (cls.direct, cls.wrapped, cls.by_env):
            env = cls.env
            if prefix == cls.by_env:
                env = {**env, "TABKITE_BACKEND": "agent-browser"}
            if invoke(prefix, ["--version"], cls.cwd, env) != (0, VERSION, b""):
                raise RuntimeError(f"Expected {VERSION.strip()!r} via {prefix}")

    @classmethod
    def tearDownClass(cls):
        top = {path.split()[0] for path in ROUTES}
        env = CATALOG["environment"]
        print(
            json.dumps(
                {
                    "version": CATALOG["version"],
                    "total_comparisons": sum(cls.attempted.values()),
                    "parity_mismatches": sum(cls.attempted.values())
                    - sum(cls.passed.values()),
                    "top_level": len(top),
                    "nested_paths": len(ROUTES) - len(top),
                    "alias_paths": len(CATALOG["aliases"]),
                    "root_help_fallback": len(CATALOG["root_help_fallback"]),
                    "global_spellings": sum(
                        len(FLAGS[k])
                        for k in ("value", "optional_value", "boolean", "control")
                    ),
                    "environment_inventory": {k: len(v) for k, v in env.items()},
                    "comparisons": cls.attempted,
                    "passed": cls.passed,
                    "runtime_browser_actions": 0,
                    "requires_live_validation": list(
                        CATALOG["requires_live_validation"]
                    ),
                },
                sort_keys=True,
            )
        )

    def compare(self, group, args, code=0, env=None, by_env=False):
        self.attempted[group] += 1
        env = self.env if env is None else {**self.env, **env}
        expected = invoke(self.direct, args, self.cwd, env)
        prefix = self.wrapped
        if by_env:
            prefix = self.by_env
            env = {**env, "TABKITE_BACKEND": "agent-browser"}
        actual = invoke(prefix, args, self.cwd, env)
        self.assertEqual(
            expected[0], code, (args, expected[1][:160], expected[2][:160])
        )
        self.assertEqual(actual[0], code, (args, actual[1][:160], actual[2][:160]))
        # Do not send a many-KiB help or skills diff to the test runner.
        for stream, left, right in zip(("stdout", "stderr"), expected[1:], actual[1:]):
            if left != right:
                self.fail(
                    f"{args} {stream} differs ({len(left)} vs {len(right)} bytes)"
                )
        self.passed[group] += 1
        return actual[1], actual[2]

    def test_help(self):
        root, _ = self.compare("control", ["--help"])
        self.assertIn(b"Usage: agent-browser", root)
        advertised = set(re.findall(rb"\b(?:[A-Z][A-Z0-9]+_)+[A-Z0-9]+\b", root))
        env = CATALOG["environment"]
        self.assertEqual(
            advertised, {s.encode() for s in env["help"] + env["source_tests_only"]}
        )
        for args in ([], ["-h"], ["--version"], ["-V"]):
            with self.subTest(args=args):
                stdout, _ = self.compare("control", args)
                expected = VERSION if args and args[0] in ("-V", "--version") else root
                self.assertTrue(stdout == expected)

        # In this release all nested help is parent help. Eight parents fall
        # back to root help; none of these outputs proves subcommand support.
        nested_paths = {}
        for path in ROUTES:
            name, space, _ = path.partition(" ")
            if space:
                nested_paths.setdefault(name, []).append(path)
        for name in sorted(path for path in ROUTES if " " not in path):
            with self.subTest(command=name):
                parent, _ = self.compare("command_help", [name, "--help"])
                self.assertTrue(parent)
                self.assertEqual(parent == root, name in CATALOG["root_help_fallback"])
                for path in nested_paths.get(name, ()):
                    with self.subTest(path=path):
                        nested, _ = self.compare(
                            "nested_help", [*path.split(), "--help"]
                        )
                        self.assertTrue(nested == parent)

    def parse(self, args, kind):
        # main.rs validates restore-save AFTER parsing but BEFORE daemon,
        # local state dispatch and browser launch. Never use this guard for
        # the earlier special dispatches (install, chat, close --all, etc.).
        argv = ["--json", "--restore-save", GUARD, *args]
        group = "accepted_parse" if kind == "parse_only" else "rejected_parse"
        stdout, _ = self.compare(group, argv, 1, {"AGENT_BROWSER_RESTORE_SAVE": GUARD})
        reply = json.loads(stdout)
        self.assertFalse(reply["success"])
        if kind == "parse_only":
            self.assertEqual(reply["error"], GUARD_ERROR)
        else:
            self.assertEqual(reply["type"], kind)
            self.assertNotEqual(reply["error"], GUARD_ERROR)

    def test_arguments(self):
        for path, (kind, tail) in ROUTES.items():
            if kind not in (
                "parse_only",
                "invalid_value",
                "missing_arguments",
                "unknown_subcommand",
            ):
                continue
            with self.subTest(path=path):
                self.parse([*path.split(), *tail], kind)
        for name, args in CATALOG["argument_variants"].items():
            with self.subTest(variant=name):
                self.parse(args, "parse_only")
        for kind, cases in CATALOG["rejections"].items():
            for args in cases:
                with self.subTest(args=args):
                    self.parse(args, kind)

    def test_local_dispatch(self):
        for path, (kind, tail) in ROUTES.items():
            if kind not in ("local_read", "local_invalid"):
                continue
            with self.subTest(path=path):
                code = 0 if kind == "local_read" else 2 if path == "mcp call" else 1
                stdout, stderr = self.compare(
                    kind, ["--json", *path.split(), *tail], code
                )
                self.assertTrue(stdout or stderr)
                if path == "session info":
                    self.assertFalse(json.loads(stdout)["data"]["active"])
                elif path == "session list":
                    self.assertEqual(json.loads(stdout)["data"]["sessions"], [])

    def test_global_flags(self):
        # session returns before any launch/provider logic. Putting each
        # option first checks its consumption, not its effect in a browser.
        values = FLAGS["value"] | FLAGS["optional_value"]
        cases = [[flag] for flag in FLAGS["boolean"]]
        cases.extend([flag, value] for flag, value in values.items())
        cases.extend(
            [f"{flag}={values.get(flag, 'false')}"] for flag in FLAGS["equals"]
        )
        for flag, choices in [
            ("--engine", CATALOG["engines"]),
            ("--provider", CATALOG["providers"]),
        ]:
            cases.extend([flag, choice] for choice in choices if choice != values[flag])
        for args in cases:
            with self.subTest(args=args):
                argv = [*args, "session"]
                if args[0] not in ("--json", "--config"):
                    argv.append("--json")
                stdout, _ = self.compare("global_parse", argv)
                expected = args[1] if args[0] == "--session" else "catalog"
                self.assertEqual(json.loads(stdout)["data"]["session"], expected)

    def test_environment(self):
        for args, env, session in [
            (
                ["session"],
                {"AGENT_BROWSER_JSON": "1", "AGENT_BROWSER_SESSION": "env_1"},
                "env_1",
            ),
            (
                ["--session", "cli", "session"],
                {"AGENT_BROWSER_CONFIG": "config.json"},
                "cli",
            ),
        ]:
            with self.subTest(args=args):
                stdout, _ = self.compare("environment", args, env=env, by_env=True)
                self.assertEqual(json.loads(stdout)["data"]["session"], session)
        for name, value, command, kind in [
            ("AGENT_BROWSER_SESSION", "bad name", "click", "invalid_session_name"),
            ("AGENT_BROWSER_RESTORE_SAVE", GUARD, "snapshot", "invalid_value"),
        ]:
            with self.subTest(name=name):
                stdout, _ = self.compare(
                    "environment",
                    ["--json", command],
                    1,
                    {name: value},
                    by_env=True,
                )
                self.assertEqual(json.loads(stdout)["type"], kind)
        self.compare("environment", ["snapshot", "-h"], by_env=True)
        self.compare("environment", ["not-a-command", "--help"], 1, by_env=True)


if __name__ == "__main__":
    unittest.main()
