"""Unit tests for cli.handlers package and REW-8 CLI Handler Registry Pattern."""

from unittest.mock import patch

from cli.handlers.audit_handlers import cmd_audit, cmd_scan
from cli.handlers.base import BaseCommandHandler, HandlerRegistry


class DummyCommandHandler(BaseCommandHandler):
    command = "/dummy"
    aliases = ["/dum", "dum"]
    description = "Dummy test command"

    def handle(self, args: str, context: dict) -> bool:
        context["dummy_called"] = True
        context["dummy_args"] = args
        return True


def test_handler_registry_registration_and_dispatch():
    registry = HandlerRegistry()

    @registry.register("/greet", aliases=["/hi", "hi"])
    def cmd_greet(args: str, context: dict) -> bool:
        context["greeted"] = args.strip() or "world"
        return True

    assert "/greet" in registry.handlers
    assert "hi" in registry.aliases
    assert "/hi" in registry.aliases

    # Test direct dispatch
    ctx = {}
    result = registry.dispatch("/greet Jacques", ctx)
    assert result is True
    assert ctx["greeted"] == "Jacques"

    # Test alias dispatch
    ctx2 = {}
    result2 = registry.dispatch("/hi Buffy", ctx2)
    assert result2 is True
    assert ctx2["greeted"] == "Buffy"


def test_handler_registry_class_based_handler():
    registry = HandlerRegistry()
    handler = DummyCommandHandler()
    registry.register_handler(handler)

    assert "/dummy" in registry.handlers
    assert "/dum" in registry.aliases

    ctx = {}
    result = registry.dispatch("/dummy foo bar", ctx)
    assert result is True
    assert ctx.get("dummy_called") is True
    assert ctx.get("dummy_args") == "foo bar"


def test_handler_registry_non_slash_and_rag_dispatch():
    registry = HandlerRegistry()
    ctx = {}
    # Non-slash input should return False
    assert registry.dispatch("hello world", ctx) is False

    # RAG input syntax
    ctx_rag = {}
    res = registry.dispatch("<<RAG: quantum computing >>", ctx_rag)
    assert res is False
    assert ctx_rag.get("pending_input") == "<<RAG: quantum computing >>"


def test_handler_registry_unknown_command_and_fallback():
    registry = HandlerRegistry()
    ctx = {}
    fallback_called = []

    def custom_fallback(text: str, context: dict) -> bool:
        fallback_called.append(text)
        return False

    res = registry.dispatch("/unknown_cmd arg", ctx, fallback_dispatcher=custom_fallback)
    assert res is False
    assert fallback_called == ["/unknown_cmd arg"]


def test_audit_handlers_cmd_audit_no_ai():
    ctx = {"chat_history": [{"role": "user", "content": "hello"}]}
    with patch("cli.handlers.audit_handlers.print_error") as mock_err:
        res = cmd_audit("", ctx)
        assert res is True
        mock_err.assert_called_with("No AI response to audit.")


def test_audit_handlers_cmd_audit_with_ai():
    ctx = {
        "chat_history": [
            {"role": "user", "content": "What is Python?"},
            {"role": "assistant", "content": "Python is a programming language."},
        ]
    }
    mock_report = {"score": 95, "feedback": "Accurate"}
    with patch("cognitive_auditor.audit_interaction", return_value=mock_report) as mock_audit, \
         patch("cli.handlers.audit_handlers.print_audit_report") as mock_print:
        res = cmd_audit("", ctx)
        assert res is True
        mock_audit.assert_called_once_with("What is Python?", "Python is a programming language.")
        mock_print.assert_called_once_with(mock_report)


def test_audit_handlers_cmd_scan_tmp_dir(tmp_path):
    sub = tmp_path / "subfolder"
    sub.mkdir()
    f1 = sub / "test.py"
    f1.write_text("print('hello')", encoding="utf-8")

    ctx = {"workspace": str(tmp_path)}
    with patch("cli.handlers.audit_handlers.print_tree") as mock_tree:
        res = cmd_scan("", ctx)
        assert res is False
        assert "pending_input" in ctx
        assert "subfolder" in ctx["pending_input"]
        mock_tree.assert_called_once()


def test_system_handlers_cmd_help():
    from cli.handlers.system_handlers import cmd_help
    with patch("cli.handlers.system_handlers.print_help") as mock_help, \
         patch("cli.handlers.system_handlers.print_keybinding_bar") as mock_bar:
        res = cmd_help("", {})
        assert res is True
        mock_help.assert_called_once()
        mock_bar.assert_called_once()


def test_system_handlers_cmd_clear():
    from cli.handlers.system_handlers import cmd_clear
    ctx = {
        "chat_history": [{"role": "user", "content": "hi"}],
        "compressed_summary": "prior summary",
        "pinned_messages": [1, 2],
    }
    with patch("cli.handlers.system_handlers.print_success") as mock_succ:
        res = cmd_clear("", ctx)
        assert res is True
        assert ctx["chat_history"] == []
        assert ctx["compressed_summary"] == ""
        assert "pinned_messages" not in ctx
        mock_succ.assert_called_once()


def test_system_handlers_cmd_system():
    from cli.handlers.system_handlers import cmd_system
    ctx = {}
    with patch("cli.handlers.system_handlers.print_success") as mock_succ:
        res = cmd_system("Act as senior architect", ctx)
        assert res is True
        assert ctx["one_shot_system"] == "Act as senior architect"
        mock_succ.assert_called_once()


def test_system_handlers_cmd_vram():
    from cli.handlers.system_handlers import cmd_vram
    with patch("cli.handlers.system_handlers.print_vram_only") as mock_vram:
        res = cmd_vram("", {})
        assert res is True
        mock_vram.assert_called_once()


def test_system_handlers_cmd_stats():
    from cli.handlers.system_handlers import cmd_stats
    ctx = {"_controller": None}
    with patch("cli.handlers.system_handlers.print_session_stats") as mock_stats:
        res = cmd_stats("", ctx)
        assert res is True
        mock_stats.assert_called_once_with(ctx, None)


def test_system_handlers_cmd_exit():
    from cli.handlers.system_handlers import cmd_exit
    ctx = {}
    res = cmd_exit("", ctx)
    assert res is True
    assert ctx["should_exit"] is True
