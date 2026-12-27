import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from panemog.cli import _inspect_active_tab, main
from panemog.layout import (
    balanced_row_counts,
    generate_balance_layout_kdl,
    parse_terminal_command,
)
from panemog.zellij import tiled_terminal_panes


class BalanceLayoutTests(unittest.TestCase):
    def test_auto_row_counts(self) -> None:
        expected = {
            1: [1],
            2: [2],
            3: [3],
            4: [2, 2],
            5: [2, 3],
            6: [3, 3],
            7: [3, 4],
            8: [4, 4],
            9: [3, 3, 3],
            10: [3, 3, 4],
            12: [4, 4, 4],
        }
        for n, rows in expected.items():
            with self.subTest(n=n):
                self.assertEqual(balanced_row_counts(n), rows)

    def test_explicit_rows_and_cols(self) -> None:
        self.assertEqual(balanced_row_counts(5, rows=1), [5])
        self.assertEqual(balanced_row_counts(5, rows=2), [2, 3])
        self.assertEqual(balanced_row_counts(5, rows=3), [1, 2, 2])
        self.assertEqual(balanced_row_counts(3, rows=10), [1, 1, 1])
        self.assertEqual(balanced_row_counts(5, cols=1), [1, 1, 1, 1, 1])
        self.assertEqual(balanced_row_counts(5, cols=3), [2, 3])
        self.assertEqual(balanced_row_counts(6, cols=2), [2, 2, 2])

    def test_invalid_inputs(self) -> None:
        with self.assertRaises(ValueError):
            balanced_row_counts(0)
        with self.assertRaises(ValueError):
            balanced_row_counts(5, rows=2, cols=3)
        with self.assertRaises(ValueError):
            balanced_row_counts(5, rows=0)
        with self.assertRaises(ValueError):
            balanced_row_counts(5, cols=0)

    def test_parse_terminal_command(self) -> None:
        self.assertIsNone(parse_terminal_command(None))
        self.assertIsNone(parse_terminal_command("   "))
        self.assertEqual(
            parse_terminal_command(
                "/usr/local/bin/panemog _pane --agent agy --slot 1 --cwd /tmp/My Project --frame-style full"
            ),
            (
                "/usr/local/bin/panemog",
                [
                    "_pane",
                    "--agent",
                    "agy",
                    "--slot",
                    "1",
                    "--cwd",
                    "/tmp/My Project",
                    "--frame-style",
                    "full",
                ],
            ),
        )
        self.assertEqual(
            parse_terminal_command(
                "/Users/x/.local/bin/mog _pane --agent agy --slot 7 --cwd /Users/x --resume abc-123 --title xdm automation ⑂"
            ),
            (
                "/Users/x/.local/bin/mog",
                [
                    "_pane",
                    "--agent",
                    "agy",
                    "--slot",
                    "7",
                    "--cwd",
                    "/Users/x",
                    "--resume",
                    "abc-123",
                    "--title",
                    "xdm automation ⑂",
                ],
            ),
        )
        self.assertEqual(
            parse_terminal_command(
                '/Users/x/.local/bin/mog _pane --agent claude --slot 3 --cwd /tmp/My Project --no-agent-context --attach def-456 --title fix "user\'s" bug ⑂ --config /tmp/my cfg/config.toml'
            ),
            (
                "/Users/x/.local/bin/mog",
                [
                    "_pane",
                    "--agent",
                    "claude",
                    "--slot",
                    "3",
                    "--cwd",
                    "/tmp/My Project",
                    "--no-agent-context",
                    "--attach",
                    "def-456",
                    "--title",
                    'fix "user\'s" bug ⑂',
                    "--config",
                    "/tmp/my cfg/config.toml",
                ],
            ),
        )
        self.assertEqual(
            parse_terminal_command(
                "/usr/local/bin/mog _pane --agent agy --slot 2 --cwd /tmp/app --title  --config /tmp/c.toml"
            ),
            (
                "/usr/local/bin/mog",
                [
                    "_pane",
                    "--agent",
                    "agy",
                    "--slot",
                    "2",
                    "--cwd",
                    "/tmp/app",
                    "--title",
                    "",
                    "--config",
                    "/tmp/c.toml",
                ],
            ),
        )

    def test_generate_kdl_five_panes_with_mixed_commands(self) -> None:
        kdl = generate_balance_layout_kdl(
            [2, 3],
            pane_commands=[
                ("/usr/bin/mog", ["_pane", "--slot", "1"]),
                None,
                ("/usr/bin/mog", ["_pane", "--slot", "2"]),
                ("/bin/zsh", []),
                None,
            ],
        )
        self.assertEqual(
            kdl,
            'layout {\n'
            '    pane split_direction="horizontal" {\n'
            '        pane split_direction="vertical" {\n'
            '            pane command="/usr/bin/mog" {\n'
            '                args "_pane" "--slot" "1"\n'
            '            }\n'
            '            pane\n'
            '        }\n'
            '        pane split_direction="vertical" {\n'
            '            pane command="/usr/bin/mog" {\n'
            '                args "_pane" "--slot" "2"\n'
            '            }\n'
            '            pane command="/bin/zsh"\n'
            '            pane\n'
            '        }\n'
            '    }\n'
            '}\n',
        )

    def test_generate_kdl_single_row_and_bars(self) -> None:
        kdl = generate_balance_layout_kdl(
            [3],
            top_bars=[("tab-bar", 1)],
            bottom_bars=[("status-bar", 1)],
        )
        self.assertIn('plugin location="tab-bar"', kdl)
        self.assertIn('plugin location="status-bar"', kdl)
        self.assertNotIn('split_direction="horizontal"', kdl)
        self.assertEqual(kdl.count('split_direction="vertical"'), 1)
        self.assertEqual(kdl.count("        pane\n"), 3)

    def test_generate_kdl_single_pane_and_stacked_rows(self) -> None:
        self.assertEqual(generate_balance_layout_kdl([1]), "layout {\n    pane\n}\n")
        stacked = generate_balance_layout_kdl([1, 1, 1])
        self.assertIn('split_direction="horizontal"', stacked)
        self.assertNotIn('split_direction="vertical"', stacked)
        self.assertEqual(stacked.count("        pane\n"), 3)


