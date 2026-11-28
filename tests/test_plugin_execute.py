"""
Tests for individual plugin execute() functions.

Covers all 28 plugins in plugins/ directory. Tests:
- Module-level exports (COMMAND_NAME, SCHEMA, PLUGIN_METADATA)
- Missing parameters handling
- Success paths with mocked dependencies
- Security edge cases (path traversal for filesystem plugins)
"""
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch


def _make_temp_workspace():
    tmpdir = tempfile.mkdtemp()
    return tmpdir


class TestCreateFolderPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.create_folder as p
        self.assertEqual(p.COMMAND_NAME, 'CREATE_FOLDER')
        self.assertIn('action', p.SCHEMA)
        self.assertIn('path', p.SCHEMA)

    def test_missing_path(self):
        from plugins.create_folder import execute
        self.assertIn('Missing', execute({}))

    def test_path_traversal_blocked(self):
        from plugins.create_folder import execute
        self.assertIn('Security', execute({'path': '../../evil'}))

    def test_success(self):
        import plugins.create_folder
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        plugins.create_folder.WORKSPACE_DIR = tmp
        result = plugins.create_folder.execute({'path': 'new_folder'})
        self.assertIn('Created folder', result)
        self.assertTrue(os.path.isdir(os.path.join(tmp, 'new_folder')))


class TestReadFilePlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.read_file as p
        self.assertEqual(p.COMMAND_NAME, 'READ_FILE')

    def test_missing_path(self):
        from plugins.read_file import execute
        self.assertIn('Missing', execute({}))

    def test_file_not_found(self):
        from plugins.read_file import execute
        self.assertIn('found', execute({'path': 'nonexistent.txt'}))

    def test_path_traversal_blocked(self):
        from plugins.read_file import execute
        self.assertIn('Security', execute({'path': '../../evil'}))

    def test_success(self):
        import plugins.read_file
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        fpath = os.path.join(tmp, 'test.txt')
        with open(fpath, 'w') as f:
            f.write('hello world')
        plugins.read_file.WORKSPACE_DIR = tmp
        result = plugins.read_file.execute({'path': 'test.txt'})
        self.assertIn('hello world', result)

    def test_line_slicing_range(self):
        import plugins.read_file
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        fpath = os.path.join(tmp, 'multiline.txt')
        with open(fpath, 'w', encoding='utf-8') as f:
            for i in range(1, 11):
                f.write(f"Line {i}\n")
        plugins.read_file.WORKSPACE_DIR = tmp
        result = plugins.read_file.execute({'path': 'multiline.txt', 'start_line': 3, 'end_line': 5})
        self.assertIn("lines 3-5", result)
        self.assertIn("3: Line 3", result)
        self.assertIn("4: Line 4", result)
        self.assertIn("5: Line 5", result)
        self.assertNotIn("1: Line 1", result)
        self.assertNotIn("6: Line 6", result)

    def test_line_slicing_start_only(self):
        import plugins.read_file
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        fpath = os.path.join(tmp, 'multiline.txt')
        with open(fpath, 'w', encoding='utf-8') as f:
            for i in range(1, 11):
                f.write(f"Line {i}\n")
        plugins.read_file.WORKSPACE_DIR = tmp
        result = plugins.read_file.execute({'path': 'multiline.txt', 'start_line': 8})
        self.assertIn("lines 8-EOF", result)
        self.assertIn("8: Line 8", result)
        self.assertIn("10: Line 10", result)
        self.assertNotIn("7: Line 7", result)

    def test_line_slicing_invalid_range_and_types(self):
        import plugins.read_file
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        fpath = os.path.join(tmp, 'test.txt')
        with open(fpath, 'w', encoding='utf-8') as f:
            f.write("test content\n")
        plugins.read_file.WORKSPACE_DIR = tmp

        # Invalid reversed range
        res1 = plugins.read_file.execute({'path': 'test.txt', 'start_line': 6, 'end_line': 2})
        self.assertIn("cannot be greater than end_line", res1)

        # Non-integer type
        res2 = plugins.read_file.execute({'path': 'test.txt', 'start_line': 'not_an_int'})
        self.assertIn("must be an integer", res2)


class TestWriteFilePlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.write_file as p
        self.assertEqual(p.COMMAND_NAME, 'WRITE_FILE')

    def test_missing_path(self):
        from plugins.write_file import execute
        self.assertIn('Missing', execute({}))

    def test_path_traversal_blocked(self):
        from plugins.write_file import execute
        self.assertIn('Security', execute({'path': '../../evil', 'content': 'x'}))

    def test_workspace_root_target_blocked(self):
        """ANTI-FRAGILITY: WRITE_FILE must reject the workspace root itself."""
        from plugins.write_file import execute
        for root_target in ('.', '/', '\\', ''):
            res = execute({'path': root_target, 'content': 'x'})
            if root_target == '':
                self.assertIn('Missing', res)
            else:
                self.assertIn('Security Exception', res)

    def test_success(self):
        import plugins.write_file
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        plugins.write_file.WORKSPACE_DIR = tmp
        result = plugins.write_file.execute({'path': 'out.txt', 'content': 'hello'})
        self.assertIn('Success', result)
        fpath = os.path.join(tmp, 'out.txt')
        self.assertTrue(os.path.isfile(fpath))
        with open(fpath) as f:
            self.assertEqual(f.read(), 'hello')

    def test_success_with_filename_key(self):
        import plugins.write_file
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        plugins.write_file.WORKSPACE_DIR = tmp
        result = plugins.write_file.execute({'filename': 'out2.txt', 'content': 'world'})
        self.assertIn('Success', result)

    def test_append_mode(self):
        """ANTI-FRAGILITY: WRITE_FILE with mode='append' appends to existing file."""
        import plugins.write_file
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        plugins.write_file.WORKSPACE_DIR = tmp
        plugins.write_file.execute({'path': 'log.txt', 'content': 'line 1\n'})
        res = plugins.write_file.execute({'path': 'log.txt', 'content': 'line 2\n', 'mode': 'append'})
        self.assertIn('appended to', res)
        with open(os.path.join(tmp, 'log.txt'), encoding='utf-8') as f:
            self.assertEqual(f.read(), 'line 1\nline 2\n')

    def test_auto_backup_on_overwrite(self):
        """ANTI-FRAGILITY: WRITE_FILE with mode='overwrite' creates .bak before replacing."""
        import plugins.write_file
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        plugins.write_file.WORKSPACE_DIR = tmp
        plugins.write_file.execute({'path': 'data.txt', 'content': 'initial state'})
        res = plugins.write_file.execute({'path': 'data.txt', 'content': 'updated state', 'mode': 'overwrite'})
        self.assertIn('backup saved to', res)
        bak_path = os.path.join(tmp, 'data.txt.bak')
        self.assertTrue(os.path.isfile(bak_path))
        with open(bak_path, encoding='utf-8') as f:
            self.assertEqual(f.read(), 'initial state')
        with open(os.path.join(tmp, 'data.txt'), encoding='utf-8') as f:
            self.assertEqual(f.read(), 'updated state')


class TestDeleteFilePlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.delete_file as p
        self.assertEqual(p.COMMAND_NAME, 'DELETE_FILE')

    def test_missing_path(self):
        from plugins.delete_file import execute
        self.assertIn('Missing', execute({}))

    def test_path_traversal_blocked(self):
        from plugins.delete_file import execute
        self.assertIn('Security', execute({'path': '../../evil'}))

    def test_success(self):
        import plugins.delete_file
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        fpath = os.path.join(tmp, 'todel.txt')
        with open(fpath, 'w') as f:
            f.write('x')
        plugins.delete_file.WORKSPACE_DIR = tmp
        result = plugins.delete_file.execute({'path': 'todel.txt'})
        self.assertIn('Success', result)
        self.assertFalse(os.path.exists(fpath))


class TestListFilesPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.list_files as p
        self.assertEqual(p.COMMAND_NAME, 'LIST_FILES')

    def test_path_traversal_blocked(self):
        from plugins.list_files import execute
        self.assertIn('Security', execute({'path': '../../evil'}))

    def test_success(self):
        import plugins.list_files
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        with open(os.path.join(tmp, 'a.txt'), 'w') as f:
            f.write('')
        with open(os.path.join(tmp, 'b.py'), 'w') as f:
            f.write('')
        plugins.list_files.WORKSPACE_DIR = tmp
        result = plugins.list_files.execute({'path': ''})
        self.assertIn('a.txt', result)
        self.assertIn('b.py', result)

    def test_glob_pattern_filtering(self):
        """ANTI-FRAGILITY: LIST_FILES filters items matching glob pattern."""
        import plugins.list_files
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        for fname in ('test_one.py', 'test_two.py', 'readme.md', 'data.json'):
            with open(os.path.join(tmp, fname), 'w') as f:
                f.write('')
        plugins.list_files.WORKSPACE_DIR = tmp
        result = plugins.list_files.execute({'path': '', 'pattern': '*.py'})
        self.assertIn('test_one.py', result)
        self.assertIn('test_two.py', result)
        self.assertNotIn('readme.md', result)
        self.assertNotIn('data.json', result)

    def test_pagination_limit_and_offset(self):
        """ANTI-FRAGILITY: LIST_FILES respects limit and offset parameters."""
        import plugins.list_files
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        for i in range(5):
            with open(os.path.join(tmp, f'item_{i}.txt'), 'w') as f:
                f.write('')
        plugins.list_files.WORKSPACE_DIR = tmp
        result = plugins.list_files.execute({'path': '', 'limit': 2, 'offset': 1})
        self.assertIn('showing 2', result)
        self.assertIn('offset 1', result)
        self.assertIn('limit 2', result)


class TestRenameFilePlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.rename_file as p
        self.assertEqual(p.COMMAND_NAME, 'RENAME_FILE')

    def test_missing_path(self):
        from plugins.rename_file import execute
        self.assertIn('Missing', execute({}))

    def test_missing_new_name(self):
        from plugins.rename_file import execute
        self.assertIn('Missing', execute({'source': 'x.txt'}))

    def test_path_traversal_blocked(self):
        from plugins.rename_file import execute
        self.assertIn('Security', execute({'source': '../../evil', 'destination': 'ok.txt'}))

    def test_success(self):
        import plugins.rename_file
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        fpath = os.path.join(tmp, 'old.txt')
        with open(fpath, 'w') as f:
            f.write('x')
        plugins.rename_file.WORKSPACE_DIR = tmp
        result = plugins.rename_file.execute({'source': 'old.txt', 'destination': 'new.txt'})
        self.assertIn('Success', result)
        self.assertFalse(os.path.exists(os.path.join(tmp, 'old.txt')))
        self.assertTrue(os.path.isfile(os.path.join(tmp, 'new.txt')))

    def test_collision_without_overwrite_fails(self):
        """ANTI-FRAGILITY: RENAME_FILE rejects moving onto an existing target without overwrite=True."""
        import plugins.rename_file
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        with open(os.path.join(tmp, 'file_a.txt'), 'w') as f:
            f.write('alpha')
        with open(os.path.join(tmp, 'file_b.txt'), 'w') as f:
            f.write('beta')
        plugins.rename_file.WORKSPACE_DIR = tmp
        res = plugins.rename_file.execute({'source': 'file_a.txt', 'destination': 'file_b.txt'})
        self.assertIn('already exists', res)
        # Ensure original files remain intact
        with open(os.path.join(tmp, 'file_b.txt')) as f:
            self.assertEqual(f.read(), 'beta')

    def test_collision_with_overwrite_succeeds(self):
        """ANTI-FRAGILITY: RENAME_FILE overwrites target when overwrite=True."""
        import plugins.rename_file
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        with open(os.path.join(tmp, 'file_a.txt'), 'w') as f:
            f.write('alpha')
        with open(os.path.join(tmp, 'file_b.txt'), 'w') as f:
            f.write('beta')
        plugins.rename_file.WORKSPACE_DIR = tmp
        res = plugins.rename_file.execute({'source': 'file_a.txt', 'destination': 'file_b.txt', 'overwrite': True})
        self.assertIn('Successfully replaced', res)
        self.assertFalse(os.path.exists(os.path.join(tmp, 'file_a.txt')))
        with open(os.path.join(tmp, 'file_b.txt')) as f:
            self.assertEqual(f.read(), 'alpha')


class TestStoreMemoryPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.store_memory as p
        self.assertEqual(p.COMMAND_NAME, 'STORE_MEMORY')

    def test_missing_content(self):
        from plugins.store_memory import execute
        self.assertIn('Missing', execute({}))

    @patch('memory_vault.store_memory', return_value=42)
    def test_success(self, mock_store):
        from plugins.store_memory import execute
        result = execute({'content': 'something important', 'importance': 8})
        self.assertIn('Node ID', result)
        self.assertIn('42', result)
        mock_store.assert_called_once()
        args, _ = mock_store.call_args
        self.assertIn('something important', args[0])

    @patch('memory_vault.store_memory')
    def test_default_importance(self, mock_store):
        mock_store.return_value = 1
        from plugins.store_memory import execute
        execute({'content': 'test'})
        mock_store.assert_called_once()
        args, kwargs = mock_store.call_args
        self.assertIn('test', args[0])
        self.assertEqual(kwargs.get('importance'), 5)


class TestSemanticSearchPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.semantic_search as p
        self.assertEqual(p.COMMAND_NAME, 'SEMANTIC_SEARCH')

    def test_missing_query(self):
        from plugins.semantic_search import execute
        self.assertIn('Missing', execute({}))

    @patch('memory_vault.semantic_search', return_value=[])
    def test_success_empty(self, mock_search):
        from plugins.semantic_search import execute
        result = execute({'query': 'something'})
        self.assertIn('No relevant memories', result)
        mock_search.assert_called_once()

    @patch('memory_vault.semantic_search',
           return_value=[(1, 'concept', 'found', 0.95)])
    def test_success_with_results(self, mock_search):
        from plugins.semantic_search import execute
        result = execute({'query': 'something'})
        self.assertIn('Node ID: 1', result)
        self.assertIn('found', result)
        self.assertIn('0.95', result)


class TestLinkNodesPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.link_nodes as p
        self.assertEqual(p.COMMAND_NAME, 'LINK_NODES')

    def test_missing_ids(self):
        from plugins.link_nodes import execute
        self.assertIn('Missing', execute({}))
        self.assertIn('Missing', execute({'source_id': 1}))

    @patch('memory_vault.link_memories')
    def test_success(self, mock_link):
        from plugins.link_nodes import execute
        result = execute({'source_id': 1, 'target_id': 2, 'relationship_type': 'DEPENDS_ON'})
        self.assertIn('Knowledge Graph updated', result)
        mock_link.assert_called_with(1, 2, relationship_type='DEPENDS_ON')

    @patch('memory_vault.link_memories')
    def test_default_relationship(self, mock_link):
        from plugins.link_nodes import execute
        execute({'source_id': 1, 'target_id': 2})
        mock_link.assert_called_with(1, 2, relationship_type='RELATES_TO')


class TestLogBiasPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.log_bias as p
        self.assertEqual(p.COMMAND_NAME, 'LOG_BIAS')

    @patch('memory_vault.log_bias')
    def test_success(self, mock_log):
        from plugins.log_bias import execute
        result = execute({'agent_id': 'Eva', 'bias_type': 'confirmation', 'confidence_score': 80, 'description': 'test'})
        self.assertIn('SCBE Updated', result)
        mock_log.assert_called_with('Eva', 'confirmation', 80, 'test')

    @patch('memory_vault.log_bias')
    def test_default_values(self, mock_log):
        from plugins.log_bias import execute
        execute({})
        mock_log.assert_called_with('Executive', 'Unknown Bias', 50, '')


class TestLogGrowthPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.log_growth as p
        self.assertEqual(p.COMMAND_NAME, 'LOG_GROWTH')

    @patch('memory_vault.log_growth')
    def test_success(self, mock_log):
        from plugins.log_growth import execute
        result = execute({'agent_id': 'Eva', 'event_description': 'realization', 'energy_shift': 12.5})
        self.assertIn('Growth Arc Updated', result)
        mock_log.assert_called_with('Eva', 'realization', 12.5)

    @patch('memory_vault.log_growth')
    def test_default_values(self, mock_log):
        from plugins.log_growth import execute
        execute({})
        mock_log.assert_called_with('Executive', 'Unknown growth event', 0.0)


class TestIndexDocumentPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.index_document as p
        self.assertEqual(p.COMMAND_NAME, 'INDEX_DOCUMENT')

    def test_missing_path(self):
        from plugins.index_document import execute
        self.assertIn('Missing', execute({}))

    def test_path_traversal_blocked(self):
        from plugins.index_document import execute
        self.assertIn('Security', execute({'path': '../../evil'}))

    def test_file_not_found(self):
        from plugins.index_document import execute
        self.assertIn('not found', execute({'path': 'nonexistent.txt'}))

    def test_success(self):
        import plugins.index_document
        with patch('memory_vault.store_memory', return_value=99):
            tmp = _make_temp_workspace()
            self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
            fpath = os.path.join(tmp, 'doc.txt')
            with open(fpath, 'w') as f:
                f.write('Hello world content here')
            plugins.index_document.WORKSPACE_DIR = tmp
            result = plugins.index_document.execute({'path': 'doc.txt'})
            self.assertIn('indexed into 1 vector chunks', result)
            self.assertIn('99', result)


class TestFetchWebPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.fetch_web as p
        self.assertEqual(p.COMMAND_NAME, 'FETCH_WEB')

    def test_missing_url(self):
        from plugins.fetch_web import execute
        self.assertIn('Missing', execute({}))

    @patch('requests.get')
    def test_success(self, mock_get):
        mock_get.return_value = MagicMock(status_code=200, text='<html>Hello</html>')
        from plugins.fetch_web import execute
        result = execute({'url': 'http://example.com'})
        self.assertIn('Hello', result)
        mock_get.assert_called_once()
        args, kwargs = mock_get.call_args
        self.assertIn('http://example.com', args)
        self.assertEqual(kwargs.get('timeout'), 15)

    @patch('requests.get')
    def test_non_200(self, mock_get):
        mock_get.return_value = MagicMock(status_code=404, text='Not Found')
        mock_get.return_value.raise_for_status.side_effect = Exception('HTTP 404')
        from plugins.fetch_web import execute
        result = execute({'url': 'http://example.com/404'})
        self.assertIn('failed', result.lower())

    def test_blocks_localhost_and_private_ips(self):
        """ANTI-FRAGILITY: FETCH_WEB must block localhost and private subnets."""
        from plugins.fetch_web import execute
        for blocked_url in (
            'http://127.0.0.1:8000',
            'http://localhost:11434',
            'http://192.168.1.1',
            'http://10.0.0.1',
            'http://169.254.169.254',
            'http://2130706433/',
            'http://0x7f000001/',
            'http://[::ffff:127.0.0.1]/',
        ):
            res = execute({'url': blocked_url})
            self.assertIn('Security Exception', res)
            self.assertIn('blocked', res.lower())

    @patch('requests.get')
    def test_blocks_redirect_to_loopback_target(self, mock_get):
        """ANTI-FRAGILITY: FETCH_WEB must validate every 30x redirect target against SSRF."""
        from plugins.fetch_web import execute
        redirect_resp = MagicMock(
            status_code=302,
            headers={'Location': 'http://127.0.0.1:1234/v1/models'},
        )
        mock_get.return_value = redirect_resp
        with patch('plugins.fetch_web.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 0))]):
            res = execute({'url': 'http://example.com/start'})
        self.assertIn('Security Exception', res)
        self.assertEqual(mock_get.call_count, 1)


class TestSearchWebPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.search_web as p
        self.assertEqual(p.COMMAND_NAME, 'SEARCH_WEB')

    def test_missing_query(self):
        from plugins.search_web import execute
        self.assertIn('Missing', execute({}))

    @patch('requests.get')
    @patch('plugins.search_web.BeautifulSoup')
    def test_success(self, mock_bs, mock_get):
        mock_get.return_value = MagicMock(status_code=200, text='<html></html>')
        mock_soup = MagicMock()
        mock_a1 = MagicMock()
        mock_a1.text = 'Result 1'
        mock_a2 = MagicMock()
        mock_a2.text = 'Result 2'
        mock_soup.find_all.return_value = [mock_a1, mock_a2]
        mock_bs.return_value = mock_soup
        from plugins.search_web import execute
        result = execute({'query': 'test query'})
        self.assertIn('Result 1', result)
        self.assertIn('Result 2', result)

    @patch('requests.get')
    @patch('plugins.search_web.BeautifulSoup')
    def test_no_results(self, mock_bs, mock_get):
        mock_get.return_value = MagicMock(status_code=200, text='<html></html>')
        mock_soup = MagicMock()
        mock_soup.find_all.return_value = []
        mock_bs.return_value = mock_soup
        from plugins.search_web import execute
        result = execute({'query': 'something'})
        self.assertIn('No clear results', result)

    @patch('requests.get')
    @patch('plugins.search_web.BeautifulSoup')
    def test_max_results_parameter(self, mock_bs, mock_get):
        """ANTI-FRAGILITY: SEARCH_WEB caps returned snippets by max_results."""
        mock_get.return_value = MagicMock(status_code=200, text='<html></html>')
        mock_soup = MagicMock()
        items = []
        for i in range(5):
            m = MagicMock()
            m.text = f'Result {i+1}'
            items.append(m)
        mock_soup.find_all.return_value = items
        mock_bs.return_value = mock_soup
        from plugins.search_web import execute
        result = execute({'query': 'test', 'max_results': 2})
        lines = result.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn('Result 1', result)
        self.assertIn('Result 2', result)
        self.assertNotIn('Result 3', result)

    @patch('time.sleep')
    @patch('requests.get')
    @patch('plugins.search_web.BeautifulSoup')
    def test_retry_on_transient_rate_limit(self, mock_bs, mock_get, mock_sleep):
        """ANTI-FRAGILITY: [ENH-44] SEARCH_WEB retries on 429 rate limits with backoff."""
        fail_resp = MagicMock(status_code=429)
        ok_resp = MagicMock(status_code=200, text='<html></html>')
        ok_resp.raise_for_status.return_value = None
        mock_get.side_effect = [fail_resp, ok_resp]

        mock_soup = MagicMock()
        item = MagicMock()
        item.text = 'Recovered result'
        mock_soup.find_all.return_value = [item]
        mock_bs.return_value = mock_soup

        from plugins.search_web import execute
        result = execute({'query': 'retry test'})
        self.assertIn('Recovered result', result)
        self.assertEqual(mock_get.call_count, 2)
        mock_sleep.assert_called_once()

    @patch('time.sleep')
    @patch('requests.get')
    def test_retry_exhausted_returns_error(self, mock_get, mock_sleep):
        """ANTI-FRAGILITY: [ENH-44] SEARCH_WEB reports failure when all retries fail."""
        import requests
        mock_get.side_effect = requests.RequestException("Rate limit timeout")
        from plugins.search_web import execute
        result = execute({'query': 'exhausted test'})
        self.assertIn('❌ Search failed', result)
        self.assertEqual(mock_get.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)


class TestClassifyIntentPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.classify_intent as p
        self.assertEqual(p.COMMAND_NAME, 'CLASSIFY_INTENT')

    def test_missing_text(self):
        from plugins.classify_intent import execute
        self.assertIn('Missing', execute({}))

    @patch('plugins.classify_intent.os.path.exists', return_value=True)
    @patch('plugins.classify_intent.joblib.load')
    def test_classification(self, mock_load, mock_exists):
        # A minimal class that behaves like a numpy array for max() and .tolist()
        class _FakeArray(list):
            def tolist(self):
                return list(self)

        mock_model = MagicMock()
        mock_model.predict.return_value = ['SEARCH_WEB']
        mock_model.predict_proba.return_value = [_FakeArray([0.1, 0.1, 0.1, 0.1, 0.6, 0.0])]
        mock_model.classes_ = _FakeArray(['Greeting', 'Support', 'Yes', 'No', 'SEARCH_WEB', 'Goodbye'])
        mock_load.return_value = mock_model
        from plugins.classify_intent import execute
        result = execute({'text': 'search for AI news'})
        self.assertIn('SEARCH_WEB', result)


class TestDelegateTaskPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.delegate_task as p
        self.assertEqual(p.COMMAND_NAME, 'DELEGATE_TASK')

    def test_missing_task(self):
        from plugins.delegate_task import execute
        self.assertIn('Missing', execute({}))

    @patch('sub_agents.SubAgent')
    def test_delegation(self, mock_agent_cls):
        mock_agent = MagicMock()
        mock_agent.execute.return_value = 'Task done'
        mock_agent_cls.return_value = mock_agent
        from plugins.delegate_task import execute
        result = execute({'task': 'write a poem', 'persona': 'Writer'})
        self.assertIn('Task done', result)


class TestResearchTopicPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.research_topic as p
        self.assertEqual(p.COMMAND_NAME, 'RESEARCH_TOPIC')

    def test_missing_topic(self):
        from plugins.research_topic import execute
        self.assertIn('Missing', execute({}))

    @patch('plugins.research_topic.get_provider')
    @patch('plugins.research_topic.requests.get')
    def test_research(self, mock_get, mock_get_provider):
        mock_get.return_value = MagicMock(status_code=200, text='<html></html>')
        mock_provider = MagicMock()
        mock_provider.chat_completion.return_value = {"content": "Research results", "error": None}
        mock_get_provider.return_value = mock_provider
        from plugins.research_topic import execute
        result = execute({'topic': 'AI safety', 'depth': 'brief'})
        self.assertIn('Research results', result)

    @patch('plugins.research_topic.get_provider')
    @patch('plugins.research_topic.requests.get')
    def test_research_uses_in_memory_config_model(self, mock_get, mock_get_provider):
        """ANTI-FRAGILITY: [ENH-18] Verify research_topic uses in-memory CONFIG.get('model_name')."""
        mock_get.return_value = MagicMock(status_code=200, text='<html></html>')
        mock_provider = MagicMock()
        mock_provider.chat_completion.return_value = {"content": "Synthesized report", "error": None}
        mock_get_provider.return_value = mock_provider
        from config import CONFIG
        from plugins.research_topic import execute
        with patch.dict(CONFIG, {'model_name': 'qwen2.5:14b-instruct'}):
            result = execute({'topic': 'Quantum Computing'})
            self.assertIn('Synthesized report', result)
            mock_get_provider.assert_called_once_with(name="local_llm", default_model='qwen2.5:14b-instruct')
            _, kwargs = mock_provider.chat_completion.call_args
            self.assertEqual(kwargs.get('model'), 'qwen2.5:14b-instruct')


class TestToolUsePlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.tool_use as p
        self.assertEqual(p.COMMAND_NAME, 'TOOL_USE')

    @patch('sub_agents.ToolUseAgent', create=True)
    def test_execution(self, mock_agent_cls):
        mock_agent = MagicMock()
        mock_agent.execute.return_value = 'Tool output'
        mock_agent_cls.return_value = mock_agent
        from plugins.tool_use import execute
        result = execute({'task': 'do something'})
        self.assertIn('Tool output', result)
        mock_agent.execute.assert_called_once()


class TestWebhookPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.webhook as p
        self.assertEqual(p.COMMAND_NAME, 'WEBHOOK')

    def test_missing_target(self):
        from plugins.webhook import execute
        self.assertIn('Missing', execute({}))

    @patch('plugin_registry.registry.is_enabled', return_value=True)
    def test_execute_unknown_target(self, mock_enabled):
        with patch('plugin_registry.registry.plugins', {}):
            from plugins.webhook import execute
            result = execute({'target': 'NONEXISTENT'})
            self.assertIn('Unknown', result)

    def test_execute_invalid_payload_type(self):
        """ANTI-FRAGILITY: payload must be a JSON dictionary."""
        from plugins.webhook import execute
        res = execute({'target': 'TEST', 'payload': ['not', 'a', 'dict']})
        self.assertIn('must be a JSON dictionary', res)

    def test_execute_callable_plugin_dispatch(self):
        """ANTI-FRAGILITY: WEBHOOK routes through PluginRegistry.execute_command with action injected."""
        from plugins.webhook import execute
        dummy_called = []
        def dummy_plugin(params):
            dummy_called.append(params)
            return "dummy_ok"

        with patch('plugin_registry.registry.plugins', {'DUMMY': dummy_plugin}), \
             patch('plugin_registry.registry.is_enabled', return_value=True):
            res = execute({'target': 'DUMMY', 'payload': {'param1': 'val1'}})
            self.assertIn('✅ Webhook triggered', res)
            self.assertIn('dummy_ok', res)
            self.assertEqual(dummy_called, [{'param1': 'val1', 'action': 'DUMMY'}])

    def test_execute_blocks_recursive_webhook(self):
        """ANTI-FRAGILITY: WEBHOOK must refuse recursive target='WEBHOOK'."""
        from plugins.webhook import execute
        res = execute({'target': 'WEBHOOK', 'payload': {'target': 'SYSTEM_STATUS'}})
        self.assertIn('Recursive WEBHOOK', res)

    def test_register_all_flask_unique_endpoints(self):
        """ANTI-FRAGILITY: register_all() registers multiple plugins on Flask without endpoint collision."""
        from flask import Flask
        from plugins.webhook import register_all

        app = Flask("test_webhook_unique_endpoints")
        app.config["TESTING"] = True
        count = register_all(app)
        self.assertGreater(count, 1)
        rules = {rule.rule for rule in app.url_map.iter_rules()}
        self.assertNotIn("/webhook/WEBHOOK", rules)
        self.assertIn("/webhook/SYSTEM_STATUS", rules)


class TestMcpClientPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.mcp_client as p
        self.assertEqual(p.COMMAND_NAME, 'MCP_CONNECT')

    def test_missing_name(self):
        from plugins.mcp_client import execute
        result = execute({'url': 'http://localhost:9100'})
        self.assertIn('requires', result.lower())

    def test_missing_url(self):
        from plugins.mcp_client import execute
        result = execute({'name': 'test'})
        self.assertIn('requires', result.lower())

    @patch('mcp_client.MCPServerConnection')
    @patch('mcp_client.get_mcp_client')
    def test_connect(self, mock_get_client, mock_conn_cls):
        mock_client = MagicMock()
        mock_conn = MagicMock()
        mock_conn.discover_tools.return_value = ['tool1']
        mock_client.servers = {}
        mock_get_client.return_value = mock_client
        mock_conn_cls.return_value = mock_conn

        with patch('config.CONFIG', {}):
            with patch('config.save_settings'):
                from plugins.mcp_client import execute
                result = execute({'name': 'test', 'url': 'http://localhost:9100'})
                self.assertIn('Connected', result)

    @patch('mcp_client.MCPServerConnection')
    @patch('mcp_client.get_mcp_client')
    def test_connect_reports_discovery_error(self, mock_get_client, mock_conn_cls):
        mock_client = MagicMock()
        mock_conn = MagicMock()
        mock_conn.discover_tools.return_value = []
        mock_conn.error = 'Connection refused by server'
        mock_client.servers = {}
        mock_get_client.return_value = mock_client
        mock_conn_cls.return_value = mock_conn

        with patch('config.CONFIG', {}):
            with patch('config.save_settings'):
                from plugins.mcp_client import execute
                result = execute({'name': 'test', 'url': 'http://localhost:9100'})
                self.assertNotIn('Connected to MCP server', result)
                self.assertIn('Connection refused by server', result)


class TestCaptureScreenPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.capture_screen as p
        self.assertEqual(p.COMMAND_NAME, 'CAPTURE_SCREEN')

    @patch('copilot_features.ScreenCapture')
    def test_capture_success(self, mock_capture_cls):
        mock_capture = MagicMock()
        mock_capture.capture.return_value = ('screenshot.png', 'TestApp')
        mock_capture_cls.return_value = mock_capture
        from plugins.capture_screen import execute
        result = execute({})
        self.assertIn('captured', result.lower())

    @patch('copilot_features.ScreenCapture')
    def test_monitor_validation_non_digit_defaults_to_one(self, mock_capture_cls):
        """ANTI-FRAGILITY: [ENH-11] Non-digit monitor input defaults safely to primary monitor (1)."""
        mock_capture = MagicMock()
        mock_capture.capture.return_value = ('screen.png', 'Desktop')
        mock_capture_cls.return_value = mock_capture
        from plugins.capture_screen import execute
        result = execute({'monitor': 'invalid_string'})
        self.assertIn('captured', result.lower())
        mock_capture.capture.assert_called_once_with(monitor_index=1)


class TestExtractAudioPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.extract_audio as p
        self.assertEqual(p.COMMAND_NAME, 'EXTRACT_AUDIO')

    def test_missing_path(self):
        from plugins.extract_audio import execute
        self.assertIn('Missing', execute({}))

    def test_path_traversal_blocked(self):
        from plugins.extract_audio import execute
        self.assertIn('Security', execute({'path': '../../evil'}))

    def test_file_not_found(self):
        from plugins.extract_audio import execute
        self.assertIn('not found', execute({'path': 'nonexistent.mp3'}))

    def test_success(self):
        # Inject fake whisper module to avoid numba/numpy version conflicts
        fake_whisper = MagicMock()
        fake_model = MagicMock()
        fake_model.transcribe.return_value = {'text': ' hello world '}
        fake_whisper.load_model.return_value = fake_model
        with patch.dict('sys.modules', {'whisper': fake_whisper}):
            import plugins.extract_audio
            tmp = _make_temp_workspace()
            self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
            fpath = os.path.join(tmp, 'test.mp3')
            with open(fpath, 'w') as f:
                f.write('fake audio')
            plugins.extract_audio.WORKSPACE_DIR = tmp
            result = plugins.extract_audio.execute({'path': 'test.mp3'})
            self.assertIn('Extracted Audio Transcript', result)
            self.assertIn('hello world', result)


class TestExtractImageTextPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.extract_image_text as p
        self.assertEqual(p.COMMAND_NAME, 'EXTRACT_IMAGE_TEXT')

    def test_missing_path(self):
        from plugins.extract_image_text import execute
        self.assertIn('Missing', execute({}))

    def test_path_traversal_blocked(self):
        from plugins.extract_image_text import execute
        self.assertIn('Security', execute({'path': '../../evil'}))

    @patch('pytesseract.image_to_string', return_value='ocr text')
    @patch('PIL.Image.open')
    def test_success(self, mock_open_img, mock_ocr):
        import plugins.extract_image_text
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        fpath = os.path.join(tmp, 'test.png')
        with open(fpath, 'w') as f:
            f.write('fake image')
        plugins.extract_image_text.WORKSPACE_DIR = tmp
        result = plugins.extract_image_text.execute({'path': 'test.png'})
        self.assertIn('Extracted Text', result)
        self.assertIn('ocr text', result)


class TestGenerateDocxPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.generate_docx as p
        self.assertEqual(p.COMMAND_NAME, 'GENERATE_DOCX')

    def test_path_traversal_blocked(self):
        from plugins.generate_docx import execute
        self.assertIn('Security', execute({'filename': '../../evil.docx'}))

    def test_success(self):
        # Inject fake docx module to avoid ModuleNotFoundError
        fake_docx = MagicMock()
        fake_docx.Document.return_value = MagicMock()
        with patch.dict('sys.modules', {'docx': fake_docx}):
            import plugins.generate_docx
            tmp = _make_temp_workspace()
            self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
            plugins.generate_docx.WORKSPACE_DIR = tmp
            result = plugins.generate_docx.execute({
                'filename': 'report.docx', 'title': 'My Report', 'content': 'para1\n\npara2'
            })
            self.assertIn('Successfully generated', result)
            fake_docx.Document.assert_called_once()

    def test_default_filename(self):
        # Inject fake docx module to avoid ModuleNotFoundError
        fake_docx = MagicMock()
        fake_docx.Document.return_value = MagicMock()
        with patch.dict('sys.modules', {'docx': fake_docx}):
            import plugins.generate_docx
            tmp = _make_temp_workspace()
            self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
            plugins.generate_docx.WORKSPACE_DIR = tmp
            result = plugins.generate_docx.execute({})
            self.assertIn('Successfully generated', result)

    def test_markdown_headings_and_lists(self):
        """ANTI-FRAGILITY: [ENH-16] Verify generate_docx parses markdown headings and bullets."""
        fake_docx = MagicMock()
        mock_doc = MagicMock()
        fake_docx.Document.return_value = mock_doc
        with patch.dict('sys.modules', {'docx': fake_docx}):
            import plugins.generate_docx
            tmp = _make_temp_workspace()
            self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
            plugins.generate_docx.WORKSPACE_DIR = tmp
            content = "# Main Header\n\n## Sub Header\n\n### Minor Section\n\n- Bullet item 1\n- Bullet item 2\n\nRegular text."
            result = plugins.generate_docx.execute({
                'filename': 'formatted.docx', 'title': 'Doc Title', 'content': content
            })
            self.assertIn('Successfully generated', result)
            mock_doc.add_heading.assert_any_call('Doc Title', 0)
            mock_doc.add_heading.assert_any_call('Main Header', level=1)
            mock_doc.add_heading.assert_any_call('Sub Header', level=2)
            mock_doc.add_heading.assert_any_call('Minor Section', level=3)
            mock_doc.add_paragraph.assert_any_call('Bullet item 1', style='List Bullet')
            mock_doc.add_paragraph.assert_any_call('Bullet item 2', style='List Bullet')
            mock_doc.add_paragraph.assert_any_call('Regular text.')

    def test_markdown_table_parsing(self):
        """ANTI-FRAGILITY: [EXT-22] Verify generate_docx parses markdown pipe-delimited tables."""
        fake_docx = MagicMock()
        mock_doc = MagicMock()
        mock_table = MagicMock()
        mock_row0 = MagicMock()
        mock_row1 = MagicMock()
        mock_cell00 = MagicMock()
        mock_cell01 = MagicMock()
        mock_cell10 = MagicMock()
        mock_cell11 = MagicMock()
        mock_row0.cells = [mock_cell00, mock_cell01]
        mock_row1.cells = [mock_cell10, mock_cell11]
        mock_table.rows = [mock_row0, mock_row1]
        mock_doc.add_table.return_value = mock_table
        fake_docx.Document.return_value = mock_doc

        with patch.dict('sys.modules', {'docx': fake_docx}):
            import plugins.generate_docx
            tmp = _make_temp_workspace()
            self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
            plugins.generate_docx.WORKSPACE_DIR = tmp
            table_content = "| Header A | Header B |\n| --- | --- |\n| Val 1 | Val 2 |"
            result = plugins.generate_docx.execute({
                'filename': 'table_doc.docx', 'title': 'Table Document', 'content': table_content
            })
            self.assertIn('Successfully generated', result)
            mock_doc.add_table.assert_called_once_with(rows=2, cols=2)
            self.assertEqual(mock_table.rows[0].cells[0].text, 'Header A')
            self.assertEqual(mock_table.rows[0].cells[1].text, 'Header B')
            self.assertEqual(mock_table.rows[1].cells[0].text, 'Val 1')
            self.assertEqual(mock_table.rows[1].cells[1].text, 'Val 2')


class TestReadExcelPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.read_excel as p
        self.assertEqual(p.COMMAND_NAME, 'READ_EXCEL')

    def test_missing_path(self):
        from plugins.read_excel import execute
        self.assertIn('Missing', execute({}))

    def test_path_traversal_blocked(self):
        from plugins.read_excel import execute
        self.assertIn('Security', execute({'path': '../../evil'}))

    def test_file_not_found(self):
        from plugins.read_excel import execute
        self.assertIn('not found', execute({'path': 'nonexistent.xlsx'}))

    def test_success_csv(self):
        # Skip if tabulate or pandas not installed
        import importlib.util
        if importlib.util.find_spec('tabulate') is None:
            self.skipTest('tabulate not installed - required for to_markdown')
        if importlib.util.find_spec('pandas') is None:
            self.skipTest('pandas not installed - required for read_excel')
        import plugins.read_excel
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        fpath = os.path.join(tmp, 'data.csv')
        with open(fpath, 'w') as f:
            f.write('A,B\n1,3\n2,4')
        plugins.read_excel.WORKSPACE_DIR = tmp
        result = plugins.read_excel.execute({'path': 'data.csv'})
        self.assertIn('Parsed Spreadsheet Data', result)
        self.assertIn('|', result)


class TestReadPdfPlugin(unittest.TestCase):
    def setUp(self):
        import importlib.util
        if importlib.util.find_spec('pypdf') is None:
            self.skipTest('pypdf not installed - required for read_pdf')

    def test_module_exports(self):
        import plugins.read_pdf as p
        self.assertEqual(p.COMMAND_NAME, 'READ_PDF')

    def test_missing_path(self):
        from plugins.read_pdf import execute
        self.assertIn('Missing', execute({}))

    def test_file_not_found(self):
        from plugins.read_pdf import execute
        self.assertIn('not found', execute({'path': 'nonexistent.pdf'}))

    @patch('pypdf.PdfReader')
    def test_success(self, mock_reader_cls):
        import plugins.read_pdf
        tmp = _make_temp_workspace()
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        fpath = os.path.join(tmp, 'doc.pdf')
        with open(fpath, 'w') as f:
            f.write('fake pdf')
        mock_page = MagicMock()
        mock_page.extract_text.return_value = 'Hello PDF'
        mock_reader = MagicMock()
        mock_reader.pages = [mock_page]
        mock_reader_cls.return_value = mock_reader
        plugins.read_pdf.WORKSPACE_DIR = tmp
        result = plugins.read_pdf.execute({'path': 'doc.pdf'})
        self.assertIn('Read PDF', result)
        self.assertIn('Hello PDF', result)


class TestSystemStatusPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.system_status as p
        self.assertEqual(p.COMMAND_NAME, 'SYSTEM_STATUS')

    def test_status(self):
        # Inject fake psutil via sys.modules to avoid ImportError on systems without psutil
        fake_psutil = MagicMock()
        fake_psutil.cpu_percent.return_value = 45.0
        fake_psutil.virtual_memory.return_value = MagicMock(
            percent=60.0, total=16*1024**3, available=8*1024**3
        )
        fake_psutil.disk_usage.return_value = MagicMock(
            percent=50.0, total=500*1024**3, free=250*1024**3
        )
        with patch.dict('sys.modules', {'psutil': fake_psutil}):
            from plugins.system_status import execute
            result = execute({})
            self.assertIn('CPU', result)
            self.assertIn('45.0', result)
            self.assertIn('60.0', result)


class TestExecuteScriptPlugin(unittest.TestCase):
    def test_module_exports(self):
        import plugins.execute_script as p
        self.assertEqual(p.COMMAND_NAME, 'EXECUTE_SCRIPT')

    def test_missing_code(self):
        from plugins.execute_script import execute
        result = execute({})
        self.assertIn('code', result.lower())
        self.assertIn('no code', result.lower())

    def test_sandbox_execution(self):
        # Mock safe_subprocess to avoid actual code execution
        mock_result = MagicMock()
        mock_result.stdout = 'hello world'
        mock_result.stderr = ''
        # Force the local backend: on a Docker-enabled runner the plugin would
        # take the sandbox path and try to pull an image instead.
        with patch('scripts.safe_subprocess.run_with_limits', return_value=mock_result), \
                patch('services.registry.get_services') as mock_services:
            mock_services.return_value.get.return_value = None
            from plugins.execute_script import execute
            result = execute({'content': 'print("hello")', 'filename': 'test_script.py'})
            self.assertIn('hello world', result)

    def test_script_key_alias(self):
        mock_result = MagicMock()
        mock_result.stdout = 'script alias ok'
        mock_result.stderr = ''
        with patch('scripts.safe_subprocess.run_with_limits', return_value=mock_result), \
                patch('services.registry.get_services') as mock_services:
            mock_services.return_value.get.return_value = None
            from plugins.execute_script import execute
            result = execute({'script': 'print("script alias")', 'filename': 'test_script.py'})
            self.assertIn('script alias ok', result)

    def test_code_key_alias(self):
        mock_result = MagicMock()
        mock_result.stdout = 'code alias ok'
        mock_result.stderr = ''
        with patch('scripts.safe_subprocess.run_with_limits', return_value=mock_result), \
                patch('services.registry.get_services') as mock_services:
            mock_services.return_value.get.return_value = None
            from plugins.execute_script import execute
            result = execute({'code': 'print("code alias")', 'filename': 'test_script.py'})
            self.assertIn('code alias ok', result)

    def test_markdown_fence_strip(self):
        mock_result = MagicMock()
        mock_result.stdout = 'fence stripped'
        mock_result.stderr = ''
        with patch('scripts.safe_subprocess.run_with_limits', return_value=mock_result), \
                patch('services.registry.get_services') as mock_services:
            mock_services.return_value.get.return_value = None
            from plugins.execute_script import execute
            result = execute({'script': '```python\nprint("hi")\n```', 'filename': 'test_script.py'})
            self.assertIn('fence stripped', result)

    def test_existing_file_resolution(self):
        import plugins.execute_script
        tmp = _make_temp_workspace()
        orig_ws = plugins.execute_script.WORKSPACE_DIR
        self.addCleanup(lambda: setattr(plugins.execute_script, 'WORKSPACE_DIR', orig_ws))
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        script_path = os.path.join(tmp, 'sample_task.py')
        with open(script_path, 'w', encoding='utf-8') as f:
            f.write('print("hello from file")\n')
        plugins.execute_script.WORKSPACE_DIR = tmp
        mock_result = MagicMock()
        mock_result.stdout = 'existing file ok'
        mock_result.stderr = ''
        with patch('scripts.safe_subprocess.run_with_limits', return_value=mock_result), \
                patch('services.registry.get_services') as mock_services:
            mock_services.return_value.get.return_value = None
            result = plugins.execute_script.execute({'filename': 'sample_task.py'})
            self.assertIn('existing file ok', result)

    def test_explicit_sandbox_true_refuses_when_docker_unavailable(self):
        """`sandbox: true` must never degrade into unsandboxed local execution."""
        import plugins.execute_script
        with patch.dict(plugins.execute_script.CONFIG, {'docker_sandbox_enabled': False}), \
                patch('docker_sandbox.is_docker_available', return_value=False), \
                patch('scripts.safe_subprocess.run_with_limits') as mock_run:
            result = plugins.execute_script.execute(
                {'content': 'print("must not run")', 'sandbox': True}
            )
        self.assertIn('refusing to execute unsandboxed', result.lower())
        mock_run.assert_not_called()

    def test_local_fallback_fails_closed_without_policy_guard(self):
        """A missing CommandPolicyGuard is a refusal, not an unscreened run."""
        import plugins.execute_script
        with patch('services.registry.get_services', return_value={}), \
                patch.dict('sys.modules', {'services.tool_execution_service': None}), \
                patch('scripts.safe_subprocess.run_with_limits') as mock_run:
            result = plugins.execute_script.execute({'content': 'print("must not run")'})
        self.assertIn('command policy guard unavailable', result.lower())
        mock_run.assert_not_called()
