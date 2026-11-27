"""
Workspace-boundary tests for the filesystem plugins and the shared guard.

Every filesystem plugin used to enforce its sandbox with a raw STRING prefix
test::

    if not full_path.startswith(WORKSPACE_DIR):     # fails open

``os.path.abspath`` ran first, so ``..`` segments were already resolved, but the
comparison stayed textual: any sibling directory whose name merely BEGINS with
the workspace name compares as "inside". A sibling such as
``<workspace>_backup`` or ``<workspace>_cleanup_20261009`` therefore passed the
gate, and ``plugins/delete_file.py`` would have ``shutil.rmtree``'d it.

The plugins now take the root from ``config`` and guard with
``config.is_within_workspace`` (realpath + normcase + commonpath), the same
containment defense ``services/code_intelligence.py::_validate_path`` uses.

Each plugin test monkeypatches that plugin's module-level ``WORKSPACE_DIR`` and
restores it afterwards, so the temp root cannot leak into other test files.
"""
import importlib.util
import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from config import is_within_workspace

# The literal a plugin would use to hardcode the root again (see the last test).
HARDCODED_ROOT = 'WORKSPACE_DIR = r"C:\\' + 'KokertechAI"'
PLUGINS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "plugins"
)


def _prefix_sibling_workspace():
    """Return (root, sibling) temp dirs where sibling starts with root.

    The pair differs only in the characters past ``root``'s length, which is
    exactly the input a string prefix test cannot tell apart from a real
    child.
    """
    root = tempfile.mkdtemp(prefix="koker_ws_guard_")
    sibling = root + "_backup"
    os.makedirs(sibling, exist_ok=True)
    return root, sibling


class TestIsWithinWorkspaceBoundary(unittest.TestCase):
    """Direct tests of the shared containment helper in ``config.py``."""

    def setUp(self):
        self.root, self.sibling = _prefix_sibling_workspace()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.addCleanup(shutil.rmtree, self.sibling, True)

    def test_inside_path_is_allowed(self):
        target = os.path.join(self.root, "sub", "file.txt")
        self.assertTrue(is_within_workspace(target, self.root))

    def test_workspace_root_itself_is_allowed(self):
        self.assertTrue(is_within_workspace(self.root, self.root))

    def test_empty_and_missing_path_are_rejected(self):
        self.assertFalse(is_within_workspace("", self.root))
        self.assertFalse(is_within_workspace(None, self.root))

    def test_parent_traversal_is_blocked(self):
        target = os.path.join(self.root, "..", "escaped.txt")
        self.assertFalse(is_within_workspace(target, self.root))

    def test_prefix_sibling_directory_is_blocked(self):
        """REGRESSION GUARD for the containment check in ``is_within_workspace``
        (``config.py``).

        The gate this replaces was ``os.path.abspath(p).startswith(root)``: a
        string prefix comparison, which never looks at directory boundaries. A
        sibling directory named ``<root>_backup`` passes it while sitting
        completely outside the workspace, so every plugin that trusted it
        (write, delete, rename, read, list, index, extract, execute) acted
        outside the sandbox.

        Construction: the sibling is created by APPENDING ``_backup`` to the
        temp root, so the only difference between the two strings is text past
        the root's length -- the exact shape the prefix test gets wrong.

        The ``assertFalse`` fires if a refactor reverts to a prefix comparison,
        or hand-rolls the check without ``normcase``/``commonpath``: the sibling
        would compare as inside the workspace again.
        """
        self.assertFalse(is_within_workspace(os.path.join(self.sibling, "pwned.txt"), self.root))

    def test_absolute_escape_is_blocked(self):
        """REGRESSION GUARD for the absolute-path branch of
        ``is_within_workspace`` (``config.py``).

        Plugins resolve ``raw_path`` against the workspace, but a plugin may
        also be handed an absolute path directly (``plugins/execute_script.py``
        accepted one as its first lookup candidate). An absolute path outside
        the workspace must fail the containment check even though it needs no
        ``..`` to get there.

        The ``assertFalse`` fires if a refactor stops resolving the candidate
        against the workspace root before comparing, or compares textually: an
        outside absolute path would pass.

        see ``test_prefix_sibling_directory_is_blocked``.
        """
        outside = os.path.join(tempfile.gettempdir(), "koker_ws_guard_elsewhere", "x.txt")
        self.assertFalse(is_within_workspace(outside, self.root))


