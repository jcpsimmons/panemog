import unittest

from panemog.cli_parser import build_parser


class LaunchFlagTests(unittest.TestCase):
    def test_top_level_flags_survive_explicit_launch(self) -> None:
        args = build_parser().parse_args(
            ["--agents", "claude:2", "--slot-cwd", "/a", "--fresh", "-s", "demo", "launch"]
        )
        self.assertEqual(args.agents, "claude:2")
        self.assertEqual(args.slot_cwd, ["/a"])
        self.assertTrue(args.fresh)
        self.assertEqual(args.session, "demo")

    def test_launch_flags_after_subcommand(self) -> None:
        args = build_parser().parse_args(["launch", "--agents", "codex:1", "--tint"])
        self.assertEqual(args.agents, "codex:1")
        self.assertTrue(args.tint)

    def test_bare_launch_defaults(self) -> None:
        args = build_parser().parse_args(["launch"])
        self.assertIsNone(args.agents)
        self.assertIsNone(args.slot_cwd)
        self.assertFalse(args.fresh)


if __name__ == "__main__":
    unittest.main()