class BalanceCliTests(unittest.TestCase):
    SAMPLE_PANES = [
        {
            "id": 0,
            "is_plugin": True,
            "is_floating": False,
            "is_suppressed": True,
            "is_selectable": True,
            "plugin_url": "zellij:link",
            "pane_x": 0,
            "pane_y": 10,
            "pane_rows": 20,
            "tab_id": 0,
        },
        {
            "id": 1,
            "is_plugin": True,
            "is_floating": False,
            "is_suppressed": False,
            "is_selectable": False,
            "plugin_url": "compact-bar",
            "pane_x": 0,
            "pane_y": 82,
            "pane_rows": 1,
            "tab_id": 0,
        },
        {
            "id": 2,
            "is_plugin": False,
            "is_floating": False,
            "is_suppressed": False,
            "is_focused": False,
            "is_selectable": True,
            "plugin_url": None,
            "terminal_command": "/usr/local/bin/mog _pane --agent claude --slot 2",
            "pane_x": 100,
            "pane_y": 40,
            "pane_rows": 40,
            "tab_id": 0,
        },
        {
            "id": 0,
            "is_plugin": False,
            "is_floating": False,
            "is_suppressed": False,
            "is_focused": True,
            "is_selectable": True,
            "plugin_url": None,
            "terminal_command": "/usr/local/bin/mog _pane --agent agy --slot 1",
            "pane_x": 0,
            "pane_y": 0,
            "pane_rows": 40,
            "tab_id": 0,
        },
        {
            "id": 1,
            "is_plugin": False,
            "is_floating": False,
            "is_suppressed": False,
            "is_focused": False,
            "is_selectable": True,
            "plugin_url": None,
            "terminal_command": None,
            "pane_x": 100,
            "pane_y": 0,
            "pane_rows": 40,
            "tab_id": 0,
        },
        {
            "id": 3,
            "is_plugin": False,
            "is_floating": False,
            "is_suppressed": False,
            "is_focused": False,
            "is_selectable": True,
            "plugin_url": None,
            "terminal_command": None,
            "pane_x": 0,
            "pane_y": 40,
            "pane_rows": 40,
            "tab_id": 0,
        },
        {
            "id": 4,
            "is_plugin": False,
            "is_floating": False,
            "is_suppressed": False,
            "is_focused": False,
            "is_selectable": True,
            "plugin_url": None,
            "terminal_command": "/usr/local/bin/mog _pane --agent agy --slot 5",
            "pane_x": 160,
            "pane_y": 40,
            "pane_rows": 40,
            "tab_id": 0,
        },
        {
            "id": 6,
            "is_plugin": False,
            "is_floating": True,
            "is_suppressed": False,
            "is_selectable": True,
            "plugin_url": None,
            "pane_x": 40,
            "pane_y": 10,
            "pane_rows": 30,
            "tab_id": 0,
        },
        {
            "id": 7,
            "is_plugin": False,
            "is_floating": False,
            "is_suppressed": False,
            "is_selectable": True,
            "plugin_url": None,
            "pane_x": 0,
            "pane_y": 0,
            "pane_rows": 40,
            "tab_id": 1,
        },
    ]

    def test_inspect_active_tab_sorts_and_filters(self) -> None:
        with (
            patch("panemog.cli.current_tab_info", return_value={"tab_id": 0, "position": 0}),
            patch("panemog.cli.list_panes", return_value=self.SAMPLE_PANES),
        ):
            terminals, count, top_bars, bottom_bars, tab_id = _inspect_active_tab("panemog")
        self.assertEqual(count, 5)
        self.assertEqual(tab_id, 0)
        self.assertEqual([p["id"] for p in terminals], [0, 1, 3, 2, 4])
        self.assertEqual(top_bars, [])
        self.assertEqual(bottom_bars, [("compact-bar", 1)])

    def test_cmd_balance_applies_2_plus_3_grid_matching_commands_and_focus(self) -> None:
        buf = io.StringIO()
        with (
            patch("panemog.cli.check_zellij", return_value=("/usr/bin/zellij", "zellij 0.45.1")),
            patch("panemog.cli.current_tab_info", return_value={"tab_id": 0, "position": 0}),
            patch("panemog.cli.list_panes", return_value=self.SAMPLE_PANES),
            patch("panemog.cli.override_layout", return_value=(True, "")) as mock_override,
            patch("panemog.cli.close_pane") as mock_close,
            patch("panemog.cli.focus_pane_id") as mock_focus,
            redirect_stdout(buf),
        ):
            rc = main(["-s", "panemog", "balance"])

        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "Balanced 5 panes -> 2 + 3")
        mock_override.assert_called_once()
        args, kwargs = mock_override.call_args
        self.assertEqual(args[0], "panemog")
        self.assertIn('pane command="/usr/local/bin/mog"', args[1])
        self.assertIn('args "_pane" "--agent" "agy" "--slot" "1"', args[1])
        self.assertIn('plugin location="compact-bar"', args[1])
        self.assertTrue(kwargs["apply_only_to_active_tab"])
        self.assertTrue(kwargs["retain_existing_terminal_panes"])
        self.assertFalse(kwargs["retain_existing_plugin_panes"])
        mock_close.assert_not_called()
        mock_focus.assert_called_once_with("panemog", "terminal_0")

    def test_cmd_balance_cleans_up_stray_panes(self) -> None:
        buf = io.StringIO()
        after_with_stray = list(self.SAMPLE_PANES) + [
            {
                "id": 99,
                "is_plugin": False,
                "is_floating": False,
                "is_suppressed": False,
                "is_selectable": True,
                "tab_id": 0,
            }
        ]
        with (
            patch("panemog.cli.check_zellij", return_value=("/usr/bin/zellij", "zellij 0.45.1")),
            patch("panemog.cli.current_tab_info", return_value={"tab_id": 0, "position": 0}),
            patch("panemog.cli.list_panes", side_effect=[self.SAMPLE_PANES, after_with_stray]),
            patch("panemog.cli.override_layout", return_value=(True, "")),
            patch("panemog.cli.close_pane") as mock_close,
            patch("panemog.cli.focus_pane_id"),
            redirect_stdout(buf),
        ):
            rc = main(["balance", "-s", "panemog"])

        self.assertEqual(rc, 0)
        mock_close.assert_called_once_with("panemog", "terminal_99")

    def test_cmd_balance_retries_with_another_start_folder_after_a_duplicate(self) -> None:
        pane = {
            "id": 1, "is_plugin": False, "is_floating": False, "is_suppressed": False, "tab_id": 0,
            "terminal_command": "/bin/mog _pane --agent agy --slot 1 --cwd /w", "pane_cwd": "/elsewhere",
        }
        with (
            patch("panemog.cli.check_zellij", return_value=("/usr/bin/zellij", "zellij 0.46.1")),
            patch("panemog.cli.current_tab_info", return_value={"tab_id": 0, "position": 0}),
            patch("panemog.cli.list_panes", side_effect=[[pane], [pane, {**pane, "id": 9}], [pane]]),
            patch("panemog.cli.override_layout", return_value=(True, "")) as mock_override,
            patch("panemog.cli.close_pane") as mock_close,
            patch("panemog.cli.focus_pane_id"),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["balance", "-s", "g"]), 0)
        first, second = (c.args[1] for c in mock_override.call_args_list)
        self.assertIn('    cwd "/w"', first)
        self.assertNotIn('    cwd "', second)
        mock_close.assert_called_once_with("g", "terminal_9")

    def test_stacked_panes_count_but_a_pane_behind_an_in_place_one_does_not(self) -> None:
        def pane(pid: int, y: int, hidden: bool = False) -> dict:
            return {"id": pid, "pane_x": 0, "pane_y": y, "pane_columns": 80, "pane_rows": 20, "is_suppressed": hidden}

        panes = [pane(1, 0, True), pane(2, 0, True), pane(3, 0), pane(4, 20, True), pane(5, 20)]
        dump = (
            'layout {\n    tab name="Tab #1" {\n        pane {\n'
            '            pane size="75%" stacked=true stack_orientation="vertical" {\n'
            '                pane\n                pane command="mog" {\n                    args "_pane"\n'
            '                }\n                pane expanded=true\n            }\n            pane\n'
            '        }\n    }\n    swap_tiled_layout name="x" {\n        tab {\n'
            '            pane stacked=true {\n                pane\n                pane\n            }\n'
        )
        with (
            patch("panemog.zellij._base_cmd", return_value=["zellij"]),
            patch("panemog.zellij.subprocess.run") as run,
        ):
            run.return_value.returncode = 0
            run.return_value.stdout = dump
            got = [p["id"] for p in tiled_terminal_panes("g", panes)]
        self.assertEqual(got, [1, 2, 3, 5])

    def test_cmd_balance_dry_run_and_cols_flag(self) -> None:
        buf = io.StringIO()
        with (
            patch("panemog.cli.check_zellij", return_value=("/usr/bin/zellij", "zellij 0.45.1")),
            patch("panemog.cli.current_tab_info", return_value={"tab_id": 0, "position": 0}),
            patch("panemog.cli.list_panes", return_value=self.SAMPLE_PANES),
            patch("panemog.cli.override_layout") as mock_override,
            redirect_stdout(buf),
        ):
            rc = main(["balance", "-s", "panemog", "--cols", "1", "--dry-run"])

        self.assertEqual(rc, 0)
        mock_override.assert_not_called()
        self.assertIn('split_direction="horizontal"', buf.getvalue())
        self.assertNotIn('split_direction="vertical"', buf.getvalue())

    def test_cmd_balance_preserves_multiword_fork_title_in_kdl(self) -> None:
        panes_with_fork = list(self.SAMPLE_PANES) + [
            {
                "id": 8,
                "is_plugin": False,
                "is_floating": False,
                "is_suppressed": False,
                "is_focused": False,
                "is_selectable": True,
                "plugin_url": None,
                "terminal_command": (
                    "/usr/local/bin/mog _pane --agent agy --slot 7 --cwd /Users/simsies "
                    "--resume a8dad6bd --title xdm automation ⑂"
                ),
                "pane_x": 160,
                "pane_y": 60,
                "pane_rows": 20,
                "tab_id": 0,
            }
        ]
        buf = io.StringIO()
        with (
            patch("panemog.cli.check_zellij", return_value=("/usr/bin/zellij", "zellij 0.46.1")),
            patch("panemog.cli.current_tab_info", return_value={"tab_id": 0, "position": 0}),
            patch("panemog.cli.list_panes", return_value=panes_with_fork),
            patch("panemog.cli.override_layout", return_value=(True, "")) as mock_override,
            patch("panemog.cli.close_pane") as mock_close,
            patch("panemog.cli.focus_pane_id"),
            redirect_stdout(buf),
        ):
            rc = main(["balance", "-s", "panemog"])

        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "Balanced 6 panes -> 3 + 3")
        kdl = mock_override.call_args.args[1]
        self.assertIn(
            'args "_pane" "--agent" "agy" "--slot" "7" "--cwd" "/Users/simsies" '
            '"--resume" "a8dad6bd" "--title" "xdm automation ⑂"',
            kdl,
        )
        mock_close.assert_not_called()

    def test_cmd_balance_no_panes_returns_error(self) -> None:
        err = io.StringIO()
        with (
            patch("panemog.cli.check_zellij", return_value=("/usr/bin/zellij", "zellij 0.45.1")),
            patch("panemog.cli.current_tab_info", return_value={"tab_id": 0, "position": 0}),
            patch("panemog.cli.list_panes", return_value=[]),
            redirect_stderr(err),
        ):
            rc = main(["balance", "-s", "empty"])

        self.assertEqual(rc, 1)
        self.assertIn("No tiled panes found", err.getvalue())


if __name__ == "__main__":
    unittest.main()