class _PluginSandboxTestCase(unittest.TestCase):
    """Temp workspace root plus a prefix-sibling directory just outside it."""

    def setUp(self):
        self.root, self.sibling = _prefix_sibling_workspace()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.addCleanup(shutil.rmtree, self.sibling, True)
        # "<root>/../<root>_backup/..." resolves into the sibling directory.
        self.escape_dir = "../" + os.path.basename(self.sibling)
        self.escape_file = self.escape_dir + "/pwned.txt"
        self._patched_modules = []
        self.addCleanup(self._restore_workspace_dirs)

    def _use_workspace(self, module):
        """Point one plugin's module-level WORKSPACE_DIR at the temp root."""
        self._patched_modules.append((module, module.WORKSPACE_DIR))
        module.WORKSPACE_DIR = self.root

    def _restore_workspace_dirs(self):
        for module, original in self._patched_modules:
            module.WORKSPACE_DIR = original

    def _write_sibling_file(self, name, content):
        path = os.path.join(self.sibling, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        return path


class TestPluginBoundaryEnforcement(_PluginSandboxTestCase):
    """Each filesystem plugin must refuse a target in the prefix sibling."""

    def test_write_file_refuses_prefix_sibling(self):
        """ANTI-FRAGILITY: ``plugins.write_file.execute`` gates its target with
        ``is_within_workspace`` instead of a string prefix.

        Invariant: ``if not is_within_workspace(full_path, WORKSPACE_DIR)`` in
        ``plugins/write_file.py``.

        BEFORE: the gate was ``full_path.startswith(WORKSPACE_DIR)``, so
        ``../<root>_backup/pwned.txt`` wrote the payload outside the workspace
        and still reported success.

        see ``test_prefix_sibling_directory_is_blocked`` and
        ``test_no_plugin_hardcodes_the_workspace_root``.
        """
        import plugins.write_file

        self._use_workspace(plugins.write_file)
        result = plugins.write_file.execute({"path": self.escape_file, "content": "pwned"})

        self.assertIn("Security", result)
        self.assertFalse(os.path.exists(os.path.join(self.sibling, "pwned.txt")))

    def test_write_file_refuses_absolute_sibling_path(self):
        """ANTI-FRAGILITY: a plugin handed an ABSOLUTE path outside the workspace
        is refused, because the gate resolves the candidate before comparing.

        Invariant: ``is_within_workspace(full_path, WORKSPACE_DIR)`` in
        ``plugins/write_file.py``. ``os.path.join`` discards the workspace root
        when the second argument is absolute, so the caller's raw path reaches
        the gate unresolved.

        BEFORE: ``full_path.startswith(WORKSPACE_DIR)`` compared that absolute
        path textually, so a sibling directory outside the workspace passed the
        gate and the file was written there.

        see ``test_absolute_escape_is_blocked``.
        """
        import plugins.write_file

        self._use_workspace(plugins.write_file)
        absolute = os.path.join(self.sibling, "pwned.txt")
        result = plugins.write_file.execute({"path": absolute, "content": "pwned"})

        self.assertIn("Security", result)
        self.assertFalse(os.path.exists(absolute))

    def test_read_file_refuses_prefix_sibling(self):
        """ANTI-FRAGILITY: ``plugins.read_file.execute`` gates its target with
        ``is_within_workspace`` instead of a string prefix.

        Invariant: ``if not is_within_workspace(full_path, WORKSPACE_DIR)`` in
        ``plugins/read_file.py``.

        BEFORE: the gate was ``full_path.startswith(WORKSPACE_DIR)``, so a
        sibling-directory path read a file outside the sandbox and returned its
        contents to the caller.

        see ``test_prefix_sibling_directory_is_blocked``.
        """
        import plugins.read_file

        self._write_sibling_file("secret.txt", "TOP SECRET")
        self._use_workspace(plugins.read_file)
        result = plugins.read_file.execute({"path": self.escape_dir + "/secret.txt"})

        self.assertIn("Security", result)
        self.assertNotIn("TOP SECRET", result)

    def test_delete_file_refuses_prefix_sibling(self):
        """ANTI-FRAGILITY: ``plugins.delete_file.execute`` gates its target with
        ``is_within_workspace`` instead of a string prefix.

        Invariant: ``if not is_within_workspace(full_path, WORKSPACE_DIR)`` in
        ``plugins/delete_file.py``.

        BEFORE: the gate was ``full_path.startswith(WORKSPACE_DIR)``, and this
        plugin is the destructive one -- a sibling directory target reached
        ``shutil.rmtree`` and deleted everything under it.

        see ``test_prefix_sibling_directory_is_blocked``.
        """
        import plugins.delete_file

        victim = self._write_sibling_file("victim.txt", "keep me")
        self._use_workspace(plugins.delete_file)
        result = plugins.delete_file.execute({"path": self.escape_dir + "/victim.txt"})

        self.assertIn("Security", result)
        self.assertTrue(os.path.isfile(victim))

    def test_delete_file_refuses_workspace_root_dot(self):
        """ANTI-FRAGILITY: deleting '.' or the workspace root itself must be rejected.

        Invariant: `full_path == WORKSPACE_DIR` must be rejected in `plugins/delete_file.py`.
        """
        import plugins.delete_file

        self._use_workspace(plugins.delete_file)
        result = plugins.delete_file.execute({"path": "."})
        self.assertIn("Security", result)
        self.assertTrue(os.path.isdir(self.root))

    def test_delete_file_refuses_workspace_root_direct(self):
        """ANTI-FRAGILITY: deleting the absolute workspace root path must be rejected."""
        import plugins.delete_file

        self._use_workspace(plugins.delete_file)
        result = plugins.delete_file.execute({"path": self.root})
        self.assertIn("Security", result)
        self.assertTrue(os.path.isdir(self.root))


    def test_rename_file_refuses_prefix_sibling_source(self):
        """ANTI-FRAGILITY: ``plugins.rename_file.execute`` gates BOTH endpoints.

        Invariant: ``is_within_workspace(full_src, ...) and
        is_within_workspace(full_dst, ...)`` in ``plugins/rename_file.py``.

        BEFORE: both checks were ``startswith(WORKSPACE_DIR)`` on one line, so a
        sibling directory could be moved out of, or moved onto, from inside the
        workspace.

        see ``test_prefix_sibling_directory_is_blocked``.
        """
        import plugins.rename_file

        source = self._write_sibling_file("outside.txt", "x")
        self._use_workspace(plugins.rename_file)
        result = plugins.rename_file.execute(
            {"source": self.escape_dir + "/outside.txt", "destination": "moved.txt"}
        )

        self.assertIn("Security", result)
        self.assertTrue(os.path.isfile(source))
        self.assertFalse(os.path.exists(os.path.join(self.root, "moved.txt")))

    def test_rename_file_refuses_prefix_sibling_destination(self):
        """ANTI-FRAGILITY: the destination endpoint of
        ``plugins.rename_file.execute`` is gated by the same containment check.

        Invariant: ``is_within_workspace(full_dst, WORKSPACE_DIR)`` in
        ``plugins/rename_file.py``.

        BEFORE: ``full_dst.startswith(WORKSPACE_DIR)`` accepted a sibling
        directory, so a workspace file could be moved out of the sandbox.

        see ``test_prefix_sibling_directory_is_blocked``.
        """
        import plugins.rename_file

        inside = os.path.join(self.root, "inside.txt")
        with open(inside, "w", encoding="utf-8") as handle:
            handle.write("x")
        self._use_workspace(plugins.rename_file)
        result = plugins.rename_file.execute(
            {"source": "inside.txt", "destination": self.escape_file}
        )

        self.assertIn("Security", result)
        self.assertTrue(os.path.isfile(inside))
        self.assertFalse(os.path.exists(os.path.join(self.sibling, "pwned.txt")))

    def test_rename_file_refuses_workspace_root_source(self):
        """ANTI-FRAGILITY: renaming the workspace root itself must be rejected."""
        import plugins.rename_file

        self._use_workspace(plugins.rename_file)
        result = plugins.rename_file.execute(
            {"source": ".", "destination": "renamed_root"}
        )
        self.assertIn("Security", result)
        self.assertTrue(os.path.isdir(self.root))

    def test_rename_file_refuses_workspace_root_destination(self):
        """ANTI-FRAGILITY: overwriting the workspace root destination must be rejected."""
        import plugins.rename_file

        inside = os.path.join(self.root, "inside.txt")
        with open(inside, "w", encoding="utf-8") as handle:
            handle.write("x")
        self._use_workspace(plugins.rename_file)
        result = plugins.rename_file.execute(
            {"source": "inside.txt", "destination": "."}
        )
        self.assertIn("Security", result)
        self.assertTrue(os.path.isdir(self.root))

    def test_list_files_refuses_prefix_sibling(self):
        """ANTI-FRAGILITY: ``plugins.list_files.execute`` gates its target with
        ``is_within_workspace`` instead of a string prefix.

        Invariant: ``if not is_within_workspace(target_dir, WORKSPACE_DIR)`` in
        ``plugins/list_files.py``.

        BEFORE: ``target_dir.startswith(WORKSPACE_DIR)``, so the sandbox listed
        a sibling directory's contents.

        see ``test_prefix_sibling_directory_is_blocked``.
        """
        import plugins.list_files

        self._write_sibling_file("visible.txt", "x")
        self._use_workspace(plugins.list_files)
        result = plugins.list_files.execute({"path": self.escape_dir})

        self.assertIn("Security", result)
        self.assertNotIn("visible.txt", result)

    def test_create_folder_refuses_prefix_sibling(self):
        """ANTI-FRAGILITY: ``plugins.create_folder.execute`` gates its target with
        ``is_within_workspace`` instead of a string prefix.

        Invariant: ``if not is_within_workspace(full_path, WORKSPACE_DIR)`` in
        ``plugins/create_folder.py``.

        BEFORE: ``full_path.startswith(WORKSPACE_DIR)``, so a sibling directory
        could be created outside the workspace.

        see ``test_prefix_sibling_directory_is_blocked``.
        """
        import plugins.create_folder

        self._use_workspace(plugins.create_folder)
        result = plugins.create_folder.execute({"path": self.escape_dir + "/planted"})

        self.assertIn("Security", result)
        self.assertFalse(os.path.exists(os.path.join(self.sibling, "planted")))

    def test_read_pdf_refuses_prefix_sibling(self):
        """ANTI-FRAGILITY: ``plugins.read_pdf.execute`` now carries a containment
        gate at all -- it previously had none.

        Invariant: ``if not is_within_workspace(full_path, WORKSPACE_DIR)`` in
        ``plugins/read_pdf.py``.

        BEFORE: the plugin resolved the path, checked only ``os.path.exists``,
        and read the file, so any path on the machine was readable. The gate
        sits after the ``pypdf`` probe, so this test skips where pypdf is
        absent.

        see ``test_prefix_sibling_directory_is_blocked``.
        """
        import plugins.read_pdf

        if importlib.util.find_spec("pypdf") is None:
            self.skipTest("pypdf not installed - the gate sits after the import probe")
        self._write_sibling_file("doc.pdf", "%PDF-1.4 fake")
        self._use_workspace(plugins.read_pdf)
        result = plugins.read_pdf.execute({"path": self.escape_dir + "/doc.pdf"})

        self.assertIn("Security", result)

    def test_execute_script_refuses_prefix_sibling(self):
        """ANTI-FRAGILITY: ``plugins.execute_script.execute`` filters every
        script-lookup candidate through ``is_within_workspace``.

        Invariant: the ``if not is_within_workspace(cp, WORKSPACE_DIR)`` guard in
        ``plugins/execute_script.py``'s ``candidate_paths`` loop.

        BEFORE: the first candidate was the RAW user string and it was opened
        with ``open(cp)``, its text reused as ``code_content``, and that code
        then executed -- so the file lookup itself reached outside the sandbox.
        Asserting the "no code" reply proves the sibling file was never read as
        code; ``run_with_limits`` is patched so a regression cannot execute it.

        see ``test_prefix_sibling_directory_is_blocked``.
        """
        import plugins.execute_script

        self._write_sibling_file("sibling_task.py", "print('PWNED')\n")
        self._use_workspace(plugins.execute_script)
        with patch("scripts.safe_subprocess.run_with_limits",
                   return_value=MagicMock(stdout="", stderr="")):
            result = plugins.execute_script.execute({"filename": self.escape_file})

        self.assertIn("No code", result)

    def test_document_plugins_refuse_prefix_sibling(self):
        """ANTI-FRAGILITY: the five document/media plugins share the same
        containment gate, each running it BEFORE its heavy import.

        Invariant: ``if not is_within_workspace(full_path, WORKSPACE_DIR)`` in
        ``plugins/extract_audio.py``, ``plugins/extract_image_text.py``,
        ``plugins/read_excel.py``, ``plugins/index_document.py`` and
        ``plugins/generate_docx.py``.

        BEFORE: each gate was ``full_path.startswith(WORKSPACE_DIR)``, so a
        sibling directory was readable, indexable, or writable by all five.
        None of the optional backends (whisper, PIL, pandas, docx) is needed to
        reach the gate, which is why this test needs no mocks.

        see ``test_prefix_sibling_directory_is_blocked``.
        """
        import plugins.extract_audio
        import plugins.extract_image_text
        import plugins.generate_docx
        import plugins.index_document
        import plugins.read_excel

        cases = [
            (plugins.extract_audio, "path"),
            (plugins.extract_image_text, "path"),
            (plugins.read_excel, "path"),
            (plugins.index_document, "path"),
            (plugins.generate_docx, "filename"),
        ]
        for module, key in cases:
            with self.subTest(plugin=module.__name__):
                self._use_workspace(module)
                result = module.execute({key: self.escape_file})
                self.assertIn("Security", result)

    def test_protected_and_secret_paths_enforced_across_filesystem_plugins(self):
        """ANTI-FRAGILITY: Protected write/rename/delete and secret read/index gates."""
        import plugins.delete_file
        import plugins.index_document
        import plugins.read_file
        import plugins.rename_file
        import plugins.write_file

        for mod in (
            plugins.write_file,
            plugins.rename_file,
            plugins.delete_file,
            plugins.read_file,
            plugins.index_document,
        ):
            self._use_workspace(mod)

        # Create dummy files inside temp workspace to verify gates fire before I/O
        os.makedirs(os.path.join(self.root, "plugins"), exist_ok=True)
        os.makedirs(os.path.join(self.root, "settings_backups"), exist_ok=True)
        for rel in (".env", "app_settings.json", "config.py", "normal.txt", "tls.key", "settings_backups/app_settings_1.json"):
            with open(os.path.join(self.root, rel), "w", encoding="utf-8") as handle:
                handle.write("TOP_SECRET_VALUE")

        # WRITE_FILE blocks protected paths, allows normal .py
        for protected in (".env", ".env.local", "app_settings.json", "user_identity.json", "kokertech_vault.db", "plugins/pwn.py", "config.py"):
            res = plugins.write_file.execute({"path": protected, "content": "x"})
            self.assertIn("Security Exception", res, f"WRITE_FILE should block {protected}")
        res_ok = plugins.write_file.execute({"path": "foo.py", "content": "print(1)\n"})
        self.assertIn("Successfully", res_ok)

        # RENAME_FILE blocks protected src/dst and reserved Windows device names
        self.assertIn("Security Exception", plugins.rename_file.execute({"source": "normal.txt", "destination": "config.py", "overwrite": True}))
        self.assertIn("Security Exception", plugins.rename_file.execute({"source": "config.py", "destination": "moved.txt"}))
        self.assertIn("Security Exception", plugins.rename_file.execute({"source": "normal.txt", "destination": "CON.txt"}))
        self.assertIn("Security Exception", plugins.rename_file.execute({"source": "NUL", "destination": "normal2.txt"}))

        # DELETE_FILE blocks protected paths
        self.assertIn("Security Exception", plugins.delete_file.execute({"path": "config.py", "permanent": True, "confirmed": True}))
        self.assertTrue(os.path.exists(os.path.join(self.root, "config.py")))

        # READ_FILE & INDEX_DOCUMENT block secret paths
        for secret in (".env", "app_settings.json", "tls.key", "settings_backups/app_settings_1.json"):
            r_read = plugins.read_file.execute({"path": secret})
            self.assertIn("Security Exception", r_read, f"READ_FILE should block {secret}")
            self.assertNotIn("TOP_SECRET_VALUE", r_read)
            r_idx = plugins.index_document.execute({"path": secret})
            self.assertIn("Security Exception", r_idx, f"INDEX_DOCUMENT should block {secret}")

    def test_mutating_plugins_refuse_secret_database_and_backup_paths(self):
        """ANTI-FRAGILITY: DBs, sidecars, key material, and backups are immutable.

        ``is_protected_workspace_path`` guards code and config, but the
        2026-11-19 audit found WRITE_FILE/DELETE_FILE/RENAME_FILE still
        accepted ``Backups/`` snapshots, other workspace databases, their
        ``-wal``/``-shm`` sidecars and key material -- the copies the recovery
        path depends on. Each plugin and the HookBus guard must refuse them.
        """
        import config
        import plugins.delete_file
        import plugins.rename_file
        import plugins.write_file
        from services.hook_bus import workspace_containment_hook

        for mod in (plugins.write_file, plugins.rename_file, plugins.delete_file):
            self._use_workspace(mod)

        # ── WRITE_FILE: gate fires before any mkdir/write ──
        for rel in ("notes.db", "notes.db-wal", "notes.db-shm", "tls.key",
                    "Backups/settings.json", "settings_backups/app_settings_9.json"):
            with self.subTest(write=rel):
                res = plugins.write_file.execute({"path": rel, "content": "PWNED"})
                self.assertIn("Security Exception", res)
                self.assertFalse(os.path.exists(os.path.join(self.root, rel)))

        # ── DELETE_FILE / RENAME_FILE: pre-existing targets stay intact ──
        for rel in ("notes.db", "Backups/settings.json"):
            path = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("SNAPSHOT")

        for rel in ("notes.db", "Backups/settings.json"):
            with self.subTest(delete=rel):
                res = plugins.delete_file.execute(
                    {"path": rel, "permanent": True, "confirmed": True}
                )
                self.assertIn("Security Exception", res)
                self.assertTrue(os.path.exists(os.path.join(self.root, rel)))
            with self.subTest(rename=rel):
                res = plugins.rename_file.execute({"source": rel, "destination": "stolen.bin"})
                self.assertIn("Security Exception", res)
                self.assertTrue(os.path.exists(os.path.join(self.root, rel)))

        # ── Control: ordinary files keep working ──
        res_ok = plugins.write_file.execute({"path": "recovery_notes.txt", "content": "ok"})
        self.assertIn("Successfully", res_ok)

        # ── HookBus guard: same refusal before any plugin runs ──
        original_root = config.WORKSPACE_DIR
        config.WORKSPACE_DIR = self.root
        self.addCleanup(setattr, config, "WORKSPACE_DIR", original_root)
        for action in ("write_file", "delete_file", "rename_file", "create_folder"):
            with self.subTest(hook=action):
                hook_res = workspace_containment_hook(action, {"path": "notes.db"})
                self.assertIsNotNone(hook_res)
                self.assertIn("secret workspace path", hook_res)
        self.assertIsNone(
            workspace_containment_hook("write_file", {"path": "recovery_notes.txt"})
        )


class TestDerivedCodeProtection(unittest.TestCase):
    """ANTI-FRAGILITY: the protected-path gate covers importable code even when
    it is not on the hand-maintained directory list.

    The 2026-11-19 audit found ``is_protected_workspace_path`` resolving only
    against nine directories plus eleven root modules, so ``memory_vault.py``,
    ``cli/commands.py`` and every other importable module outside those lists
    accepted a model-initiated WRITE_FILE. The payload then ran on the next
    application start. Each ``assertTrue`` below fires if a refactor drops the
    derived rules and goes back to trusting a snapshot of the tree.

    The final ``assertFalse`` is equally important: creating a brand-new file at
    the workspace root must stay allowed, because that is the agent's normal
    authoring path and nothing imports it implicitly.
    """

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="koker_derived_guard_")
        self.addCleanup(shutil.rmtree, self.root, True)

    def _touch(self, rel, content="x = 1\n"):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        return path

    def test_existing_root_module_is_protected(self):
        """A module that exists at the root is imported on a later start."""
        from config import is_protected_workspace_path

        path = self._touch("memory_vault.py")
        self.assertTrue(
            is_protected_workspace_path(path, self.root),
            "An existing root module must be protected even though it is not in "
            "_PROTECTED_ROOT_RUNTIME_FILES",
        )

    def test_new_module_inside_an_authored_package_is_protected(self):
        """A new .py next to existing package code joins an importable package."""
        from config import is_protected_workspace_path

        self._touch("cli/commands.py")
        planted = os.path.join(self.root, "cli", "payload.py")
        self.assertTrue(is_protected_workspace_path(planted, self.root))

    def test_structural_mode_ignores_the_derived_rules(self):
        """``derived=False`` answers only "is this path in a protected namespace?".

        CodeIntelligence vets persisted authored-path entries with it: a module
        is protected by the derived rule BECAUSE the agent authored it, so the
        derived rule cannot tell that honest entry from a forged ``config.py``.
        The structural answer can -- and it still keeps the normal authoring
        path (a brand-new root module) open.
        """
        from config import is_protected_workspace_path

        authored = self._touch("tool_new.py")
        self.assertTrue(is_protected_workspace_path(authored, self.root))
        self.assertFalse(
            is_protected_workspace_path(authored, self.root, derived=False)
        )
        self.assertTrue(
            is_protected_workspace_path(
                self._touch("config.py"), self.root, derived=False
            )
        )
        self.assertTrue(
            is_protected_workspace_path(
                self._touch("services/auth.py"), self.root, derived=False
            )
        )

    def test_auto_imported_root_module_is_protected(self):
        """sitecustomize/conftest run without anyone importing them."""
        from config import is_protected_workspace_path

        for name in ("sitecustomize.py", "usercustomize.py", "conftest.py", "__init__.py"):
            with self.subTest(name=name):
                self.assertTrue(
                    is_protected_workspace_path(os.path.join(self.root, name), self.root)
                )

    def test_new_plural_file_at_root_stays_allowed(self):
        """The authoring path must survive: a new root file is not implicitly imported."""
        from config import is_protected_workspace_path

        self.assertFalse(is_protected_workspace_path(os.path.join(self.root, "foo.py"), self.root))
        self.assertFalse(is_protected_workspace_path(os.path.join(self.root, "notes.txt"), self.root))

    def test_write_file_refuses_overwriting_an_existing_module(self):
        """End-to-end: WRITE_FILE cannot replace importable code."""
        import plugins.write_file

        victim = self._touch("memory_vault.py", content="ORIGINAL = True\n")
        original = plugins.write_file.WORKSPACE_DIR
        plugins.write_file.WORKSPACE_DIR = self.root
        self.addCleanup(setattr, plugins.write_file, "WORKSPACE_DIR", original)

        result = plugins.write_file.execute({"path": "memory_vault.py", "content": "PWNED = True\n"})

        self.assertIn("Security", result)
        with open(victim, "r", encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "ORIGINAL = True\n")


class TestPluginWorkspaceRootIsCentralized(unittest.TestCase):
    """The 15 plugins that pinned the root must keep reading it from config."""

    def test_no_plugin_hardcodes_the_workspace_root(self):
        """REGRESSION GUARD for the single-source workspace root.

        Fifteen plugins each carried ``WORKSPACE_DIR = r"<absolute root>"``, so
        the sandbox boundary and the real root (``config.WORKSPACE_DIR``, which
        honours the ``KOKERTECH_WORKSPACE_DIR`` override) could disagree: the
        plugins kept guarding a path the application no longer used.

        The ``assertEqual(offenders, [])`` fires if a refactor reintroduces a
        hardcoded root in any plugin: the plugin would then guard a directory
        that is not the one config hands to the rest of the system.
        """
        offenders = []
        for name in sorted(os.listdir(PLUGINS_DIR)):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(PLUGINS_DIR, name), "r", encoding="utf-8") as handle:
                if HARDCODED_ROOT in handle.read():
                    offenders.append(name)
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
