#!/usr/bin/env python3
"""Unit and integration tests for tools/polyglot_guard.py (stdlib unittest)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import polyglot_guard as guard  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )
    return res.stdout


def _init_git_repo(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "ci@polyglot.example")
    _git(repo, "config", "user.name", "Polyglot CI")


def _write(repo: Path, rel_path: str, content: str) -> Path:
    full = repo / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(content, encoding="utf-8", newline="\n")
    return full


def _commit_all(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD").strip()


def _run_guard_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(TOOLS_DIR / "polyglot_guard.py"), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )


class TestArchCyclesAndParsing(unittest.TestCase):
    def test_dot_paths_and_ignored_dirs_are_preserved(self) -> None:
        self.assertEqual(guard.normalize_rel_path("./.dart_tool/a.dart"), ".dart_tool/a.dart")
        self.assertEqual(guard.normalize_rel_path(".eslintrc.js"), ".eslintrc.js")
        self.assertTrue(guard.has_ignored_dir(".dart_tool/a.dart"))
        self.assertTrue(guard.has_ignored_dir(".gradle/cache.dart"))
        self.assertFalse(guard.has_ignored_dir(".storybook/main.ts"))

    def test_tarjan_full_and_incremental_dart_cycles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            _write(repo, "pubspec.yaml", "name: demo_app\n")
            _write(repo, "lib/a.dart", "import 'package:demo_app/b.dart';\nclass A {}\n")
            _write(repo, "lib/b.dart", "import 'a.dart';\nclass B {}\n")
            _write(
                repo,
                "lib/c.dart",
                "// import 'a.dart';\nconst s = '''\nimport 'b.dart';\n''';\nclass C {}\n",
            )
            _write(
                repo,
                "lib/c.g.dart",
                "// GENERATED CODE - DO NOT MODIFY BY HAND\nimport 'a.dart';\n",
            )
            _commit_all(repo, "base with existing 2-node cycle")
            _git(repo, "checkout", "-b", "feat/test")

            res_zero = _run_guard_cli(
                "arch", "--repo", str(repo), "--base", "main", "--require-zero-cycles", "--json"
            )
            self.assertEqual(res_zero.returncode, 1, res_zero.stdout + res_zero.stderr)
            report = json.loads(res_zero.stdout)
            self.assertEqual(report["cycle_count"], 1)
            self.assertEqual(report["violations"][0]["rule"], "import-cycle")
            self.assertIn("lib/a.dart", report["violations"][0]["message"])
            self.assertIn("lib/b.dart", report["violations"][0]["message"])

            # Incremental mode with untouched existing cycle passes
            _write(repo, "lib/d.dart", "import 'c.dart';\nclass D {}\n")
            res_inc_ok = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res_inc_ok.returncode, 0, res_inc_ok.stdout + res_inc_ok.stderr)

            # Expanding existing cycle to a->b->c->a must fail
            _write(repo, "lib/b.dart", "import 'c.dart';\nclass B {}\n")
            _write(repo, "lib/c.dart", "import 'a.dart';\nclass C {}\n")
            res_expand = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res_expand.returncode, 1, res_expand.stdout + res_expand.stderr)
            exp_report = json.loads(res_expand.stdout)
            self.assertIn(
                "import-cycle-regression", [v["rule"] for v in exp_report["violations"]]
            )

    def test_ts_relative_esm_and_semicolonless_bare_imports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            _write(repo, "src/init.ts", "export const init = 1\n")
            _write(
                repo,
                "src/index.ts",
                "import './init'\nimport { alpha } from './alpha.js'\nexport { alpha }\n",
            )
            _write(
                repo,
                "src/alpha.ts",
                "import { beta } from './sub'\nexport const alpha = () => beta()\n",
            )
            _write(repo, "src/sub/index.ts", "export const beta = () => 42\n")
            _commit_all(repo, "acyclic ts base")
            _git(repo, "checkout", "-b", "feat/ts-cycle")

            res_ok = _run_guard_cli(
                "arch", "--repo", str(repo), "--base", "main", "--require-zero-cycles"
            )
            self.assertEqual(res_ok.returncode, 0, res_ok.stdout + res_ok.stderr)

            # Bare import cycle: init.ts -> index.ts -> init.ts (no semicolons)
            _write(repo, "src/init.ts", "import './index'\nexport const init = 1\n")
            res_fail = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res_fail.returncode, 1)
            report = json.loads(res_fail.stdout)
            self.assertIn("import-cycle-regression", [v["rule"] for v in report["violations"]])

    def test_arch_fails_closed_when_base_ref_is_unresolvable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            _write(repo, "pubspec.yaml", "name: base_demo\n")
            _write(repo, "lib/a.dart", "class A {}\n")
            _commit_all(repo, "init")

            res = _run_guard_cli("arch", "--repo", str(repo), "--base", "nonexistent-ref-xyz")
            self.assertEqual(res.returncode, 2)
            self.assertIn("unable to resolve base ref", res.stderr)

    def test_rename_in_existing_cycle_passes_but_expansion_or_new_cycle_at_old_path_fails(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            _write(repo, "pubspec.yaml", "name: rename_cycle_demo\n")
            _write(
                repo,
                "lib/a.dart",
                (
                    "import 'b.dart';\n"
                    "class Alpha {\n"
                    "  final String label = 'alpha-cycle-node';\n"
                    "  int compute(int x) => x + 1;\n"
                    "}\n"
                ),
            )
            _write(
                repo,
                "lib/b.dart",
                (
                    "import 'a.dart';\n"
                    "class Beta {\n"
                    "  final String label = 'beta-cycle-node';\n"
                    "  int compute(int x) => x + 2;\n"
                    "}\n"
                ),
            )
            _write(repo, "lib/c.dart", "class Gamma { int value = 3; }\n")
            _commit_all(repo, "base with 2-node cycle a<->b")
            _git(repo, "checkout", "-b", "feat/rename-cycle")

            # 1. Pure rename of cycle member a.dart -> a_renamed.dart (imports updated) => PASS
            _git(repo, "mv", "lib/a.dart", "lib/a_renamed.dart")
            _write(
                repo,
                "lib/b.dart",
                (
                    "import 'a_renamed.dart';\n"
                    "class Beta {\n"
                    "  final String label = 'beta-cycle-node';\n"
                    "  int compute(int x) => x + 2;\n"
                    "}\n"
                ),
            )
            _commit_all(repo, "rename a.dart -> a_renamed.dart")

            res_renamed = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res_renamed.returncode, 0, res_renamed.stdout + res_renamed.stderr)
            renamed_report = json.loads(res_renamed.stdout)
            self.assertEqual(renamed_report["violations"], [])
            self.assertEqual(renamed_report["cycle_count"], 1)

            # 2. Cross-directory move of renamed cycle member => still PASS
            (repo / "lib/sub").mkdir(parents=True, exist_ok=True)
            _git(repo, "mv", "lib/a_renamed.dart", "lib/sub/a_moved.dart")
            _write(
                repo,
                "lib/sub/a_moved.dart",
                (
                    "import '../b.dart';\n"
                    "class Alpha {\n"
                    "  final String label = 'alpha-cycle-node';\n"
                    "  int compute(int x) => x + 1;\n"
                    "}\n"
                ),
            )
            _write(
                repo,
                "lib/b.dart",
                (
                    "import 'sub/a_moved.dart';\n"
                    "class Beta {\n"
                    "  final String label = 'beta-cycle-node';\n"
                    "  int compute(int x) => x + 2;\n"
                    "}\n"
                ),
            )
            res_moved = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res_moved.returncode, 0, res_moved.stdout + res_moved.stderr)
            self.assertEqual(json.loads(res_moved.stdout)["violations"], [])

            # 3. Rename + pull new node c.dart into the cycle (a_moved -> b -> c -> a_moved) => FAIL
            _write(
                repo,
                "lib/b.dart",
                (
                    "import 'c.dart';\n"
                    "class Beta {\n"
                    "  final String label = 'beta-cycle-node';\n"
                    "  int compute(int x) => x + 2;\n"
                    "}\n"
                ),
            )
            _write(repo, "lib/c.dart", "import 'sub/a_moved.dart';\nclass Gamma { int value = 3; }\n")
            res_expanded = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res_expanded.returncode, 1, res_expanded.stdout + res_expanded.stderr)
            exp_report = json.loads(res_expanded.stdout)
            self.assertIn(
                "import-cycle-regression", [v["rule"] for v in exp_report["violations"]]
            )

            # 4. Decouple a_moved but introduce a brand-new lib/a.dart cycling with b.dart => FAIL
            _write(repo, "lib/c.dart", "class Gamma { int value = 3; }\n")
            _write(
                repo,
                "lib/sub/a_moved.dart",
                (
                    "class Alpha {\n"
                    "  final String label = 'alpha-cycle-node';\n"
                    "  int compute(int x) => x + 1;\n"
                    "}\n"
                ),
            )
            _write(repo, "lib/a.dart", "import 'b.dart';\nclass BrandNewA {}\n")
            _write(
                repo,
                "lib/b.dart",
                (
                    "import 'a.dart';\n"
                    "class Beta {\n"
                    "  final String label = 'beta-cycle-node';\n"
                    "  int compute(int x) => x + 2;\n"
                    "}\n"
                ),
            )
            res_new_at_old = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(
                res_new_at_old.returncode, 1, res_new_at_old.stdout + res_new_at_old.stderr
            )
            self.assertIn(
                "import-cycle-regression",
                [v["rule"] for v in json.loads(res_new_at_old.stdout)["violations"]],
            )

    def test_injective_rename_mapping_handles_swaps_chains_and_overwrites(self) -> None:
        # Swap a <-> b: both identities preserved simultaneously
        swap = {"lib/a.dart": "lib/b.dart", "lib/b.dart": "lib/a.dart"}
        self.assertEqual(
            guard.find_new_or_expanded_cycles(
                [("lib/a.dart", "lib/b.dart")],
                [("lib/a.dart", "lib/b.dart")],
                rename_map=swap,
            ),
            [],
        )

        # Chain a -> b, b -> c: base cycle {a, b} remaps to {b, c}
        chain = {"lib/a.dart": "lib/b.dart", "lib/b.dart": "lib/c.dart"}
        self.assertEqual(
            guard.find_new_or_expanded_cycles(
                [("lib/a.dart", "lib/b.dart")],
                [("lib/b.dart", "lib/c.dart")],
                rename_map=chain,
            ),
            [],
        )
        self.assertEqual(
            guard.find_new_or_expanded_cycles(
                [("lib/a.dart", "lib/b.dart")],
                [("lib/a.dart", "lib/b.dart")],
                rename_map=chain,
            ),
            [("lib/a.dart", "lib/b.dart")],
        )

        # Overwrite y -> x (old x deleted, unrelated y moved onto x): old x must NOT alias HEAD x
        overwrite = {"lib/y.dart": "lib/x.dart"}
        self.assertIsNone(guard.map_base_path_to_head("lib/x.dart", overwrite))
        self.assertEqual(guard.map_base_path_to_head("lib/y.dart", overwrite), "lib/x.dart")
        self.assertEqual(
            guard.find_new_or_expanded_cycles(
                [("lib/b.dart", "lib/x.dart")],
                [("lib/b.dart", "lib/x.dart")],
                rename_map=overwrite,
            ),
            [("lib/b.dart", "lib/x.dart")],
        )
        self.assertEqual(
            len(
                guard.find_added_dart_parts(
                    "part 'x.dart';\n",
                    "part 'x.dart';\n",
                    base_path="lib/root.dart",
                    head_path="lib/root.dart",
                    rename_map=overwrite,
                )
            ),
            1,
        )


class TestArchDartPartGuard(unittest.TestCase):
    def test_blocks_new_handwritten_part_and_exempts_generated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            _write(repo, "pubspec.yaml", "name: part_demo\n")
            _write(repo, "lib/legacy.dart", "part 'legacy_extra.dart';\nclass Legacy {}\n")
            _write(repo, "lib/legacy_extra.dart", "part of 'legacy.dart';\n")
            _commit_all(repo, "base with legacy part")
            _git(repo, "checkout", "-b", "feat/parts")

            _write(
                repo,
                "lib/legacy.dart",
                (
                    "part 'legacy_extra.dart';\n"
                    "part 'legacy.g.dart';\n"
                    "part 'legacy.freezed.dart';\n"
                    "// part 'commented.dart';\n"
                    "const doc = '''\npart 'in_string.dart';\n''';\n"
                    "class Legacy { int x = 1; }\n"
                ),
            )
            _write(
                repo,
                "lib/legacy.g.dart",
                "// GENERATED CODE - DO NOT MODIFY BY HAND\npart of 'legacy.dart';\n",
            )
            res_pass = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res_pass.returncode, 0, res_pass.stdout + res_pass.stderr)

            _write(repo, "lib/new_split.dart", "part 'new_split_helpers.dart';\nclass NewSplit {}\n")
            _write(repo, "lib/new_split_helpers.dart", "part of 'new_split.dart';\n")
            res_fail = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res_fail.returncode, 1)
            report = json.loads(res_fail.stdout)
            part_violations = [
                v for v in report["violations"] if v["rule"] == "no-new-dart-part"
            ]
            self.assertEqual(len(part_violations), 2, report)

    def test_rename_existing_dart_part_parent_and_child_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            _write(repo, "pubspec.yaml", "name: part_rename_demo\n")
            _write(
                repo,
                "lib/screens/chat_screen.dart",
                (
                    "part 'chat_screen_header.dart';\n"
                    "part 'sub/chat_screen_footer.dart';\n"
                    "class ChatScreen {\n"
                    "  final String title = 'chat-screen-root';\n"
                    "  int renderCount() => 1;\n"
                    "}\n"
                ),
            )
            _write(
                repo,
                "lib/screens/chat_screen_header.dart",
                (
                    "part of 'chat_screen.dart';\n"
                    "extension ChatScreenHeader on ChatScreen {\n"
                    "  String headerLabel() => 'header';\n"
                    "}\n"
                ),
            )
            _write(
                repo,
                "lib/screens/sub/chat_screen_footer.dart",
                (
                    "part of '../chat_screen.dart';\n"
                    "extension ChatScreenFooter on ChatScreen {\n"
                    "  String footerLabel() => 'footer';\n"
                    "}\n"
                ),
            )
            _commit_all(repo, "base with legacy handwritten parts")
            _git(repo, "checkout", "-b", "feat/rename-parts")

            # 1. Rename parent library in-place and update both children's `part of` => PASS
            _git(repo, "mv", "lib/screens/chat_screen.dart", "lib/screens/chat_view.dart")
            _write(
                repo,
                "lib/screens/chat_screen_header.dart",
                (
                    "part of 'chat_view.dart';\n"
                    "extension ChatScreenHeader on ChatScreen {\n"
                    "  String headerLabel() => 'header';\n"
                    "}\n"
                ),
            )
            _write(
                repo,
                "lib/screens/sub/chat_screen_footer.dart",
                (
                    "part of '../chat_view.dart';\n"
                    "extension ChatScreenFooter on ChatScreen {\n"
                    "  String footerLabel() => 'footer';\n"
                    "}\n"
                ),
            )
            _commit_all(repo, "rename parent library")

            res_parent = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res_parent.returncode, 0, res_parent.stdout + res_parent.stderr)
            self.assertEqual(json.loads(res_parent.stdout)["violations"], [])

            # 2. Move parent across dirs + rename child + mix relative & package: URIs => PASS
            (repo / "lib/features/chat").mkdir(parents=True, exist_ok=True)
            _git(repo, "mv", "lib/screens/chat_view.dart", "lib/features/chat/chat_view.dart")
            _git(
                repo,
                "mv",
                "lib/screens/chat_screen_header.dart",
                "lib/features/chat/chat_header.dart",
            )
            _write(
                repo,
                "lib/features/chat/chat_view.dart",
                (
                    "part 'chat_header.dart';\n"
                    "part '../../screens/sub/chat_screen_footer.dart';\n"
                    "class ChatScreen {\n"
                    "  final String title = 'chat-screen-root';\n"
                    "  int renderCount() => 1;\n"
                    "}\n"
                ),
            )
            _write(
                repo,
                "lib/features/chat/chat_header.dart",
                (
                    "part of 'chat_view.dart';\n"
                    "extension ChatScreenHeader on ChatScreen {\n"
                    "  String headerLabel() => 'header';\n"
                    "}\n"
                ),
            )
            _write(
                repo,
                "lib/screens/sub/chat_screen_footer.dart",
                (
                    "part of 'package:part_rename_demo/features/chat/chat_view.dart';\n"
                    "extension ChatScreenFooter on ChatScreen {\n"
                    "  String footerLabel() => 'footer';\n"
                    "}\n"
                ),
            )
            res_both = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res_both.returncode, 0, res_both.stdout + res_both.stderr)
            self.assertEqual(json.loads(res_both.stdout)["violations"], [])

    def test_rename_dart_part_still_blocks_added_part_or_converted_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            _write(repo, "pubspec.yaml", "name: part_sneak_demo\n")
            _write(
                repo,
                "lib/chat_screen.dart",
                (
                    "part 'chat_header.dart';\n"
                    "class ChatScreen {\n"
                    "  final String name = 'chat';\n"
                    "  int count() => 1;\n"
                    "}\n"
                ),
            )
            _write(
                repo,
                "lib/chat_header.dart",
                (
                    "part of 'chat_screen.dart';\n"
                    "extension ChatHeader on ChatScreen { String h() => 'h'; }\n"
                ),
            )
            _write(
                repo,
                "lib/utils.dart",
                (
                    "class ChatUtils {\n"
                    "  static String format(String s) => s.trim();\n"
                    "}\n"
                ),
            )
            _commit_all(repo, "base with one legacy part and one normal file")
            _git(repo, "checkout", "-b", "feat/sneaky-part")

            # Rename parent AND sneak in a brand-new `part` + `part of` => MUST FAIL
            _git(repo, "mv", "lib/chat_screen.dart", "lib/chat_view.dart")
            _write(
                repo,
                "lib/chat_view.dart",
                (
                    "part 'chat_header.dart';\n"
                    "part 'chat_extra.dart';\n"
                    "class ChatScreen {\n"
                    "  final String name = 'chat';\n"
                    "  int count() => 1;\n"
                    "}\n"
                ),
            )
            _write(
                repo,
                "lib/chat_header.dart",
                (
                    "part of 'chat_view.dart';\n"
                    "extension ChatHeader on ChatScreen { String h() => 'h'; }\n"
                ),
            )
            _write(repo, "lib/chat_extra.dart", "part of 'chat_view.dart';\n")
            res_sneak = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res_sneak.returncode, 1, res_sneak.stdout + res_sneak.stderr)
            sneak_violations = [
                v
                for v in json.loads(res_sneak.stdout)["violations"]
                if v["rule"] == "no-new-dart-part"
            ]
            self.assertEqual(
                {v["path"] for v in sneak_violations},
                {"lib/chat_view.dart", "lib/chat_extra.dart"},
                sneak_violations,
            )

            # Remove brand-new part; instead rename normal utils.dart and convert it to `part of` => MUST FAIL
            (repo / "lib/chat_extra.dart").unlink()
            _git(repo, "mv", "lib/utils.dart", "lib/chat_utils_part.dart")
            _write(
                repo,
                "lib/chat_view.dart",
                (
                    "part 'chat_header.dart';\n"
                    "part 'chat_utils_part.dart';\n"
                    "class ChatScreen {\n"
                    "  final String name = 'chat';\n"
                    "  int count() => 1;\n"
                    "}\n"
                ),
            )
            _write(
                repo,
                "lib/chat_utils_part.dart",
                (
                    "part of 'chat_view.dart';\n"
                    "class ChatUtils {\n"
                    "  static String format(String s) => s.trim();\n"
                    "}\n"
                ),
            )
            res_conv = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res_conv.returncode, 1, res_conv.stdout + res_conv.stderr)
            conv_violations = [
                v
                for v in json.loads(res_conv.stdout)["violations"]
                if v["rule"] == "no-new-dart-part"
            ]
            self.assertEqual(
                {v["path"] for v in conv_violations},
                {"lib/chat_view.dart", "lib/chat_utils_part.dart"},
                conv_violations,
            )


class TestArchMonotonicStructuralMetrics(unittest.TestCase):
    def test_for_header_semicolons_and_mixin_class_constructor(self) -> None:
        # `for (var i = 0; i < n; i++) { if (x) {} }` must nest the `if` (1 + 2 = 3)
        cc = guard.compute_cognitive_complexity(
            "for (var i = 0; i < n; i++) { if (x) { return i; } }"
        )
        self.assertEqual(cc, 3)

        # Dart 3 `mixin class Foo` must identify class `Foo` and exempt its constructor params
        src = (
            "mixin class MultiParamMixin {\n"
            "  final int a, b, c, d, e, f, g, h;\n"
            "  const MultiParamMixin(this.a, this.b, this.c, this.d, this.e, this.f, this.g, this.h);\n"
            "}\n"
        )
        m = guard.analyze_file_structure("lib/m.dart", src, 0)
        self.assertIsNotNone(m)
        assert m is not None
        self.assertIn("MultiParamMixin", m.class_mutable_fields)
        self.assertNotIn("class", m.class_mutable_fields)

    def test_deep_cohesive_module_is_never_penalized_for_line_count(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            _write(repo, "pubspec.yaml", "name: deep_demo\n")
            _commit_all(repo, "empty base")
            _git(repo, "checkout", "-b", "feat/deep-module")

            lines = [
                "class DeepCohesiveWidget {",
                "  final int a, b, c, d, e, f, g, h, i, j;",
                "  static const int version = 1;",
                "  const DeepCohesiveWidget({",
                "    required this.a, required this.b, required this.c,",
                "    required this.d, required this.e, required this.f,",
                "    required this.g, required this.h, required this.i,",
                "    required this.j,",
                "  });",
            ]
            for idx in range(45):
                lines.append(f"  int helper{idx}(int x) {{")
                lines.append(f"    final y = x + {idx};")
                lines.append("    return y * 2;")
                lines.append("  }")
            lines.append("}")
            _write(repo, "lib/deep_module.dart", "\n".join(lines) + "\n")

            res = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            report = json.loads(res.stdout)
            self.assertEqual(report["violations"], [])
            self.assertEqual(report["advisories"], [])

    def test_fanout_fields_complexity_and_params_monotonic_non_regression(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            _write(repo, "pubspec.yaml", "name: metrics_demo\n")
            for idx in range(6):
                _write(repo, f"lib/dep_{idx}.dart", f"const dep{idx} = {idx};\n")

            legacy_src = (
                "import 'dep_0.dart';\n"
                "import 'dep_1.dart';\n"
                "import 'dep_2.dart';\n"
                "import 'dep_3.dart';\n"
                "class LegacyFat {\n"
                "  static const int kConst = 0;\n"
                "  final int immutable = 1;\n"
                "  int f1 = 0;\n"
                "  int f2 = 0;\n"
                "  int f3 = 0;\n"
                "  int f4 = 0;\n"
                "  int tangled(int a, int b, int c, int d) {\n"
                "    if (a > 0) {\n"
                "      for (var i = 0; i < b; i++) {\n"
                "        if (c > 0 && d > 0) {\n"
                "          return i;\n"
                "        }\n"
                "      }\n"
                "    }\n"
                "    return 0;\n"
                "  }\n"
                "}\n"
            )
            _write(repo, "lib/legacy_fat.dart", legacy_src)
            _commit_all(repo, "base with over-limit legacy file")
            _git(repo, "checkout", "-b", "feat/touch-legacy")

            thresholds = [
                "--max-internal-fanout", "3",
                "--max-class-fields", "3",
                "--max-cognitive-complexity", "5",
                "--max-function-params", "3",
            ]

            _write(repo, "lib/legacy_fat.dart", legacy_src + "// harmless comment\n")
            res_same = _run_guard_cli(
                "arch", "--repo", str(repo), "--base", "main", *thresholds, "--json"
            )
            self.assertEqual(res_same.returncode, 0, res_same.stdout + res_same.stderr)
            same_report = json.loads(res_same.stdout)
            self.assertEqual(same_report["violations"], [])
            self.assertEqual(same_report["advisories"], [])

            # Pure rename of over-limit legacy file preserves pre-rename advisory baseline
            _git(repo, "mv", "lib/legacy_fat.dart", "lib/legacy_fat_renamed.dart")
            res_rename_same = _run_guard_cli(
                "arch", "--repo", str(repo), "--base", "main", *thresholds, "--json"
            )
            self.assertEqual(
                res_rename_same.returncode, 0, res_rename_same.stdout + res_rename_same.stderr
            )
            rename_same_report = json.loads(res_rename_same.stdout)
            self.assertEqual(rename_same_report["violations"], [])
            self.assertEqual(rename_same_report["advisories"], [])
            _git(repo, "mv", "lib/legacy_fat_renamed.dart", "lib/legacy_fat.dart")

            worse_src = (
                "import 'dep_0.dart';\n"
                "import 'dep_1.dart';\n"
                "import 'dep_2.dart';\n"
                "import 'dep_3.dart';\n"
                "import 'dep_4.dart';\n"
                "class LegacyFat {\n"
                "  static const int kConst = 0;\n"
                "  final int immutable = 1;\n"
                "  int f1 = 0;\n"
                "  int f2 = 0;\n"
                "  int f3 = 0;\n"
                "  int f4 = 0;\n"
                "  int f5 = 0;\n"
                "  int tangled(int a, int b, int c, int d, int e) {\n"
                "    if (a > 0) {\n"
                "      for (var i = 0; i < b; i++) {\n"
                "        if (c > 0 && d > 0) {\n"
                "          if (e > 0) {\n"
                "            return i;\n"
                "          }\n"
                "        }\n"
                "      }\n"
                "    }\n"
                "    return 0;\n"
                "  }\n"
                "}\n"
            )
            _write(repo, "lib/legacy_fat.dart", worse_src)
            res_worse = _run_guard_cli(
                "arch", "--repo", str(repo), "--base", "main", *thresholds, "--json"
            )
            # Structural health metrics are advisory telemetry only: never fail CI (exit 0)
            self.assertEqual(res_worse.returncode, 0, res_worse.stdout + res_worse.stderr)
            report = json.loads(res_worse.stdout)
            self.assertTrue(report["ok"])
            self.assertEqual(report["violations"], [])
            rules = {a["rule"] for a in report["advisories"]}
            self.assertEqual(
                rules,
                {
                    "internal-fanout",
                    "class-mutable-fields",
                    "cognitive-complexity",
                    "function-params",
                },
                report,
            )


class TestArchReadmeRegistration(unittest.TestCase):
    def test_advises_registration_for_any_new_prod_file_when_readme_exists_without_blocking(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            _write(repo, "pubspec.yaml", "name: readme_demo\n")
            _write(repo, "lib/state/README.md", "# State\n- `existing.dart`\n")
            _write(repo, "lib/state/existing.dart", "class Existing {}\n")
            _commit_all(repo, "base with directory README")
            _git(repo, "checkout", "-b", "feat/new-files")

            _write(repo, "lib/other/unlisted_ok.dart", "class Ok {}\n")
            _write(repo, "lib/state/auto.g.dart", "class AutoGen {}\n")
            _write(repo, "lib/state/existing_test.dart", "void main() {}\n")
            res_ok = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res_ok.returncode, 0, res_ok.stdout + res_ok.stderr)
            self.assertEqual(json.loads(res_ok.stdout)["advisories"], [])

            _write(repo, "lib/state/brand_new.dart", "class BrandNew {}\n")
            _write(repo, "lib/state/helper_script.py", "X = 1\n")
            res_adv = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            # README registration is advisory telemetry only: exit 0 with clear review hints
            self.assertEqual(res_adv.returncode, 0, res_adv.stdout + res_adv.stderr)
            report = json.loads(res_adv.stdout)
            self.assertTrue(report["ok"])
            self.assertEqual(report["violations"], [])
            flagged = {
                a["path"]
                for a in report["advisories"]
                if a["rule"] == "readme-registration"
            }
            self.assertEqual(flagged, {"lib/state/brand_new.dart", "lib/state/helper_script.py"})

            _write(
                repo,
                "lib/state/README.md",
                "# State\n- `existing.dart`\n- `brand_new.dart`\n- `helper_script.py`\n",
            )
            res_fixed = _run_guard_cli("arch", "--repo", str(repo), "--base", "main", "--json")
            self.assertEqual(res_fixed.returncode, 0, res_fixed.stdout + res_fixed.stderr)
            self.assertEqual(json.loads(res_fixed.stdout)["advisories"], [])


class TestArchGitHubReporting(unittest.TestCase):
    def test_github_annotations_escaping_and_ten_notice_truncation(self) -> None:
        blocking = [
            guard.ArchViolation(
                rule="no-new-dart-part",
                path="lib/a:b,c%1.dart",
                line=12,
                message="line1\nline2 100%\r\ndone",
            )
        ]
        advisories = [
            guard.ArchViolation(
                rule="cognitive-complexity",
                path=f"lib/f_{i}.dart",
                line=i + 1,
                message=f"complexity {30 + i} (50% over)",
            )
            for i in range(12)
        ]
        anns = guard.format_github_annotations(blocking, advisories)
        error_anns = [line for line in anns if line.startswith("::error ")]
        notice_anns = [line for line in anns if line.startswith("::notice ")]
        self.assertEqual(len(error_anns), 1)
        self.assertIn("file=lib/a%3Ab%2Cc%251.dart,line=12", error_anns[0])
        self.assertIn("line1%0Aline2 100%25%0D%0Adone", error_anns[0])

        # GitHub Actions caps per-step notices at 10: 9 details + 1 summary notice
        self.assertEqual(len(notice_anns), 10)
        self.assertIn("Showing 9 of 12 notices (3 more omitted", notice_anns[-1])

    def test_cli_github_annotations_and_markdown_out_zero_and_nonzero_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            md_path = Path(tmp) / "out" / "report.md"
            repo.mkdir()
            _init_git_repo(repo)
            _write(repo, "pubspec.yaml", "name: gh_report_demo\n")
            _write(repo, "lib/README.md", "# Lib\n- `base.dart`\n")
            _write(repo, "lib/base.dart", "class Base {}\n")
            _commit_all(repo, "base")
            _git(repo, "checkout", "-b", "feat/report")

            # Clean state: 0 blocking, 0 advisories -> exit 0, no annotations, All Clear markdown
            res_clean = _run_guard_cli(
                "arch",
                "--repo", str(repo),
                "--base", "main",
                "--github-annotations",
                "--markdown-out", str(md_path),
            )
            self.assertEqual(res_clean.returncode, 0, res_clean.stdout + res_clean.stderr)
            self.assertNotIn("::error ", res_clean.stdout)
            self.assertNotIn("::notice ", res_clean.stdout)
            clean_md = md_path.read_text(encoding="utf-8")
            self.assertIn("<!-- polyglot-guard-advisory -->", clean_md)
            self.assertIn("<!-- polyglot-guard-meta blocking=0 advisories=0 -->", clean_md)
            self.assertIn("All Advisories Cleared", clean_md)
            self.assertNotIn("<details>", clean_md)

            # Advisory-only state (unlisted new file): exit 0, ::notice emitted, collapsible <details> table
            _write(repo, "lib/unlisted.dart", "class Unlisted {}\n")
            res_adv = _run_guard_cli(
                "arch",
                "--repo", str(repo),
                "--base", "main",
                "--github-annotations",
                "--markdown-out", str(md_path),
            )
            self.assertEqual(res_adv.returncode, 0, res_adv.stdout + res_adv.stderr)
            self.assertIn("::notice file=lib/unlisted.dart", res_adv.stdout)
            self.assertNotIn("::error ", res_adv.stdout)
            adv_md = md_path.read_text(encoding="utf-8")
            self.assertIn("<!-- polyglot-guard-advisory -->", adv_md)
            self.assertIn("<!-- polyglot-guard-meta blocking=0 advisories=1 -->", adv_md)
            self.assertIn("<details>", adv_md)
            self.assertIn("lib/unlisted.dart", adv_md)
            self.assertIn("readme-registration", adv_md)

            # Blocking state (handwritten part): exit 1, ::error + ::notice emitted, both sections in markdown
            _write(repo, "lib/unlisted.dart", "part 'split.dart';\nclass Unlisted {}\n")
            res_blk = _run_guard_cli(
                "arch",
                "--repo", str(repo),
                "--base", "main",
                "--github-annotations",
                "--markdown-out", str(md_path),
            )
            self.assertEqual(res_blk.returncode, 1)
            self.assertIn("::error file=lib/unlisted.dart,line=1", res_blk.stdout)
            self.assertIn("::notice file=lib/unlisted.dart", res_blk.stdout)
            blk_md = md_path.read_text(encoding="utf-8")
            self.assertIn("<!-- polyglot-guard-meta blocking=1 advisories=1 -->", blk_md)
            self.assertIn("Blocking Gates (1)", blk_md)
            self.assertIn("<details>", blk_md)


class TestStressHarness(unittest.TestCase):
    def test_seed_injection_for_dart_flutter_go_and_vitest(self) -> None:
        self.assertEqual(
            guard.inject_seed_into_command(["dart", "test", "test/a_test.dart"], 77),
            ["dart", "test", "--test-randomize-ordering-seed=77", "test/a_test.dart"],
        )
        self.assertEqual(
            guard.inject_seed_into_command(["flutter", "test", "test/a_test.dart"], 88),
            ["flutter", "test", "--test-randomize-ordering-seed=88", "test/a_test.dart"],
        )
        self.assertEqual(
            guard.inject_seed_into_command(["go", "test", "./..."], 99),
            ["go", "test", "-race", "-shuffle=99", "./..."],
        )
        self.assertEqual(
            guard.inject_seed_into_command(["npx", "vitest", "run", "src/a.test.ts"], 123),
            ["npx", "vitest", "run", "--sequence.shuffle", "--sequence.seed=123", "src/a.test.ts"],
        )
        already = ["dart", "test", "--test-randomize-ordering-seed=5", "test/a_test.dart"]
        self.assertEqual(guard.inject_seed_into_command(already, 99), already)

    def test_auto_discovers_only_runnable_changed_tests_across_languages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            _write(repo, "mobile/pubspec.yaml", "name: m\ndependencies:\n  flutter:\n    sdk: flutter\n")
            _write(repo, "srv/go.mod", "module example.com/srv\n")
            _write(repo, "web/package.json", '{"devDependencies":{"vitest":"^3.0.0"}}\n')
            _commit_all(repo, "base")
            _git(repo, "checkout", "-b", "feat/tests")

            _write(repo, "mobile/test/sample_test.dart", "void main() {}\n")
            _write(repo, "srv/pkg/foo_test.go", "package pkg\n")
            _write(repo, "web/src/app.test.ts", "export {};\n")
            # Non-runnable test helpers in __tests__/ and tests/ must NOT be passed to runners
            _write(repo, "web/src/__tests__/setup.ts", "export const setup = true;\n")
            _write(repo, "tests/helpers.py", "HELPER = 1\n")
            _write(repo, "tests/test_ok.py", "import unittest\n")

            targets = guard.discover_changed_test_targets(repo, "main")
            by_label = {t.label: t for t in targets}
            self.assertEqual(by_label["flutter:mobile"].cmd, ["flutter", "test", "test/sample_test.dart"])
            self.assertEqual(by_label["go:srv"].cmd, ["go", "test", "-race", "-count=1", "./pkg"])
            self.assertEqual(by_label["vitest:web"].cmd, ["npx", "vitest", "run", "src/app.test.ts"])
            py_target = next(t for t in targets if t.label.startswith("python:"))
            self.assertEqual(py_target.cmd[-1], "tests/test_ok.py")
            self.assertNotIn("tests/helpers.py", py_target.cmd)

    def test_stress_pins_cpu_affinity_runs_n_times_and_cleans_jitter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            log_file = work / "runs.jsonl"
            probe_script = work / "probe.py"
            probe_script.write_text(
                (
                    "import ctypes, json, os, sys\n"
                    "aff_count = None\n"
                    "if hasattr(os, 'sched_getaffinity'):\n"
                    "    aff_count = len(os.sched_getaffinity(0))\n"
                    "elif sys.platform == 'win32':\n"
                    "    k = ctypes.WinDLL('kernel32', use_last_error=True)\n"
                    "    k.GetCurrentProcess.restype = ctypes.c_void_p\n"
                    "    k.GetProcessAffinityMask.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]\n"
                    "    k.GetProcessAffinityMask.restype = ctypes.c_int\n"
                    "    pm, sm = ctypes.c_size_t(0), ctypes.c_size_t(0)\n"
                    "    if k.GetProcessAffinityMask(k.GetCurrentProcess(), ctypes.byref(pm), ctypes.byref(sm)):\n"
                    "        aff_count = bin(pm.value).count('1')\n"
                    "rec = {\n"
                    "    'run': int(os.environ['POLYGLOT_GUARD_RUN']),\n"
                    "    'seed': int(os.environ['POLYGLOT_GUARD_SEED']),\n"
                    "    'aff_count': aff_count,\n"
                    "}\n"
                    f"with open({str(log_file)!r}, 'a', encoding='utf-8') as fh:\n"
                    "    fh.write(json.dumps(rec) + '\\n')\n"
                ),
                encoding="utf-8",
            )

            before_jitter_dirs = {
                p.name for p in Path(tempfile.gettempdir()).glob("polyglot_guard_jitter_*")
            }

            res = _run_guard_cli(
                "stress",
                "--repo", str(work),
                "--runs", "3",
                "--cpus", "1",
                "--seed", "4200",
                "--jitter",
                "--",
                sys.executable,
                str(probe_script),
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

            records = [
                json.loads(line)
                for line in log_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(records), 3)
            self.assertEqual([r["run"] for r in records], [1, 2, 3])
            self.assertEqual([r["seed"] for r in records], [4200, 4201, 4202])

            if sys.platform == "win32" or hasattr(os, "sched_getaffinity"):
                for r in records:
                    self.assertEqual(r["aff_count"], 1, f"Expected CPU affinity=1, got {r}")

            after_jitter_dirs = {
                p.name for p in Path(tempfile.gettempdir()).glob("polyglot_guard_jitter_*")
            }
            self.assertEqual(after_jitter_dirs - before_jitter_dirs, set())

    def test_stress_fail_fast_reports_run_seed_repo_and_repro_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            counter_file = work / "count.txt"
            flaky_script = work / "fail_on_two.py"
            flaky_script.write_text(
                (
                    "import os, sys\n"
                    "run = int(os.environ.get('POLYGLOT_GUARD_RUN', '0'))\n"
                    f"with open({str(counter_file)!r}, 'a', encoding='utf-8') as fh:\n"
                    "    fh.write(f'{run}\\n')\n"
                    "sys.exit(7 if run == 2 else 0)\n"
                ),
                encoding="utf-8",
            )

            res = _run_guard_cli(
                "stress",
                "--repo", str(work),
                "--runs", "5",
                "--cpus", "1",
                "--seed", "9000",
                "--",
                sys.executable,
                str(flaky_script),
            )
            self.assertEqual(res.returncode, 7)
            executed = counter_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(executed, ["1", "2"])
            self.assertIn("FAILED on run 2/5", res.stderr)
            self.assertIn("seed=9001", res.stderr)
            self.assertIn("Reproduce", res.stderr)
            self.assertIn("--repo", res.stderr)
            self.assertIn("--seed 9001", res.stderr)

    def test_stress_plan_json_with_changed_tests_distinct_seeds_and_empty_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            _write(repo, "pubspec.yaml", "name: demo_mobile\ndependencies:\n  flutter:\n    sdk: flutter\n")
            _write(repo, "lib/app.dart", "class App {}\n")
            _commit_all(repo, "base")
            _git(repo, "checkout", "-b", "feat/stress-plan")

            # Clean branch (no changed test files): has_targets=false, rounds=[]
            res_empty = _run_guard_cli(
                "stress", "--repo", str(repo), "--base", "main", "--runs", "5", "--plan-json"
            )
            self.assertEqual(res_empty.returncode, 0, res_empty.stdout + res_empty.stderr)
            empty_plan = json.loads(res_empty.stdout)
            self.assertFalse(empty_plan["has_targets"])
            self.assertEqual(empty_plan["runs"], 5)
            self.assertEqual(empty_plan["targets"], [])
            self.assertEqual(empty_plan["rounds"], [])

            # With --fail-on-empty, empty plan returns exit 1
            res_empty_fail = _run_guard_cli(
                "stress",
                "--repo", str(repo),
                "--base", "main",
                "--runs", "5",
                "--plan-json",
                "--fail-on-empty",
            )
            self.assertEqual(res_empty_fail.returncode, 1)

            # Custom command overrides empty git diff
            res_custom = _run_guard_cli(
                "stress",
                "--repo", str(repo),
                "--base", "main",
                "--runs", "3",
                "--seed", "700",
                "--plan-json",
                "--",
                "echo",
                "ok",
            )
            self.assertEqual(res_custom.returncode, 0, res_custom.stdout + res_custom.stderr)
            custom_plan = json.loads(res_custom.stdout)
            self.assertTrue(custom_plan["has_targets"])
            self.assertEqual(custom_plan["targets"][0]["cmd"], ["echo", "ok"])
            self.assertEqual(
                custom_plan["rounds"],
                [
                    {"round": 1, "total": 3, "seed": 700, "label": "1/3"},
                    {"round": 2, "total": 3, "seed": 701, "label": "2/3"},
                    {"round": 3, "total": 3, "seed": 702, "label": "3/3"},
                ],
            )

            # Changed Dart test file: 5 distinct randomized seeds emitted
            _write(repo, "test/sample_test.dart", "void main() {}\n")
            res_active = _run_guard_cli(
                "stress", "--repo", str(repo), "--base", "main", "--runs", "5", "--plan-json"
            )
            self.assertEqual(res_active.returncode, 0, res_active.stdout + res_active.stderr)
            active_plan = json.loads(res_active.stdout)
            self.assertTrue(active_plan["has_targets"])
            self.assertEqual(len(active_plan["targets"]), 1)
            self.assertEqual(
                active_plan["targets"][0]["cmd"], ["flutter", "test", "test/sample_test.dart"]
            )
            self.assertEqual(len(active_plan["rounds"]), 5)
            self.assertEqual(
                [r["label"] for r in active_plan["rounds"]], ["1/5", "2/5", "3/5", "4/5", "5/5"]
            )
            seeds = [r["seed"] for r in active_plan["rounds"]]
            self.assertEqual(len(set(seeds)), 5)
            self.assertTrue(all(isinstance(s, int) and s >= 1 for s in seeds))

    def test_stress_fails_closed_when_base_ref_is_unresolvable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            _write(repo, "lib/a.dart", "class A {}\n")
            _commit_all(repo, "init")

            for extra in ([], ["--plan-json"]):
                res = _run_guard_cli(
                    "stress", "--repo", str(repo), "--base", "nonexistent-ref-xyz", *extra
                )
                self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
                self.assertIn("unable to resolve base ref", res.stderr)


if __name__ == "__main__":
    unittest.main()
