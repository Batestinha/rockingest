from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ENTRYPOINT = Path(__file__).parents[3] / "ops" / "web_capture" / "storage_entrypoint.py"
SPEC = importlib.util.spec_from_file_location("rockingest_web_capture_storage_entrypoint", ENTRYPOINT)
assert SPEC is not None and SPEC.loader is not None
storage_entrypoint = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(storage_entrypoint)


class StorageEntrypointIdentityTests(unittest.TestCase):
    def test_already_matching_non_root_identity_needs_no_privileged_syscall(self) -> None:
        owner = SimpleNamespace(st_uid=62005, st_gid=62005)
        with (
            patch.object(storage_entrypoint.os, "geteuid", return_value=62005),
            patch.object(storage_entrypoint.os, "getegid", return_value=62005),
            patch.object(storage_entrypoint.os, "getgroups", return_value=[]),
            patch.object(storage_entrypoint.os, "setgroups") as setgroups,
            patch.object(storage_entrypoint.os, "setgid") as setgid,
            patch.object(storage_entrypoint.os, "setuid") as setuid,
        ):
            storage_entrypoint.adopt_storage_owner(owner)

        setgroups.assert_not_called()
        setgid.assert_not_called()
        setuid.assert_not_called()

    def test_mismatched_non_root_identity_fails_closed(self) -> None:
        owner = SimpleNamespace(st_uid=62005, st_gid=62005)
        with (
            patch.object(storage_entrypoint.os, "geteuid", return_value=62010),
            patch.object(storage_entrypoint.os, "getegid", return_value=62010),
            self.assertRaisesRegex(SystemExit, "78"),
        ):
            storage_entrypoint.adopt_storage_owner(owner)

    def test_root_drops_supplementary_groups_before_uid_and_gid(self) -> None:
        owner = SimpleNamespace(st_uid=62005, st_gid=62005)
        calls: list[tuple[str, object]] = []
        with (
            patch.object(storage_entrypoint.os, "geteuid", return_value=0),
            patch.object(storage_entrypoint.os, "getegid", return_value=0),
            patch.object(storage_entrypoint.os, "setgroups", side_effect=lambda value: calls.append(("groups", value))),
            patch.object(storage_entrypoint.os, "setgid", side_effect=lambda value: calls.append(("gid", value))),
            patch.object(storage_entrypoint.os, "setuid", side_effect=lambda value: calls.append(("uid", value))),
        ):
            storage_entrypoint.adopt_storage_owner(owner)

        self.assertEqual(calls, [("groups", []), ("gid", 62005), ("uid", 62005)])


if __name__ == "__main__":
    unittest.main()
